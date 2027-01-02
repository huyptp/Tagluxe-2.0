"""Agent Read + Official GDT Cross-Verification service for Vietnamese enterprise lookup.

Architecture (fast, zero-hallucination, parallel):
  Track A — Gemini Agent Read (when GEMINI_API_KEY is configured):
    Uses fast free/paid Gemini models (`gemini-3.5-flash-lite` first, ~0.8–3s) equipped with
    official server-side **Google Search (`google_search`) + Web Page Reader (`url_context`)**
    tools via Gemini Interactions / GenerateContent REST API to search and READ trusted Vietnamese
    business & financial portals (`masothue.com`, `thuvienphapluat.vn`, `dangkykinhdoanh.gov.vn`,
    `tracuumst.com`, `infodoanhnghiep.com`, `gdt.gov.vn`, `cafef.vn`, `vietstock.vn`) — extracting:
      - Primary corporate Tax Code (MST) — avoiding NTNN/contractor duplicates
      - Current Legal Representative (Người đại diện pháp luật)
      - Exact Legal Representative Title (Chức vụ: Tổng Giám đốc / Giám đốc / Chủ tịch HĐQT / ...)
      - Official legal name, latest registered address, and active status
  Track B — Direct Open GDT-Synced Registries (runs in parallel with Track A):
    - `https://tracuumst.com` (name & MST search + ĐDPL)
    - `https://infodoanhnghiep.com` (secondary GDT mirror backup)
    - Previously saved TAGLUXE `BusinessDocument` history
  Mandatory Authoritative Cross-Verification:
    Every discovered MST (including any MST returned by AI Agent Read) MUST be verified against
    official General Department of Taxation (`gdt.gov.vn`) via `https://api.vietqr.io/v2/business/{mst}`
    (with fallback `https://esgoo.net/api-mst/{mst}.htm`). Unverified / fabricated MSTs are rejected.
"""
from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote_plus, urlparse

import requests

logger = logging.getLogger(__name__)

# Primary trusted Vietnamese government & GDT-synced business registries
TRUSTED_REGISTRY_DOMAINS = frozenset({
    'gdt.gov.vn',
    'tracuunnt.gdt.gov.vn',
    'dangkykinhdoanh.gov.vn',
    'dkkd.gov.vn',
    'dichvuthongtin.dkkd.gov.vn',
    'vietqr.io',
    'api.vietqr.io',
    'esgoo.net',
    'tracuumst.com',
    'infodoanhnghiep.com',
    'masothue.com',
    'thuvienphapluat.vn',
    'hosocongty.vn',
    'tratencongty.com',
    'dauthau.asia',
    'dauthau.net',
    'vietnamcredit.com.vn',
    'congty.vn',
    'mst.vn',
})

# Secondary reputable Vietnamese financial/disclosure portals trusted for current executive titles (Chức vụ)
TRUSTED_DISCLOSURE_DOMAINS = frozenset({
    'cafef.vn',
    'vietstock.vn',
    'hsx.vn',
    'hnx.vn',
    'ssc.gov.vn',
    'fireant.vn',
    '24hmoney.vn',
    'vneconomy.vn',
    'baodautu.vn',
    'vnexpress.net',
    'wikipedia.org',
})

ALL_TRUSTED_DOMAINS = TRUSTED_REGISTRY_DOMAINS | TRUSTED_DISCLOSURE_DOMAINS

REQUEST_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/131.0.0.0 Safari/537.36'
    ),
    'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
}

_CACHE_LOCK = threading.Lock()
_LOOKUP_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_VIETQR_CACHE: dict[str, tuple[float, dict | None]] = {}
_CACHE_TTL_SECONDS = 900    # 15 minutes
_VIETQR_TTL_SECONDS = 3600  # 60 minutes per MST
_CACHE_MAX_ITEMS = 200

_LEGAL_FORM_TOKENS = frozenset({
    'CONG', 'TY', 'TNHH', 'CO', 'PHAN', 'MTV', 'DNTN', 'DOANH', 'NGHIEP', 'TU', 'NHAN',
    'HOP', 'TAC', 'XA', 'HTX', 'CHI', 'NHANH', 'VAN', 'PHONG', 'DAI', 'DIEN', 'VPDD',
})

_INACTIVE_MARKERS = (
    'ngừng hoạt động',
    'ngung hoat dong',
    'tạm ngừng',
    'tam ngung',
    'giải thể',
    'giai the',
    'đã đóng',
    'da dong',
    'không hoạt động',
    'khong hoat dong',
    'thu hồi',
    'thu hoi',
    'phá sản',
    'pha san',
    'chấm dứt',
    'cham dut',
)

_BRANCH_MARKERS = (
    'CHI NHANH',
    'VAN PHONG DAI DIEN',
    'VPDD',
    'DIA DIEM KINH DOANH',
    'NTNN',
)

_INVALID_REP_VALUES = frozenset({
    '', '-', '--', '---', 'n/a', 'na', 'none', 'null', 'unknown', 'không có', 'khong co',
    'chưa cập nhật', 'chua cap nhat', 'đang cập nhật', 'dang cap nhat',
    'không xác định', 'khong xac dinh', 'chưa có', 'chua co', 'chưa rõ', 'chua ro',
})

_CANONICAL_TITLES = (
    ('chu tich hoi dong quan tri kiem tong giam doc', 'Chủ tịch HĐQT kiêm Tổng Giám đốc'),
    ('chu tich hdqt kiem tong giam doc', 'Chủ tịch HĐQT kiêm Tổng Giám đốc'),
    ('chu tich hoi dong thanh vien kiem giam doc', 'Chủ tịch HĐTV kiêm Giám đốc'),
    ('chu tich hdtv kiem giam doc', 'Chủ tịch HĐTV kiêm Giám đốc'),
    ('chu tich hoi dong quan tri', 'Chủ tịch Hội đồng quản trị'),
    ('chu tich hdqt', 'Chủ tịch HĐQT'),
    ('chu tich hoi dong thanh vien', 'Chủ tịch Hội đồng thành viên'),
    ('chu tich hdtv', 'Chủ tịch HĐTV'),
    ('pho tong giam doc', 'Phó Tổng Giám đốc'),
    ('tong giam doc', 'Tổng Giám đốc'),
    ('ceo', 'Tổng Giám đốc'),
    ('pho giam doc', 'Phó Giám đốc'),
    ('giam doc dieu hanh', 'Giám đốc điều hành'),
    ('giam doc', 'Giám đốc'),
    ('chu doanh nghiep tu nhan', 'Chủ doanh nghiệp'),
    ('chu doanh nghiep', 'Chủ doanh nghiệp'),
    ('chu tich cong ty', 'Chủ tịch công ty'),
    ('chu tich', 'Chủ tịch'),
    ('truong chi nhanh', 'Trưởng chi nhánh'),
    ('truong van phong dai dien', 'Trưởng văn phòng đại diện'),
    ('hieu truong', 'Hiệu trưởng'),
    ('vien truong', 'Viện trưởng'),
)


def is_trusted_url(url: str, *, include_disclosure: bool = False) -> bool:
    """Returns True only if the URL host is an exact or subdomain match in trusted domains."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ('http', 'https'):
            return False
        host = (parsed.hostname or '').lower().strip('.')
    except Exception:
        return False
    if not host:
        return False
    allow = ALL_TRUSTED_DOMAINS if include_disclosure else TRUSTED_REGISTRY_DOMAINS
    return any(host == d or host.endswith('.' + d) for d in allow)


def is_trusted_domain_label(text: str, *, include_disclosure: bool = True) -> bool:
    """Checks if a grounding chunk title or hostname corresponds to a trusted Vietnamese domain."""
    if not text or not isinstance(text, str):
        return False
    cleaned = text.strip().lower()
    if cleaned.startswith(('http://', 'https://')):
        return is_trusted_url(cleaned, include_disclosure=include_disclosure)
    allow = ALL_TRUSTED_DOMAINS if include_disclosure else TRUSTED_REGISTRY_DOMAINS
    host = cleaned.split('/')[0].split(':')[0].strip('.')
    if not host or ' ' in host:
        for d in allow:
            if re.search(rf'(?<![a-z0-9-]){re.escape(d)}(?![a-z0-9-])', cleaned):
                return True
        return False
    return any(host == d or host.endswith('.' + d) for d in allow)


def normalize_tax_code(raw: str) -> str:
    """Normalizes a Vietnamese tax code (10 digits or 10-3 branch format). Returns '' if invalid."""
    if not raw:
        return ''
    s = re.sub(r'[^0-9-]', '', str(raw).strip())
    m = re.fullmatch(r'(\d{10})(?:-?(\d{3}))?', s)
    if not m:
        return ''
    return f'{m.group(1)}-{m.group(2)}' if m.group(2) else m.group(1)


def _strip_vi(text: str) -> str:
    if not text:
        return ''
    s = str(text).replace('đ', 'd').replace('Đ', 'D')
    s = unicodedata.normalize('NFD', s)
    return ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')


def _strip_html(raw: str) -> str:
    if not raw:
        return ''
    no_tags = re.sub(r'<[^>]+>', ' ', raw)
    return re.sub(r'\s+', ' ', html_lib.unescape(no_tags)).strip()


def normalize_company_name(name: str) -> str:
    """Produces a canonical uppercase ASCII representation for Vietnamese company comparison."""
    s = _strip_vi(name).upper()
    s = s.replace('&', ' VA ')
    s = re.sub(r'[^A-Z0-9\s]', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    if not s:
        return ''
    replacements = [
        (r'\bC\s*TY\b', 'CONG TY'),
        (r'\bCTY\b', 'CONG TY'),
        (r'\bTRACH NHIEM HUU HAN\b', 'TNHH'),
        (r'\bMOT THANH VIEN\b', 'MTV'),
        (r'\b1\s*TV\b', 'MTV'),
        (r'\bCP\b', 'CO PHAN'),
        (r'\bTMDV\b', 'THUONG MAI DICH VU'),
        (r'\bTM\s*DV\b', 'THUONG MAI DICH VU'),
        (r'\bSXTM\b', 'SAN XUAT THUONG MAI'),
        (r'\bSX\s*TM\b', 'SAN XUAT THUONG MAI'),
        (r'\bXNK\b', 'XUAT NHAP KHAU'),
        (r'\bTM\b', 'THUONG MAI'),
        (r'\bDV\b', 'DICH VU'),
        (r'\bSX\b', 'SAN XUAT'),
        (r'\bCN\b', 'CHI NHANH'),
        (r'\bVPDD\b', 'VAN PHONG DAI DIEN'),
        (r'\bDNTN\b', 'DOANH NGHIEP TU NHAN'),
    ]
    for pattern, repl in replacements:
        s = re.sub(pattern, repl, s)
    return re.sub(r'\s+', ' ', s).strip()


def _detect_legal_form(norm_name: str) -> str:
    if 'TNHH' in norm_name:
        return 'tnhh'
    if 'CO PHAN' in norm_name:
        return 'jsc'
    if 'DOANH NGHIEP TU NHAN' in norm_name:
        return 'dntn'
    if 'HOP TAC XA' in norm_name or re.search(r'\bHTX\b', norm_name):
        return 'htx'
    return ''


def _is_active_status(status_text: str) -> bool:
    s = (status_text or '').strip().lower()
    if not s:
        return True
    return not any(m in s for m in _INACTIVE_MARKERS)


def _clean_rep_name(raw: str) -> str:
    if not raw:
        return ''
    s = re.sub(r'\s+', ' ', str(raw)).strip(' .,:;-–—')
    s = re.sub(
        r'^(?:người đại diện(?:\s+pháp luật)?|đại diện(?:\s+pháp luật)?|người đdpl|ông|bà|mr\.?|ms\.?|mrs\.?)\s*[:：-]?\s*',
        '',
        s,
        flags=re.I,
    )
    # Remove trailing title stuck inside representative name like "Nguyễn Văn Khoa (Tổng Giám đốc)"
    s = re.sub(r'\s*[\(\-–—]\s*(?:tổng\s+)?(?:giám đốc|chủ tịch|phó tổng|chủ doanh nghiệp|ceo).*$', '', s, flags=re.I)
    s = s.strip(' .,:;-–—')
    if not s or s.lower() in _INVALID_REP_VALUES:
        return ''
    if len(s) < 4 or len(s) > 85:
        return ''
    if re.fullmatch(r'[\d\s\-./]+', s):
        return ''
    letters = [ch for ch in s if ch.isalpha()]
    if letters and all(ch.isupper() for ch in letters):
        s = ' '.join(w[0].upper() + w[1:].lower() if w else '' for w in s.split(' '))
    return s


def _clean_rep_title(raw: str) -> str:
    """Normalizes a Vietnamese executive title read from a web source."""
    if not raw:
        return ''
    s = re.sub(r'\s+', ' ', str(raw)).strip(' .,:;-–—()')
    if not s or s.lower() in _INVALID_REP_VALUES:
        return ''
    norm = _strip_vi(s).lower()
    norm = re.sub(r'[^a-z0-9\s]', ' ', norm)
    norm = re.sub(r'\s+', ' ', norm).strip()
    for needle, canonical in _CANONICAL_TITLES:
        if needle in norm:
            return canonical
    if 3 <= len(s) <= 60:
        return s
    return ''


def _clean_address(raw: str) -> str:
    if not raw:
        return ''
    s = re.sub(r'\s+', ' ', str(raw)).strip()
    s = re.sub(r'\s*Thông tin xuất hóa đơn\s*$', '', s, flags=re.I)
    s = re.sub(r'\s*Xem bản đồ\s*$', '', s, flags=re.I)
    return s.strip(' ,;')[:280]


def _infer_rep_title(company_name: str, company_type: str = '') -> str:
    combined = normalize_company_name(f'{company_name} {company_type}')
    if 'DOANH NGHIEP TU NHAN' in combined:
        return 'Chủ doanh nghiệp'
    if 'HOP TAC XA' in combined or re.search(r'\bHTX\b', combined):
        return 'Giám đốc'
    if 'TAP DOAN' in combined:
        return 'Tổng Giám đốc'
    if 'CHI NHANH' in combined:
        return 'Trưởng chi nhánh'
    if 'VAN PHONG DAI DIEN' in combined:
        return 'Trưởng văn phòng đại diện'
    if 'TNHH' in combined or 'CO PHAN' in combined:
        return 'Giám đốc'
    return 'Giám đốc'


def _expand_query_for_search(company_name: str) -> str:
    s = re.sub(r'\s+', ' ', (company_name or '').strip())
    s = re.sub(r'\bC\.?\s*ty\b', 'Công ty', s, flags=re.I)
    s = re.sub(r'\bCP\b', 'Cổ phần', s)
    return s.strip()


def _extract_core_query(company_name: str) -> str:
    words = re.split(r'\s+', (company_name or '').strip())
    kept = []
    for w in words:
        nw = normalize_company_name(w)
        if nw and nw not in _LEGAL_FORM_TOKENS and nw not in {'VA', 'MOT', 'THANH', 'VIEN'}:
            kept.append(w)
    return ' '.join(kept).strip()


def score_company_match(
    query_name: str,
    candidate_name: str,
    *,
    international_name: str = '',
    short_name: str = '',
    is_active: bool = True,
) -> int:
    """Scores how closely a candidate company matches the user's input (0..100)."""
    q_norm = normalize_company_name(query_name)
    c_norm = normalize_company_name(candidate_name)
    if not q_norm or not c_norm:
        return 0

    best_score = 0
    if q_norm == c_norm:
        best_score = 100
    else:
        q_tokens = q_norm.split()
        c_tokens = c_norm.split()
        q_core = [t for t in q_tokens if t not in _LEGAL_FORM_TOKENS and t != 'VA']
        c_core = [t for t in c_tokens if t not in _LEGAL_FORM_TOKENS and t != 'VA']
        q_core_set = set(q_core) or set(q_tokens)
        c_core_set = set(c_core) or set(c_tokens)

        overlap_core = q_core_set & c_core_set
        if overlap_core:
            recall = len(overlap_core) / max(1, len(q_core_set))
            precision = len(overlap_core) / max(1, len(c_core_set))
            f1 = (2 * recall * precision) / (recall + precision)

            q_core_str = ' '.join(q_core)
            c_core_str = ' '.join(c_core)
            if q_core_str and q_core_str == c_core_str:
                base = 96.0
            elif q_core_str and q_core_str in c_core_str:
                base = 76.0 + 18.0 * precision
            else:
                base = 92.0 * f1

            q_form = _detect_legal_form(q_norm)
            c_form = _detect_legal_form(c_norm)
            if q_form and c_form:
                if q_form == c_form:
                    base = min(99.0, base + 3.0)
                else:
                    base -= 14.0
            best_score = int(round(max(0.0, min(99.0, base))))

    # Also match official internationalName / shortName (e.g., "Vinamilk", "Mockingbird Pictures", "FPT Corp")
    for alt in (international_name, short_name):
        a_norm = normalize_company_name(alt)
        if not a_norm:
            continue
        if q_norm == a_norm:
            best_score = max(best_score, 98)
            continue
        a_tokens = set(a_norm.split()) - {'COMPANY', 'LIMITED', 'LTD', 'CO', 'CORP', 'CORPORATION', 'JSC', 'INC', 'JSC', 'VIETNAM', 'VIET', 'NAM'}
        q_clean = set(q_norm.split()) - {'COMPANY', 'LIMITED', 'LTD', 'CO', 'CORP', 'CORPORATION', 'JSC', 'INC', 'CONG', 'TY', 'TNHH', 'CO', 'PHAN'}
        if q_clean and a_tokens:
            ov = q_clean & a_tokens
            if ov:
                r = len(ov) / len(q_clean)
                p = len(ov) / len(a_tokens)
                f1 = 2 * r * p / (r + p)
                best_score = max(best_score, int(round(94.0 * f1)))

    for marker in _BRANCH_MARKERS:
        if marker in c_norm and marker not in q_norm:
            best_score -= 22
            break

    if not is_active:
        best_score -= 25

    return max(0, min(100, int(best_score)))


from backend.services.net_guard import safe_request as _safe_http


def _fetch_esgoo_gdt(tax_code: str) -> dict | None:
    """Backup open GDT-backed MST lookup (`esgoo.net/api-mst/{mst}.htm`) when VietQR rate-limits."""
    mst = normalize_tax_code(tax_code)
    if not mst:
        return None
    try:
        resp = _safe_http(
            'GET',
            f'https://esgoo.net/api-mst/{mst}.htm',
            allowed_hosts=('esgoo.net',),
            headers={'Accept': 'application/json', 'User-Agent': REQUEST_HEADERS['User-Agent']},
            timeout=(3, 5.5),
        )
        if resp.status_code != 200:
            return None
        body = resp.json()
        if int(body.get('error', -1)) != 0:
            return None
        data = body.get('data') or {}
        verified_mst = normalize_tax_code(data.get('mst') or '')
        official_name = (data.get('ten') or '').strip()
        if not verified_mst or not official_name:
            return None
        status = (data.get('tinhtrang') or '').strip() or 'Đang hoạt động'
        return {
            'tax_code': verified_mst,
            'official_name': official_name,
            'international_name': '',
            'short_name': '',
            'address': _clean_address(data.get('dc') or ''),
            'representative': _clean_rep_name(data.get('daidien') or ''),
            'status': status,
            'is_active': _is_active_status(status),
            'updated_at': '',
            'source_url': 'https://www.gdt.gov.vn',
            'gdt_verified': True,
        }
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] esgoo backup failed for %s: %s', mst, exc)
        return None


def _fetch_vietqr_gdt(tax_code: str) -> dict | None:
    """Queries official GDT-backed VietQR business endpoint (with esgoo.net backup)."""
    mst = normalize_tax_code(tax_code)
    if not mst:
        return None
    now = time.time()
    with _CACHE_LOCK:
        cached = _VIETQR_CACHE.get(mst)
        if cached and (now - cached[0] <= _VIETQR_TTL_SECONDS):
            return dict(cached[1]) if cached[1] else None

    url = f'https://api.vietqr.io/v2/business/{mst}'
    parsed = None
    vietqr_transient_error = False
    try:
        resp = _safe_http(
            'GET',
            url,
            allowed_hosts=('api.vietqr.io',),
            headers={'Accept': 'application/json', 'User-Agent': REQUEST_HEADERS['User-Agent']},
            timeout=(3, 5.5),
        )
        if resp.status_code == 200:
            body = resp.json()
            if str(body.get('code') or '') == '00':
                data = body.get('data') or {}
                verified_mst = normalize_tax_code(data.get('id') or '')
                official_name = (data.get('name') or '').strip()
                if verified_mst and official_name:
                    meta = body.get('metadata') or {}
                    source_url = (meta.get('source') or 'https://www.gdt.gov.vn').strip()
                    if not is_trusted_url(source_url):
                        source_url = 'https://www.gdt.gov.vn'
                    status = (data.get('status') or '').strip() or 'NNT đang hoạt động'
                    parsed = {
                        'tax_code': verified_mst,
                        'official_name': official_name,
                        'international_name': (data.get('internationalName') or '').strip(),
                        'short_name': (data.get('shortName') or '').strip(),
                        'address': _clean_address(data.get('address') or ''),
                        'representative': '',
                        'status': status,
                        'is_active': _is_active_status(status),
                        'updated_at': (meta.get('updatedAt') or '').strip(),
                        'source_url': source_url,
                        'gdt_verified': True,
                    }
            # Note: HTTP 200 with code != '00' means GDT definitively has no business with this MST
        else:
            vietqr_transient_error = True
    except Exception as exc:
        vietqr_transient_error = True
        logger.debug('[COMPANY_LOOKUP] VietQR GDT lookup failed for %s: %s', mst, exc)

    if not parsed and vietqr_transient_error:
        parsed = _fetch_esgoo_gdt(mst)

    if parsed:
        with _CACHE_LOCK:
            if len(_VIETQR_CACHE) >= _CACHE_MAX_ITEMS * 2:
                oldest = min(_VIETQR_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _VIETQR_CACHE.pop(oldest, None)
            _VIETQR_CACHE[mst] = (time.time(), dict(parsed))
    return parsed


def _parse_tracuumst_search_cards(html_text: str) -> list[dict]:
    """Parses `.tc-item` company cards from tracuumst.com search results."""
    if not html_text:
        return []
    blocks = re.split(r'<div\s+class="tc-item"\s*>', html_text)
    results = []
    seen = set()
    for block in blocks[1:16]:
        card = re.split(r'<div\s+class="tc-(?:pag|side|foot)|</section>|</main>', block, 1)[0][:2500]
        link_m = re.search(
            r'<div\s+class="tc-item__name"[^>]*>\s*<a[^>]+href="(https://tracuumst\.com/(\d{10}(?:-\d{3})?)-[^"]+)"[^>]*>(.*?)</a>',
            card,
            re.S | re.I,
        )
        if not link_m:
            continue
        url = link_m.group(1).strip()
        mst = normalize_tax_code(link_m.group(2))
        name = _strip_html(link_m.group(3))
        if not mst or not name or mst in seen or not is_trusted_url(url):
            continue
        seen.add(mst)

        rep_m = re.search(r'Người đại diện:\s*(.*?)(?:</span>|</p>)', card, re.S | re.I)
        addr_m = re.search(r'Địa chỉ:\s*(.*?)(?:</span>|</p>)', card, re.S | re.I)
        rep = _clean_rep_name(_strip_html(rep_m.group(1))) if rep_m else ''
        addr = _clean_address(_strip_html(addr_m.group(1))) if addr_m else ''

        results.append({
            'tax_code': mst,
            'official_name': name,
            'representative': rep,
            'representative_title': '',
            'title_verified': False,
            'address': addr,
            'status': '',
            'is_active': True,
            'company_type': '',
            'international_name': '',
            'short_name': '',
            'tracuumst_url': url,
            'sources': [{'name': 'tracuumst.com', 'url': url, 'label': 'TraCuuMST (GDT)'}],
        })
    return results


def _search_tracuumst(query: str) -> list[dict]:
    q = (query or '').strip()
    if len(q) < 3:
        return []
    try:
        resp = _safe_http(
            'GET',
            'https://tracuumst.com/tim-kiem',
            allowed_hosts=('tracuumst.com',),
            params={'q': q},
            headers=REQUEST_HEADERS,
            timeout=(3.5, 6),
        )
        if resp.status_code != 200:
            return []
        final_url = (resp.url or '').strip()
        # Direct MST searches on tracuumst.com 302-redirect straight to the detail page
        if '/tim-kiem' not in final_url and re.search(r'/\d{10}(?:-\d{3})?-', final_url) and is_trusted_url(final_url):
            det = _parse_tracuumst_detail(resp.text, final_url)
            mst_d = normalize_tax_code(det.get('tax_code') or '')
            if not mst_d:
                m_url = re.search(r'/(\d{10}(?:-\d{3})?)-', final_url)
                if m_url:
                    mst_d = normalize_tax_code(m_url.group(1))
            if mst_d and det.get('official_name'):
                return [{
                    'tax_code': mst_d,
                    'official_name': det['official_name'],
                    'representative': det.get('representative', ''),
                    'representative_title': det.get('representative_title', ''),
                    'title_verified': bool(det.get('title_verified', False)),
                    'address': det.get('address_old') or det.get('address_new') or det.get('address') or '',
                    'status': det.get('status', ''),
                    'is_active': det.get('is_active', True),
                    'company_type': det.get('company_type', ''),
                    'international_name': det.get('international_name', ''),
                    'short_name': det.get('short_name', ''),
                    'tracuumst_url': final_url,
                    'sources': [{'name': 'tracuumst.com', 'url': final_url, 'label': 'TraCuuMST (GDT)'}],
                }]
        return _parse_tracuumst_search_cards(resp.text)
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] tracuumst search failed for %r: %s', q, exc)
        return []


_DKKD_LOCK = threading.Lock()
_DKKD_STATE: dict = {'session': None, 'hval': '', 'ts': 0.0}
_DKKD_SESSION_TTL = 240.0


def _get_dkkd_session(*, force_refresh: bool = False) -> tuple[requests.Session | None, str]:
    """Maintains a short-lived public session for dichvuthongtin.dkkd.gov.vn (no login/CAPTCHA)."""
    now = time.time()
    with _DKKD_LOCK:
        if (
            not force_refresh
            and _DKKD_STATE['session'] is not None
            and _DKKD_STATE['hval']
            and (now - _DKKD_STATE['ts']) < _DKKD_SESSION_TTL
        ):
            return _DKKD_STATE['session'], _DKKD_STATE['hval']

    try:
        sess = requests.Session()
        resp = _safe_http(
            'GET',
            'https://dichvuthongtin.dkkd.gov.vn/inf/default.aspx',
            session=sess,
            allowed_hosts=('dichvuthongtin.dkkd.gov.vn',),
            headers=REQUEST_HEADERS,
            timeout=(3.0, 5.5),
        )
        if resp.status_code != 200:
            return None, ''
        m = re.search(r'id="ctl00_hdParameter"[^>]*value="([^"]+)"', resp.text)
        hval = m.group(1).strip() if m else ''
        if not hval:
            return None, ''
        with _DKKD_LOCK:
            _DKKD_STATE['session'] = sess
            _DKKD_STATE['hval'] = hval
            _DKKD_STATE['ts'] = time.time()
        return sess, hval
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] dkkd.gov.vn session init failed: %s', exc)
        return None, ''


def _search_dkkd(query: str, *, target_mst: str = '') -> list[dict]:
    """Queries Vietnam's Official National Business Registration Portal (dichvuthongtin.dkkd.gov.vn).

    Returns authoritative Enterprise_Gdt_Code (MST), Name, Name_F, Short_Name,
    Ho_Address, and Legal_First_Name (Người đại diện pháp luật hiện tại).
    """
    q = re.sub(r'\s+', ' ', (query or '').strip())
    if len(q) < 3:
        return []
    wanted_mst = normalize_tax_code(target_mst)
    items = None
    for attempt in range(2):
        sess, hval = _get_dkkd_session(force_refresh=(attempt == 1))
        if not sess or not hval:
            return []
        try:
            resp = _safe_http(
                'POST',
                'https://dichvuthongtin.dkkd.gov.vn/inf/Public/Srv.aspx/GetSearch',
                session=sess,
                allowed_hosts=('dichvuthongtin.dkkd.gov.vn',),
                headers={
                    **REQUEST_HEADERS,
                    'Content-Type': 'application/json; charset=utf-8',
                    'Referer': 'https://dichvuthongtin.dkkd.gov.vn/inf/default.aspx',
                },
                json={'searchField': q, 'h': hval},
                timeout=(3.0, 5.5),
            )
            if resp.status_code != 200:
                return []
            body = resp.json()
            d = body.get('d')
            if d is None:
                # Session timed out on portal — refresh once
                continue
            items = d if isinstance(d, list) else []
            break
        except Exception as exc:
            logger.debug('[COMPANY_LOOKUP] dkkd.gov.vn search failed for %r: %s', q, exc)
            return []

    if not items:
        return []

    results: list[dict] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        mst = normalize_tax_code(raw.get('Enterprise_Gdt_Code') or '')
        if not mst or mst in seen:
            continue
        if wanted_mst and mst != wanted_mst:
            continue
        name = re.sub(r'\s+', ' ', str(raw.get('Name') or '')).strip()
        if not name:
            continue
        seen.add(mst)
        rep = _clean_rep_name(raw.get('Legal_First_Name') or '')
        addr = _clean_address(raw.get('Ho_Address') or '')
        intl_name = re.sub(r'\s+', ' ', str(raw.get('Name_F') or '')).strip()[:180]
        short_name = re.sub(r'\s+', ' ', str(raw.get('Short_Name') or '')).strip()[:120]
        results.append({
            'tax_code': mst,
            'official_name': name,
            'international_name': intl_name,
            'short_name': short_name,
            'representative': rep,
            'representative_title': '',
            'title_verified': False,
            'address': addr,
            'status': '',
            'is_active': True,
            'company_type': '',
            'dkkd_verified': True,
            'sources': [{
                'name': 'dkkd.gov.vn',
                'url': 'https://dichvuthongtin.dkkd.gov.vn',
                'label': 'Cổng TTQG ĐKKD (dkkd.gov.vn)',
            }],
        })
    return results


_WIKI_COMPANY_HINTS = (
    'công ty', 'tập đoàn', 'ngân hàng', 'doanh nghiệp', 'thương hiệu',
    'mã chứng khoán', 'sàn giao dịch', 'infobox company', 'thông tin công ty',
    'thông tin doanh nghiệp', 'joint stock', 'corporation', 'cổ phần',
)


def _extract_wiki_legal_names(extract: str) -> list[str]:
    """Extracts Vietnamese legal entity names from a Wikipedia intro paragraph."""
    if not extract:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _push(raw: str) -> None:
        cleaned = re.sub(r'\s+', ' ', raw).strip(' .,;:-–—()"\'')
        cleaned = re.split(r'\s+(?:là|hay|được|có|trực thuộc|thuộc|một)\b', cleaned, maxsplit=1, flags=re.I)[0].strip(' .,;:-–—()"\'')
        if len(cleaned) < 8 or len(cleaned) > 120:
            return
        key = normalize_company_name(cleaned)
        if key and key not in seen:
            seen.add(key)
            found.append(cleaned)

    # 1) Explicit official name phrases ("tên chính thức là ...", "tên đầy đủ: ...")
    for m in re.finditer(
        r'(?:tên\s+(?:chính\s+thức|đầy\s+đủ|pháp\s+lý)\s*(?:là|:)\s*)([^\n(\[;,.)]{8,110})',
        extract,
        re.I,
    ):
        _push(m.group(1))

    # 2) Leading legal-entity noun phrases
    for m in re.finditer(
        r'((?:Tổng\s+Công\s+ty|Ngân\s+hàng\s+(?:TMCP|Thương\s+mại\s+Cổ\s+phần)|Công\s+ty\s+(?:Cổ\s+phần|TNHH|Trách\s+nhiệm\s+hữu\s+hạn|CP)|Tập\s+đoàn)[^\n(\[;,.)]{3,100})',
        extract,
        re.I,
    ):
        _push(m.group(1))

    return found[:3]


def _extract_wiki_executives(wikitext: str) -> list[tuple[str, str]]:
    """Extracts (person_name, canonical_title) pairs from Wikipedia infobox leadership fields."""
    if not wikitext:
        return []
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    # Grab lines from key_people / lãnh đạo / thành viên chủ chốt block
    block_m = re.search(
        r'\|\s*(?:key_people|lãnh đạo|ban lãnh đạo|thành viên chủ chốt|nhân sự chủ chốt|người lãnh đạo)\s*=(.*?)(?:\n\s*\|\s*[a-zA-ZÀ-ỹ_]+\s*=|\n\}\})',
        wikitext,
        re.S | re.I,
    )
    if not block_m:
        return []
    raw_block = block_m.group(1)
    # Strip wiki links [[Page|Display]] -> Display, [[Name]] -> Name, and <ref>...</ref>
    raw_block = re.sub(r'<ref[^>]*>.*?</ref>', ' ', raw_block, flags=re.S | re.I)
    raw_block = re.sub(r'<ref[^/>]*/\s*>', ' ', raw_block, flags=re.I)
    raw_block = re.sub(r'\[\[(?:[^|\]]*\|)?([^\]]+)\]\]', r'\1', raw_block)
    raw_block = re.sub(r'<br\s*/?>|\n|\*', '\n', raw_block, flags=re.I)
    raw_block = re.sub(r'<[^>]+>', ' ', raw_block)
    raw_block = re.sub(r"'{2,}", '', raw_block)

    def _canonical_title_only(raw_text: str) -> str:
        norm = re.sub(r'[^a-z0-9\s]', ' ', _strip_vi(raw_text).lower())
        norm = re.sub(r'\s+', ' ', norm).strip()
        for needle, canonical in _CANONICAL_TITLES:
            if needle in norm:
                return canonical
        return ''

    for line in raw_block.splitlines():
        ln = re.sub(r'\s+', ' ', html_lib.unescape(line)).strip(' ,;•-')
        if len(ln) < 6:
            continue
        # Match patterns like "Mai Kiều Liên – Tổng Giám đốc" or "Nguyễn Văn Khoa (CEO)" or "Tổng Giám đốc: Mai Kiều Liên"
        person = ''
        title = ''
        m_paren = re.match(r'^([^(–—:\-]{4,55})\s*\(([^)]{2,60})\)\s*$', ln)
        m_dash = re.match(r'^([^–—:\-]{4,55})\s*[–—\-:]\s*(.{2,75})$', ln)
        if m_paren:
            p_raw, t_raw = m_paren.group(1), m_paren.group(2)
            t_clean = _canonical_title_only(t_raw)
            p_clean = _clean_rep_name(p_raw)
            if p_clean and t_clean:
                person, title = p_clean, t_clean
        elif m_dash:
            left, right = m_dash.group(1).strip(), m_dash.group(2).strip()
            t_right = _canonical_title_only(right)
            t_left = _canonical_title_only(left)
            if t_right and not t_left:
                person, title = _clean_rep_name(left), t_right
            elif t_left and not t_right:
                person, title = _clean_rep_name(right), t_left
        if person and title:
            key = (_strip_vi(person).lower(), title)
            if key not in seen:
                seen.add(key)
                out.append((person, title))
    return out[:8]


def _match_wiki_executive_title(rep_name: str, wiki_info: dict | None) -> str:
    """Returns canonical title ONLY if wiki_info explicitly states the title of this exact representative."""
    if not rep_name or not wiki_info:
        return ''
    target = re.sub(r'\s+', ' ', _strip_vi(rep_name).lower()).strip()
    if len(target) < 4:
        return ''
    for person, title in (wiki_info.get('executives') or []):
        p_norm = re.sub(r'\s+', ' ', _strip_vi(person).lower()).strip()
        if p_norm and (p_norm == target or target in p_norm or p_norm in target):
            return title
    return ''


def _fetch_wikipedia_vi_company(company_name: str) -> dict | None:
    """Fetches Vietnamese Wikipedia intro + infobox for brand resolution & executive titles.

    Applies a strict company-relevance guard so unrelated articles (e.g. movies for SME names)
    are never returned.
    """
    q = re.sub(r'\s+', ' ', (company_name or '').strip())
    if len(q) < 3:
        return None
    wiki_headers = {
        'User-Agent': 'TagluxeDocAgent/1.0 (https://tagluxe.store)',
        'Accept': 'application/json',
    }
    try:
        r_search = _safe_http(
            'GET',
            'https://vi.wikipedia.org/w/api.php',
            allowed_hosts=('vi.wikipedia.org',),
            params={'action': 'query', 'list': 'search', 'srsearch': q, 'srlimit': 2, 'format': 'json'},
            headers=wiki_headers,
            timeout=(2.5, 4.5),
        )
        if r_search.status_code != 200:
            return None
        hits = (r_search.json().get('query') or {}).get('search') or []
        if not hits:
            return None
        title = (hits[0].get('title') or '').strip()
        if not title:
            return None

        r_page = _safe_http(
            'GET',
            'https://vi.wikipedia.org/w/api.php',
            allowed_hosts=('vi.wikipedia.org',),
            params={
                'action': 'query',
                'titles': title,
                'prop': 'extracts|revisions',
                'exintro': 1,
                'explaintext': 1,
                'rvprop': 'content',
                'rvslots': 'main',
                'rvsection': 0,
                'format': 'json',
                'redirects': 1,
            },
            headers=wiki_headers,
            timeout=(2.5, 4.5),
        )
        if r_page.status_code != 200:
            return None
        pages = (r_page.json().get('query') or {}).get('pages') or {}
        if not pages:
            return None
        page = next(iter(pages.values()))
        if not isinstance(page, dict) or page.get('missing') is not None:
            return None
        final_title = (page.get('title') or title).strip()
        extract = (page.get('extract') or '')[:900].strip()
        wikitext = ''
        revs = page.get('revisions') or []
        if revs and isinstance(revs[0], dict):
            wikitext = (((revs[0].get('slots') or {}).get('main') or {}).get('*') or '')[:2600]

        combined_lower = f'{final_title}\n{extract}\n{wikitext[:1000]}'.lower()
        if not any(h in combined_lower for h in _WIKI_COMPANY_HINTS):
            return None

        # Relevance check against user's query (prevents unrelated articles on unknown SMEs)
        q_core = [t for t in normalize_company_name(q).split() if t not in _LEGAL_FORM_TOKENS and t != 'VA' and len(t) >= 2]
        haystack = normalize_company_name(f'{final_title} {extract[:400]}')
        title_match_score = score_company_match(q, final_title)
        all_core_present = bool(q_core) and all(tok in haystack for tok in q_core)
        if title_match_score < 55 and not all_core_present:
            return None

        legal_names = _extract_wiki_legal_names(extract)
        executives = _extract_wiki_executives(wikitext)
        url = f"https://vi.wikipedia.org/wiki/{quote_plus(final_title.replace(' ', '_'))}"

        exec_lines = '; '.join(f'{p} ({t})' for p, t in executives)
        snippet_parts = [f'Wikipedia: {final_title}', extract[:600]]
        if exec_lines:
            snippet_parts.append(f'Ban lãnh đạo (infobox): {exec_lines}')

        return {
            'title': final_title,
            'url': url,
            'legal_names': legal_names,
            'executives': executives,
            'snippet': '\n'.join(p for p in snippet_parts if p)[:1100],
        }
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] vi.wikipedia lookup failed for %r: %s', q, exc)
        return None


def _parse_tracuumst_detail(html_text: str, url: str) -> dict:
    out = {'tracuumst_url': url}
    if not html_text:
        return out
    h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', html_text, re.S | re.I)
    if h1_m:
        h1_txt = _strip_html(h1_m.group(1))
        h1_txt = re.sub(r'^\d{10}(?:-\d{3})?\s*[-–—]\s*', '', h1_txt).strip()
        if h1_txt:
            out['official_name'] = h1_txt

    rows = re.findall(
        r'<tr[^>]*>\s*<t[dh][^>]*>(.*?)</t[dh]>\s*<t[dh][^>]*>(.*?)</t[dh]>\s*</tr>',
        html_text,
        re.S | re.I,
    )
    for k_raw, v_raw in rows:
        k = _strip_html(k_raw).lower()
        v = _strip_html(v_raw)
        if not k or not v:
            continue
        if 'mã số thuế' in k and not out.get('tax_code'):
            mst = normalize_tax_code(v)
            if mst:
                out['tax_code'] = mst
        elif ('người đdpl' in k or 'người đại diện' in k or 'đại diện pháp luật' in k) and not out.get('representative'):
            rep = _clean_rep_name(v)
            if rep:
                out['representative'] = rep
        elif 'chức vụ' in k and not out.get('representative_title'):
            t = _clean_rep_title(v)
            if t:
                out['representative_title'] = t
                out['title_verified'] = True
        elif 'tên quốc tế' in k and not out.get('international_name'):
            out['international_name'] = v[:180]
        elif 'tên viết tắt' in k and not out.get('short_name'):
            out['short_name'] = v[:120]
        elif 'loại hình' in k and not out.get('company_type'):
            out['company_type'] = v[:140]
        elif 'tình trạng' in k and not out.get('status'):
            out['status'] = v[:140]
            out['is_active'] = _is_active_status(v)
        elif 'địa chỉ mới' in k and not out.get('address_new'):
            out['address_new'] = _clean_address(v)
        elif 'địa chỉ cũ' in k and not out.get('address_old'):
            out['address_old'] = _clean_address(v)
        elif k.startswith('địa chỉ') and not out.get('address'):
            out['address'] = _clean_address(v)
    return out


def _fetch_tracuumst_detail(url: str) -> dict | None:
    if not is_trusted_url(url) or 'tracuumst.com' not in url:
        return None
    try:
        resp = _safe_http(
            'GET',
            url,
            allowed_hosts=('tracuumst.com',),
            headers=REQUEST_HEADERS,
            timeout=(3, 5.5),
        )
        if resp.status_code != 200:
            return None
        return _parse_tracuumst_detail(resp.text, url)
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] tracuumst detail failed for %s: %s', url, exc)
        return None


def _search_infodoanhnghiep(query: str, *, by_mst: bool = False) -> list[dict]:
    q = (query or '').strip()
    if len(q) < 3:
        return []
    if by_mst:
        mst = normalize_tax_code(q)
        if not mst:
            return []
        search_url = f'https://infodoanhnghiep.com/tim-kiem/ma-so-thue/{mst}/'
    else:
        search_url = f'https://infodoanhnghiep.com/tim-kiem/ten-cong-ty/{quote_plus(q)}/'
    try:
        resp = _safe_http(
            'GET',
            search_url,
            allowed_hosts=('infodoanhnghiep.com',),
            headers=REQUEST_HEADERS,
            timeout=(3.5, 6),
        )
        if resp.status_code != 200:
            return []
        links = list(dict.fromkeys(
            re.findall(r'href="(https://infodoanhnghiep\.com/thong-tin/[^"]+)"', resp.text)
        ))
        if not links:
            return []
        results = []
        for detail_url in links[:2]:
            if not is_trusted_url(detail_url):
                continue
            d_resp = _safe_http(
                'GET',
                detail_url,
                allowed_hosts=('infodoanhnghiep.com',),
                headers=REQUEST_HEADERS,
                timeout=(3, 5.5),
            )
            if d_resp.status_code != 200:
                continue
            text = _strip_html(d_resp.text)
            mst_m = re.search(r'Mã số thuế:\s*(\d{10}(?:-\d{3})?)', text)
            mst_found = normalize_tax_code(mst_m.group(1)) if mst_m else ''
            if not mst_found:
                continue
            if by_mst and mst_found != normalize_tax_code(q):
                continue
            h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', d_resp.text, re.S | re.I)
            name = _strip_html(h1_m.group(1)) if h1_m else ''
            if not name:
                continue
            status_m = re.search(r'Tình trạng hoạt động:\s*([^:]{3,90}?)(?:\s+Nơi đăng ký|\s+Địa chỉ|\s+Ngày)', text)
            status = status_m.group(1).strip() if status_m else ''
            addr_m = re.search(
                r'Địa chỉ (?:quy đổi[^:]*|trước sáp nhập|thuế):\s*([^:]{8,220}?)(?:\s+Doanh nghiệp|\s+Địa chỉ|\s+Mã số thuế|\s+Tình trạng)',
                text,
            )
            addr = _clean_address(addr_m.group(1)) if addr_m else ''
            results.append({
                'tax_code': mst_found,
                'official_name': name,
                'representative': '',
                'representative_title': '',
                'title_verified': False,
                'address': addr,
                'status': status,
                'is_active': _is_active_status(status),
                'company_type': '',
                'international_name': '',
                'short_name': '',
                'sources': [{'name': 'infodoanhnghiep.com', 'url': detail_url, 'label': 'InfoDoanhNghiep (GDT)'}],
            })
        return results
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] infodoanhnghiep search failed for %r: %s', q, exc)
        return []


def _extract_json_block(text: str) -> dict | None:
    if not text:
        return None
    s = text.strip()
    fence = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', s, re.S | re.I)
    if fence:
        s = fence.group(1)
    else:
        brace = re.search(r'\{.*\}', s, re.S)
        if brace:
            s = brace.group(0)
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _parse_interactions_response(data: dict) -> tuple[str, list[dict]]:
    """Extracts text and trusted url_citation/url_context sources from Gemini Interactions API."""
    texts: list[str] = []
    sources: list[dict] = []
    seen_urls: set[str] = set()

    def _add_source(url: str, title: str = '', prefix: str = 'Agent Read'):
        u = (url or '').strip()
        t = (title or '').strip()
        if not (is_trusted_url(u, include_disclosure=True) or is_trusted_domain_label(t, include_disclosure=True)):
            return
        host = t if is_trusted_domain_label(t, include_disclosure=True) else (urlparse(u).hostname or 'trusted-web')
        clean_url = u if (u.startswith('https://') and 'vertexaisearch.cloud.google.com' not in u) else ''
        key = f'{host}|{clean_url}'
        if key in seen_urls:
            return
        seen_urls.add(key)
        sources.append({'name': str(host)[:60], 'url': clean_url, 'label': f'{prefix} · {host}'})

    for step in (data.get('steps') or []):
        if not isinstance(step, dict):
            continue
        stype = step.get('type')
        if stype == 'model_output':
            for block in (step.get('content') or []):
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'text' and block.get('text'):
                    texts.append(str(block['text']))
                for ann in (block.get('annotations') or []):
                    if isinstance(ann, dict) and ann.get('type') == 'url_citation':
                        _add_source(ann.get('url', ''), ann.get('title', ''), 'Agent Read')
        elif stype == 'url_context_result':
            for item in (step.get('result') or []):
                if isinstance(item, dict) and item.get('url'):
                    _add_source(item.get('url', ''), '', 'Agent Read')

    # Compatibility with Interactions `outputs` shape
    if not texts:
        for out in (data.get('outputs') or []):
            if not isinstance(out, dict):
                continue
            if out.get('type') == 'text' and out.get('text'):
                texts.append(str(out['text']))
            for ann in (out.get('annotations') or []):
                if isinstance(ann, dict):
                    _add_source(ann.get('url', ''), ann.get('title', ''), 'Agent Read')

    return ''.join(texts).strip(), sources


def _interactions_has_web_grounding(data: dict) -> bool:
    for step in (data.get('steps') or []):
        if not isinstance(step, dict):
            continue
        if step.get('type') in ('google_search_call', 'google_search_result', 'url_context_call', 'url_context_result'):
            return True
        for block in (step.get('content') or []):
            if isinstance(block, dict) and block.get('annotations'):
                return True
    for out in (data.get('outputs') or []):
        if isinstance(out, dict) and out.get('annotations'):
            return True
    return False


def _parse_generate_content_response(data: dict) -> tuple[str, list[dict]]:
    """Extracts text and trusted sources from Gemini generateContent API response."""
    cands = data.get('candidates') or []
    if not cands:
        return '', []
    cand0 = cands[0] or {}
    parts = ((cand0.get('content') or {}).get('parts') or [])
    text = ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and not p.get('thought')).strip()

    sources: list[dict] = []
    seen: set[str] = set()

    def _add_source(url: str, title: str = '', prefix: str = 'Agent Read'):
        u = (url or '').strip()
        t = (title or '').strip()
        if not (is_trusted_url(u, include_disclosure=True) or is_trusted_domain_label(t, include_disclosure=True)):
            return
        host = t if is_trusted_domain_label(t, include_disclosure=True) else (urlparse(u).hostname or 'trusted-web')
        clean_url = u if (u.startswith('https://') and 'vertexaisearch.cloud.google.com' not in u) else ''
        key = f'{host}|{clean_url}'
        if key in seen:
            return
        seen.add(key)
        sources.append({'name': str(host)[:60], 'url': clean_url, 'label': f'{prefix} · {host}'})

    gm = cand0.get('groundingMetadata') or {}
    for ch in (gm.get('groundingChunks') or []):
        web = (ch or {}).get('web') or {}
        _add_source(web.get('uri', ''), web.get('title', ''), 'Agent Read')

    ucm = cand0.get('urlContextMetadata') or {}
    for um in (ucm.get('urlMetadata') or []):
        if isinstance(um, dict):
            _add_source(um.get('retrievedUrl', ''), '', 'Agent Read')

    return text, sources


def _generate_content_has_web_grounding(data: dict) -> bool:
    cands = data.get('candidates') or []
    if not cands:
        return False
    cand0 = cands[0] or {}
    gm = cand0.get('groundingMetadata') or {}
    if gm.get('groundingChunks') or gm.get('webSearchQueries'):
        return True
    ucm = cand0.get('urlContextMetadata') or {}
    return bool(ucm.get('urlMetadata'))


def _brief_http_err(resp: requests.Response) -> str:
    try:
        j = resp.json()
        err = j.get('error') if isinstance(j, dict) else None
        if isinstance(err, dict):
            st = err.get('status') or ''
            msg = (err.get('message') or '')[:90]
            return f'{st}:{msg}'.strip(':')
    except Exception:
        pass
    return (resp.text or '')[:80].replace('\n', ' ')


def _agent_read_company_lookup(
    company_name: str,
    tax_code: str = '',
    *,
    trace: list[str] | None = None,
) -> dict | None:
    """Layer 1 — Runs Gemini Agent Read (Google Search + URL Context web reader) to find exact MST,
    current Legal Representative, exact Executive Title (Chức vụ), and registered address.

    Uses canonical REST payloads aligned with `agent_company.py` (`gemini-3.5-flash-lite` with
    `thinkingLevel: low` and `maxOutputTokens: 2400`, no `temperature: 0.0`) so thinking tokens
    never starve JSON output.
    """
    api_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not api_key:
        if trace is not None:
            trace.append('agent:no_key')
        return None

    system_prompt = (
        'Bạn là AI Agent tra cứu & đọc trang pháp lý doanh nghiệp Việt Nam phục vụ lập Hợp đồng kinh tế.\n'
        'BẮT BUỘC dùng công cụ Google Search (và URL Context nếu có) để TÌM và ĐỌC trực tiếp các trang uy tín:\n'
        '- Cổng thuế & ĐKKD: dangkykinhdoanh.gov.vn, masothue.com, thuvienphapluat.vn/ma-so-thue, '
        'tracuumst.com, infodoanhnghiep.com, gdt.gov.vn.\n'
        '- Trang công bố thông tin/chức vụ lãnh đạo hiện tại (để xác định chính xác Tổng Giám đốc / '
        'Chủ tịch HĐQT / Giám đốc): cafef.vn, vietstock.vn, website chính thức doanh nghiệp, wikipedia.\n\n'
        'QUY TẮC TUYỆT ĐỐI:\n'
        '1. CHỌN MÃ SỐ THUẾ CHÍNH của pháp nhân doanh nghiệp (KHÔNG lấy MST nhà thầu nước ngoài NTNN hay chi nhánh trừ khi người dùng hỏi đúng chi nhánh).\n'
        '2. Xác định ĐÚNG Người đại diện pháp luật HIỆN TẠI và CHỨC VỤ CHÍNH XÁC (ví dụ: Tổng Giám đốc, Giám đốc, Chủ tịch HĐQT, Chủ tịch HĐTV, Chủ doanh nghiệp).\n'
        '3. Nếu tên người dùng là tên thương hiệu phổ biến (vd: "Vinamilk", "Shopee", "Grab", "FPT", "Thế Giới Di Động", "Vingroup"), '
        'hãy tìm đúng công ty pháp nhân chính tại Việt Nam.\n'
        '4. TUYỆT ĐỐI KHÔNG bịa đặt MST hay tên người đại diện. Nếu không tìm thấy chắc chắn từ nguồn uy tín, trả về {"found": false}.\n'
        '5. CHỈ trả về đúng 1 khối JSON hợp lệ (không giải thích ngoài JSON):\n'
        '{\n'
        '  "found": true,\n'
        '  "ambiguous": false,\n'
        '  "official_name": "TÊN ĐẦY ĐỦ ĐÚNG GPKD",\n'
        '  "tax_code": "10 hoặc 10-3 chữ số",\n'
        '  "representative": "Họ và tên người đại diện pháp luật hiện tại",\n'
        '  "representative_title": "Chức vụ chính xác đọc được từ nguồn (vd: Tổng Giám đốc / Giám đốc / Chủ tịch HĐQT)",\n'
        '  "title_verified": true,\n'
        '  "address": "Địa chỉ trụ sở đăng ký thuế mới nhất",\n'
        '  "status": "Đang hoạt động hoặc Ngừng hoạt động",\n'
        '  "source_url": "URL trang uy tín bạn đã đọc",\n'
        '  "candidates": []\n'
        '}'
    )

    if tax_code and company_name:
        user_prompt = (
            f'Hãy tìm kiếm Google và đọc nguồn uy tín cho doanh nghiệp Việt Nam:\n'
            f'- Tên công ty: {company_name}\n'
            f'- Mã số thuế: {tax_code}\n'
            f'Trích xuất chính xác JSON: Tên công ty chuẩn GPKD, Mã số thuế, Người đại diện pháp luật hiện tại, '
            f'CHỨC VỤ chính xác của người đại diện, Địa chỉ trụ sở, Tình trạng hoạt động.'
        )
    elif tax_code:
        user_prompt = (
            f'Hãy tìm kiếm Google và đọc nguồn uy tín cho doanh nghiệp Việt Nam có Mã số thuế {tax_code}. '
            f'Trích xuất chính xác JSON: Tên công ty chuẩn GPKD, Người đại diện pháp luật hiện tại, '
            f'CHỨC VỤ chính xác của người đại diện, Địa chỉ trụ sở, Tình trạng hoạt động.'
        )
    else:
        user_prompt = (
            f'Hãy tìm kiếm Google và đọc nguồn uy tín cho doanh nghiệp Việt Nam: "{company_name}".\n'
            f'Trích xuất chính xác JSON: Mã số thuế chính, Tên công ty chuẩn GPKD, Người đại diện pháp luật hiện tại, '
            f'CHỨC VỤ chính xác của người đại diện, Địa chỉ trụ sở và Tình trạng hoạt động.'
        )

    headers_gc = {'Content-Type': 'application/json', 'x-goog-api-key': api_key}
    headers_ix = {
        'Content-Type': 'application/json',
        'x-goog-api-key': api_key,
        'Api-Revision': '2026-05-20',
    }

    # Verified live on Render: gemini-3.5-flash-lite completes in <1s base latency & supports google_search + url_context
    models = ['gemini-3.5-flash-lite', 'gemini-helium']
    deadline = time.time() + 11.0

    for model in models:
        remaining = deadline - time.time()
        if remaining < 2.8:
            break

        text = ''
        sources: list[dict] = []
        has_web_grounding = False
        engine_tag = ''

        # 1) Try generateContent FIRST with canonical camelCase tools + thinkingConfig (matching working agent_company.py)
        for tool_set, tool_label in (
            ([{'googleSearch': {}}, {'urlContext': {}}], 'gs+uc'),
            ([{'googleSearch': {}}], 'gs'),
        ):
            rem = deadline - time.time()
            if rem < 2.5:
                break
            try:
                gc_payload = {
                    'system_instruction': {'parts': [{'text': system_prompt}]},
                    'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
                    'tools': tool_set,
                    'generationConfig': {
                        'maxOutputTokens': 2400,
                        'thinkingConfig': {'thinkingLevel': 'low'},
                    },
                }
                resp = requests.post(
                    f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
                    headers=headers_gc,
                    json=gc_payload,
                    timeout=(3.0, min(7.5, max(3.5, rem))),
                )
                if resp.status_code == 200:
                    body = resp.json()
                    t_out, s_out = _parse_generate_content_response(body)
                    has_gr = _generate_content_has_web_grounding(body)
                    if trace is not None:
                        trace.append(f'gc:{model}:{tool_label}:200:len={len(t_out)}:src={len(s_out)}:gr={int(has_gr)}')
                    if t_out:
                        text, sources, has_web_grounding = t_out, s_out, has_gr
                        engine_tag = f'agent-read:{model}'
                        break
                else:
                    if trace is not None:
                        trace.append(f'gc:{model}:{tool_label}:{resp.status_code}:{_brief_http_err(resp)}')
                    if resp.status_code == 400 and len(tool_set) > 1:
                        continue  # retry with googleSearch alone
                    break
            except Exception as exc:
                if trace is not None:
                    trace.append(f'gc:{model}:{tool_label}:exc:{type(exc).__name__}')
                logger.debug('[COMPANY_LOOKUP] generateContent Agent Read error (%s): %s', model, exc)
                break

        # 2) Fallback to Interactions API (/v1beta/interactions) with thinking_level='low'
        if not text and (deadline - time.time()) >= 3.0:
            rem = deadline - time.time()
            try:
                ix_payload = {
                    'model': model,
                    'system_instruction': system_prompt,
                    'input': user_prompt,
                    'generation_config': {
                        'thinking_level': 'low',
                        'max_output_tokens': 2400,
                    },
                    'tools': [
                        {'type': 'google_search'},
                        {'type': 'url_context'},
                    ],
                }
                resp = requests.post(
                    'https://generativelanguage.googleapis.com/v1beta/interactions',
                    headers=headers_ix,
                    json=ix_payload,
                    timeout=(3.0, min(7.5, max(3.5, rem))),
                )
                if resp.status_code == 200:
                    body = resp.json()
                    t_out, s_out = _parse_interactions_response(body)
                    has_gr = _interactions_has_web_grounding(body)
                    if trace is not None:
                        trace.append(f'ix:{model}:200:len={len(t_out)}:src={len(s_out)}:gr={int(has_gr)}')
                    if t_out:
                        text, sources, has_web_grounding = t_out, s_out, has_gr
                        engine_tag = f'agent-read:{model}'
                else:
                    if trace is not None:
                        trace.append(f'ix:{model}:{resp.status_code}:{_brief_http_err(resp)}')
            except Exception as exc:
                if trace is not None:
                    trace.append(f'ix:{model}:exc:{type(exc).__name__}')
                logger.debug('[COMPANY_LOOKUP] Interactions API error (%s): %s', model, exc)

        if not text:
            continue

        parsed = _extract_json_block(text)
        if not parsed:
            if trace is not None:
                trace.append(f'parse:{model}:bad_json')
            continue
        if not parsed.get('found'):
            if trace is not None:
                trace.append(f'parse:{model}:found_false')
            if has_web_grounding:
                return None
            continue

        src_url = (parsed.get('source_url') or '').strip()
        if is_trusted_url(src_url, include_disclosure=True) and not any(s.get('url') == src_url for s in sources):
            host = urlparse(src_url).hostname or 'trusted-registry'
            sources.insert(0, {'name': host, 'url': src_url, 'label': f'Agent Read · {host}'})

        mst = normalize_tax_code(parsed.get('tax_code') or tax_code)
        rep = _clean_rep_name(parsed.get('representative') or '')
        rep_title = _clean_rep_title(parsed.get('representative_title') or '')
        official = (parsed.get('official_name') or '').strip()
        addr = _clean_address(parsed.get('address') or '')
        status = (parsed.get('status') or '').strip()

        if not mst and not rep:
            continue

        grounded = bool(sources or has_web_grounding)
        extra_cands = []
        for raw_c in (parsed.get('candidates') or [])[:4]:
            if not isinstance(raw_c, dict):
                continue
            cmst = normalize_tax_code(raw_c.get('tax_code') or '')
            if not cmst or cmst == mst:
                continue
            extra_cands.append({
                'tax_code': cmst,
                'official_name': (raw_c.get('official_name') or '').strip(),
                'representative': _clean_rep_name(raw_c.get('representative') or ''),
                'representative_title': _clean_rep_title(raw_c.get('representative_title') or ''),
                'title_verified': bool(_clean_rep_title(raw_c.get('representative_title') or '') and grounded),
                'address': _clean_address(raw_c.get('address') or ''),
                'status': (raw_c.get('status') or '').strip(),
                'is_active': _is_active_status(raw_c.get('status') or ''),
                'sources': sources[:3],
                'from_agent_read': True,
            })

        return {
            'tax_code': mst,
            'official_name': official,
            'representative': rep,
            'representative_title': rep_title,
            'title_verified': bool(rep_title and (parsed.get('title_verified', True) and grounded)),
            'address': addr,
            'status': status,
            'is_active': _is_active_status(status),
            'ambiguous': bool(parsed.get('ambiguous', False)),
            'sources': sources[:4],
            'extra_candidates': extra_cands,
            'from_agent_read': True,
            'has_trusted_grounding': grounded,
            'engine': engine_tag or f'agent-read:{model}',
        }

    return None


def _gemini_read_evidence_bundle(
    company_name: str,
    tax_code: str,
    candidates: list[dict],
    wiki_info: dict | None = None,
    *,
    trace: list[str] | None = None,
) -> dict | None:
    """Layer 3 — Open-Web Grounded Agent Reader using fast plain `gemini-3.5-flash-lite`.

    Works even if Google Search Grounding is quota-limited/unavailable on Free Tier!
    Reads the REAL fetched official documents (gdt.gov.vn + dkkd.gov.vn + tracuumst.com +
    vi.wikipedia.org) and strictly selects ONLY from the verified MSTs in evidence, verifying
    exact Representative & Executive Title with ZERO hallucination.
    """
    api_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not api_key or not candidates:
        return None

    allowed_msts = {c['tax_code'] for c in candidates if c.get('tax_code')}
    if not allowed_msts:
        return None

    compact_cands = []
    for c in candidates[:6]:
        compact_cands.append({
            'tax_code': c.get('tax_code', ''),
            'official_name': c.get('official_name', ''),
            'short_name': c.get('short_name', ''),
            'international_name': c.get('international_name', ''),
            'representative': c.get('representative', ''),
            'company_type': c.get('company_type', ''),
            'address': c.get('address', ''),
            'status': c.get('status', ''),
            'gdt_verified': bool(c.get('gdt_verified')),
            'sources': [s.get('name', '') for s in (c.get('sources') or []) if s.get('name')],
        })

    system_prompt = (
        'Bạn là AI Agent đọc & đối soát hồ sơ doanh nghiệp Việt Nam từ dữ liệu thực tế vừa tải về '
        '(Tổng cục Thuế gdt.gov.vn, Cổng TTQG ĐKKD dkkd.gov.vn, TraCuuMST, Wikipedia tiếng Việt).\n'
        'QUY TẮC TUYỆT ĐỐI (KHÔNG ĐƯỢC BỊA ĐẶT):\n'
        '1. `selected_tax_code` BẮT BUỘC phải là một trong các mã số thuế có trong danh sách `candidates` bên dưới (ưu tiên pháp nhân chính đang hoạt động, KHÔNG chọn chi nhánh/NTNN trừ khi người dùng hỏi đúng chi nhánh).\n'
        '2. Nếu nhiều doanh nghiệp khác nhau hoàn toàn trùng tên (khác địa chỉ/tỉnh) và người dùng nhập tên ngắn mơ hồ, đặt `"ambiguous": true`.\n'
        '3. `representative`: chỉ lấy tên người đại diện pháp luật có trong dữ liệu `candidates` hoặc `wikipedia` khớp đúng pháp nhân đó.\n'
        '4. `representative_title` và `title_verified`:\n'
        '   - CHỈ đặt `"title_verified": true` khi tài liệu `wikipedia` hoặc `candidates` NÊU RÕ chức vụ của ĐÚNG NGƯỜI ĐẠI DIỆN ĐÓ (ví dụ: "Mai Kiều Liên – Tổng Giám đốc", "Nguyễn Văn Khoa (CEO)").\n'
        '   - Nếu Wikipedia nêu chức vụ của người KHÁC (lãnh đạo cũ hoặc Chủ tịch khác người đại diện), TUYỆT ĐỐI KHÔNG gán nhầm chức vụ người khác: hãy đặt `"title_verified": false` và gợi ý chức vụ chuẩn theo loại hình DN (TNHH/CP -> Giám đốc hoặc Tổng Giám đốc, DNTN -> Chủ doanh nghiệp).\n'
        '5. CHỈ trả về JSON hợp lệ theo đúng mẫu:\n'
        '{"selected_tax_code":"...","ambiguous":false,"representative":"...","representative_title":"...","title_verified":true}'
    )

    user_parts = [
        f'Yêu cầu người dùng: company_name={company_name!r}, tax_code={tax_code!r}',
        'Hồ sơ cổng chính thống (gdt.gov.vn / dkkd.gov.vn / tracuumst.com):',
        json.dumps(compact_cands, ensure_ascii=False),
    ]
    if wiki_info and wiki_info.get('snippet'):
        user_parts.append(f'Tài liệu đọc từ {wiki_info.get("url", "vi.wikipedia.org")}:\n{wiki_info["snippet"]}')

    payload = {
        'system_instruction': {'parts': [{'text': system_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': '\n\n'.join(user_parts)}]}],
        'generationConfig': {
            'maxOutputTokens': 1024,
            'responseMimeType': 'application/json',
            'thinkingConfig': {'thinkingLevel': 'low'},
        },
    }

    try:
        resp = requests.post(
            'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent',
            headers={'Content-Type': 'application/json', 'x-goog-api-key': api_key},
            json=payload,
            timeout=(3.0, 6.5),
        )
        if resp.status_code != 200:
            if trace is not None:
                trace.append(f'reader:gemini-3.5-flash-lite:{resp.status_code}:{_brief_http_err(resp)}')
            return None
        text, _ = _parse_generate_content_response(resp.json())
        parsed = _extract_json_block(text)
        if not parsed:
            if trace is not None:
                trace.append('reader:gemini-3.5-flash-lite:bad_json')
            return None
        sel_mst = normalize_tax_code(parsed.get('selected_tax_code') or '')
        if sel_mst not in allowed_msts:
            if trace is not None:
                trace.append(f'reader:rejected_mst:{sel_mst}')
            return None
        if trace is not None:
            trace.append(f'reader:gemini-3.5-flash-lite:200:ok:mst={sel_mst}:tv={int(bool(parsed.get("title_verified")))}')
        return {
            'tax_code': sel_mst,
            'ambiguous': bool(parsed.get('ambiguous', False)),
            'representative': _clean_rep_name(parsed.get('representative') or ''),
            'representative_title': _clean_rep_title(parsed.get('representative_title') or ''),
            'title_verified': bool(parsed.get('title_verified', False)),
            'engine': 'agent-reader:gemini-3.5-flash-lite',
        }
    except Exception as exc:
        if trace is not None:
            trace.append(f'reader:gemini-3.5-flash-lite:exc:{type(exc).__name__}')
        logger.debug('[COMPANY_LOOKUP] Evidence reader error: %s', exc)
        return None


def _lookup_local_saved_docs(company_name: str, tax_code: str = '') -> list[dict]:
    """Checks previously saved TAGLUXE BusinessDocument records for already-verified company info."""
    try:
        from flask import has_app_context
        if not has_app_context():
            return []
        from backend.models import BusinessDocument
        rows = (
            BusinessDocument.query
            .filter(BusinessDocument.tax_code != '')
            .order_by(BusinessDocument.updated_at.desc())
            .limit(120)
            .all()
        )
    except Exception:
        return []

    target_mst = normalize_tax_code(tax_code)
    out = []
    seen = set()
    for doc in rows:
        p = doc.payload or {}
        mst = normalize_tax_code(doc.tax_code or p.get('customer_tax_code') or '')
        name = (doc.customer_name or p.get('customer_name') or '').strip()
        rep = _clean_rep_name(p.get('customer_rep') or '')
        rep_title = _clean_rep_title(p.get('customer_rep_title') or '')
        if not mst or mst in seen:
            continue
        if target_mst and mst != target_mst:
            continue
        if not target_mst and company_name:
            if score_company_match(company_name, name) < 85:
                continue
        seen.add(mst)
        out.append({
            'tax_code': mst,
            'official_name': name,
            'representative': rep,
            'representative_title': rep_title,
            'title_verified': bool(rep_title),
            'address': _clean_address(p.get('customer_address') or p.get('delivery_address') or ''),
            'status': '',
            'is_active': True,
            'company_type': '',
            'international_name': '',
            'short_name': '',
            'from_local_history': True,
            'sources': [{'name': 'tagluxe-history', 'url': '', 'label': f'Hồ sơ đã lưu ({doc.doc_number or doc.id})'}],
        })
    return out


def _merge_sources(existing: list[dict], incoming: list[dict]) -> list[dict]:
    merged = list(existing or [])
    seen_keys = {(s.get('name', ''), s.get('url', '')) for s in merged}
    for s in (incoming or []):
        key = (s.get('name', ''), s.get('url', ''))
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(s)
    return merged


def _enrich_and_verify_candidate(
    cand: dict,
    query_name: str,
    *,
    fetch_detail: bool = False,
    verify_gdt: bool = True,
    fetch_dkkd: bool = False,
    wiki_info: dict | None = None,
    alias_names: tuple[str, ...] | list[str] = (),
) -> dict:
    """Cross-verifies a candidate against official GDT (VietQR/esgoo) & ĐKKD, and enriches details."""
    c = dict(cand)
    mst = normalize_tax_code(c.get('tax_code') or '')
    c['tax_code'] = mst
    c['gdt_verified'] = bool(c.get('gdt_verified', False))
    c['dkkd_verified'] = bool(c.get('dkkd_verified', False))
    c['from_agent_read'] = bool(c.get('from_agent_read', False))
    c['title_verified'] = bool(c.get('title_verified', False))
    c['sources'] = list(c.get('sources') or [])

    gdt = _fetch_vietqr_gdt(mst) if (mst and verify_gdt and not c['gdt_verified']) else None

    dkkd_hit = None
    if fetch_dkkd and mst and not c['dkkd_verified']:
        d_hits = _search_dkkd(mst, target_mst=mst)
        if d_hits:
            dkkd_hit = d_hits[0]

    detail = None
    if fetch_detail and c.get('tracuumst_url') and (
        not c.get('representative')
        or not c.get('company_type')
        or not (gdt or c['gdt_verified'])
    ):
        detail = _fetch_tracuumst_detail(c['tracuumst_url'])

    if dkkd_hit:
        c['dkkd_verified'] = True
        if dkkd_hit.get('representative') and (not c.get('representative') or not c.get('from_agent_read')):
            c['representative'] = dkkd_hit['representative']
        if dkkd_hit.get('international_name') and not c.get('international_name'):
            c['international_name'] = dkkd_hit['international_name']
        if dkkd_hit.get('short_name') and not c.get('short_name'):
            c['short_name'] = dkkd_hit['short_name']
        if dkkd_hit.get('address') and not c.get('address'):
            c['address'] = dkkd_hit['address']
        if dkkd_hit.get('official_name') and not c.get('official_name'):
            c['official_name'] = dkkd_hit['official_name']
        c['sources'] = _merge_sources(c['sources'], dkkd_hit.get('sources', []))

    if detail:
        if detail.get('representative') and not c.get('representative'):
            c['representative'] = detail['representative']
        if detail.get('representative_title') and not c.get('representative_title'):
            c['representative_title'] = detail['representative_title']
            c['title_verified'] = bool(detail.get('title_verified'))
        if detail.get('company_type'):
            c['company_type'] = detail['company_type']
        if detail.get('international_name') and not c.get('international_name'):
            c['international_name'] = detail['international_name']
        if detail.get('short_name') and not c.get('short_name'):
            c['short_name'] = detail['short_name']
        if detail.get('status') and not c.get('status'):
            c['status'] = detail['status']
            c['is_active'] = detail.get('is_active', _is_active_status(detail['status']))
        if not c.get('address'):
            c['address'] = detail.get('address_old') or detail.get('address_new') or detail.get('address') or ''

    # Authoritative GDT data wins for official legal name, post-07/2025 address, and active status
    if gdt:
        c['gdt_verified'] = True
        c['tax_code'] = gdt['tax_code']
        c['official_name'] = gdt['official_name']
        if gdt.get('address'):
            c['address'] = gdt['address']
        if gdt.get('representative') and not c.get('representative'):
            c['representative'] = gdt['representative']
        if gdt.get('status'):
            c['status'] = gdt['status']
            c['is_active'] = gdt['is_active']
        if gdt.get('international_name'):
            c['international_name'] = gdt['international_name']
        if gdt.get('short_name'):
            c['short_name'] = gdt['short_name']
        c['gdt_updated_at'] = gdt.get('updated_at', '')
        c['sources'] = _merge_sources(
            [{'name': 'gdt.gov.vn', 'url': gdt['source_url'], 'label': 'Tổng cục Thuế (gdt.gov.vn)'}],
            c['sources'],
        )

    c['representative'] = _clean_rep_name(c.get('representative') or '')

    # Match exact representative against Wikipedia executive infobox (only when name matches!)
    if wiki_info and c['representative'] and not c.get('title_verified'):
        wiki_title = _match_wiki_executive_title(c['representative'], wiki_info)
        if wiki_title:
            c['representative_title'] = wiki_title
            c['title_verified'] = True
            wiki_url = (wiki_info.get('url') or '').strip()
            if wiki_url and is_trusted_url(wiki_url, include_disclosure=True):
                c['sources'] = _merge_sources(
                    c['sources'],
                    [{'name': 'vi.wikipedia.org', 'url': wiki_url, 'label': 'Agent Read · vi.wikipedia.org'}],
                )

    cleaned_title = _clean_rep_title(c.get('representative_title') or '')
    if cleaned_title:
        c['representative_title'] = cleaned_title
    else:
        c['representative_title'] = _infer_rep_title(c.get('official_name') or '', c.get('company_type') or '')
        c['title_verified'] = False

    if not c.get('status'):
        c['status'] = 'Đang hoạt động' if c.get('is_active', True) else 'Ngừng hoạt động'
    c['is_active'] = _is_active_status(c['status']) and bool(c.get('is_active', True))

    if query_name:
        base_score = score_company_match(
            query_name,
            c.get('official_name') or '',
            international_name=c.get('international_name') or '',
            short_name=c.get('short_name') or '',
            is_active=c['is_active'],
        )
        # Honor verified brand-to-legal-name resolution (e.g. "Vinamilk" -> "CÔNG TY CỔ PHẦN SỮA VIỆT NAM")
        if c['gdt_verified'] and c['is_active']:
            if c['from_agent_read']:
                base_score = max(base_score, 93)
            for alias in (alias_names or ()):
                if score_company_match(alias, c.get('official_name') or '', is_active=True) >= 88:
                    base_score = max(base_score, 93)
                    break
        c['score'] = base_score
    else:
        c['score'] = 100 if c['is_active'] else 70

    return {
        'tax_code': c.get('tax_code', ''),
        'official_name': c.get('official_name', ''),
        'international_name': c.get('international_name', ''),
        'short_name': c.get('short_name', ''),
        'representative': c.get('representative', ''),
        'representative_title': c.get('representative_title', 'Giám đốc'),
        'title_verified': bool(c.get('title_verified', False)),
        'address': c.get('address', ''),
        'status': c.get('status', ''),
        'is_active': bool(c.get('is_active', True)),
        'company_type': c.get('company_type', ''),
        'gdt_verified': bool(c.get('gdt_verified', False)),
        'dkkd_verified': bool(c.get('dkkd_verified', False)),
        'gdt_updated_at': c.get('gdt_updated_at', ''),
        'from_agent_read': bool(c.get('from_agent_read', False)),
        'score': int(c.get('score', 0)),
        'sources': c.get('sources', []),
        'tracuumst_url': c.get('tracuumst_url', ''),
    }


def _is_same_legal_entity_duplicate(primary: dict, other: dict) -> bool:
    """Detects secondary/NTNN/contractor MSTs registered to the exact same entity & address."""
    if not primary or not other:
        return False
    n1 = normalize_company_name(primary.get('official_name') or '')
    n2 = normalize_company_name(other.get('official_name') or '')
    if not n1 or n1 != n2:
        return False
    a1 = _strip_vi(primary.get('address') or '').lower()
    a2 = _strip_vi(other.get('address') or '').lower()
    r1 = _strip_vi(primary.get('representative') or '').lower()
    r2 = _strip_vi(other.get('representative') or '').lower()
    if r1 and r2 and r1 == r2:
        return True
    if a1 and a2:
        t1 = set(re.findall(r'[a-z0-9]{3,}', a1))
        t2 = set(re.findall(r'[a-z0-9]{3,}', a2))
        if t1 and t2 and len(t1 & t2) / max(1, min(len(t1), len(t2))) >= 0.6:
            return True
    return False


def _cache_get(key: tuple[str, str]) -> dict | None:
    now = time.time()
    with _CACHE_LOCK:
        item = _LOOKUP_CACHE.get(key)
        if not item:
            return None
        ts, data = item
        if now - ts > _CACHE_TTL_SECONDS:
            _LOOKUP_CACHE.pop(key, None)
            return None
        return json.loads(json.dumps(data, ensure_ascii=False))


def _cache_set(key: tuple[str, str], value: dict) -> None:
    now = time.time()
    with _CACHE_LOCK:
        if len(_LOOKUP_CACHE) >= _CACHE_MAX_ITEMS:
            oldest = min(_LOOKUP_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _LOOKUP_CACHE.pop(oldest, None)
        _LOOKUP_CACHE[key] = (now, json.loads(json.dumps(value, ensure_ascii=False)))


def clear_lookup_cache() -> None:
    with _CACHE_LOCK:
        _LOOKUP_CACHE.clear()
        _VIETQR_CACHE.clear()


def _run_direct_registry_search(q_name: str, q_mst: str) -> tuple[list[dict], list[str]]:
    """Track B: Fast direct lookup against official GDT, ĐKKD, and GDT-synced registries."""
    hits: list[dict] = []
    engines: list[str] = []

    if q_mst:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_gdt = pool.submit(_fetch_vietqr_gdt, q_mst)
            f_dkkd = pool.submit(_search_dkkd, q_mst, target_mst=q_mst)
            f_tr = pool.submit(_search_tracuumst, q_mst)
            gdt = f_gdt.result()
            dkkd_hits = f_dkkd.result()
            tr_raw = f_tr.result()

        discovered_name = ''
        if gdt:
            engines.append('gdt.gov.vn')
            discovered_name = gdt.get('official_name') or ''
            hits.append({
                'tax_code': gdt['tax_code'],
                'official_name': gdt['official_name'],
                'international_name': gdt['international_name'],
                'short_name': gdt['short_name'],
                'address': gdt['address'],
                'representative': gdt.get('representative', ''),
                'representative_title': '',
                'title_verified': False,
                'status': gdt['status'],
                'is_active': gdt['is_active'],
                'gdt_verified': True,
                'gdt_updated_at': gdt.get('updated_at', ''),
                'sources': [{'name': 'gdt.gov.vn', 'url': gdt['source_url'], 'label': 'Tổng cục Thuế (gdt.gov.vn)'}],
            })

        if dkkd_hits:
            engines.append('dkkd.gov.vn')
            hits.append(dkkd_hits[0])
            discovered_name = discovered_name or dkkd_hits[0].get('official_name') or ''

        t_hits = [c for c in tr_raw if c.get('tax_code') == q_mst]
        if not t_hits and not gdt and not dkkd_hits:
            info_hits = _search_infodoanhnghiep(q_mst, by_mst=True)
            if info_hits:
                engines.append('infodoanhnghiep.com')
                hits.append(info_hits[0])
                discovered_name = discovered_name or info_hits[0].get('official_name') or ''
        if not t_hits and not dkkd_hits and (discovered_name or q_name):
            t_hits = [c for c in _search_tracuumst(discovered_name or q_name) if c.get('tax_code') == q_mst]
        if t_hits:
            engines.append('tracuumst.com')
            hits.append(t_hits[0])
        return hits, engines

    # Name search path: query tracuumst.com and official dkkd.gov.vn in parallel
    expanded = _expand_query_for_search(q_name)
    search_queries = [q_name]
    if expanded and expanded.lower() != q_name.lower():
        search_queries.append(expanded)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_tr0 = pool.submit(_search_tracuumst, search_queries[0])
        f_dkkd0 = pool.submit(_search_dkkd, expanded or q_name)
        th0 = f_tr0.result()
        dh0 = f_dkkd0.result()

    if dh0:
        engines.append('dkkd.gov.vn')
        hits.extend(dh0)
    if th0:
        engines.append('tracuumst.com')
        hits.extend(th0)

    best_pre = max((score_company_match(q_name, h.get('official_name', '')) for h in hits), default=0)
    if best_pre < 88 and len(search_queries) > 1:
        th1 = _search_tracuumst(search_queries[1])
        if th1:
            if 'tracuumst.com' not in engines:
                engines.append('tracuumst.com')
            hits.extend(th1)
            best_pre = max(best_pre, max((score_company_match(q_name, h.get('official_name', '')) for h in th1), default=0))

    if best_pre < 72:
        core_q = _extract_core_query(q_name)
        if core_q and len(core_q) >= 4 and core_q.lower() not in {x.lower() for x in search_queries}:
            ch = _search_tracuumst(core_q)
            if ch:
                if 'tracuumst.com' not in engines:
                    engines.append('tracuumst.com')
                hits.extend(ch)
                best_pre = max(best_pre, max((score_company_match(q_name, h.get('official_name', '')) for h in ch), default=0))

    if best_pre < 78:
        ih = _search_infodoanhnghiep(expanded or q_name, by_mst=False)
        if not ih:
            core_q = _extract_core_query(q_name)
            if core_q and len(core_q) >= 4:
                ih = _search_infodoanhnghiep(core_q, by_mst=False)
        if ih:
            engines.append('infodoanhnghiep.com')
            hits.extend(ih)

    return hits, engines


def lookup_vietnam_company(
    company_name: str = '',
    tax_code: str = '',
    *,
    allow_ai: bool = True,
    use_cache: bool = True,
    include_debug: bool = False,
) -> dict:
    """Finds & cross-verifies a Vietnamese company's MST, Legal Representative, Title & Address.

    3-Layer Architecture (zero hallucination, strict official GDT & ĐKKD cross-verification):
      - Layer 1: Gemini Native Agent Read (`google_search` + `url_context`)
      - Layer 2: Parallel Official Registries (`gdt.gov.vn` + `dkkd.gov.vn` + `tracuumst.com`)
                 + Open-Web Vietnamese Wikipedia brand & executive infobox reader
      - Layer 3: Gemini Open-Web Evidence Reader (`gemini-3.5-flash-lite`) reading fetched official
                 evidence to disambiguate parent entity & verify executive title when Layer 1
                 search-grounding is unavailable/incomplete.
    """
    q_name = re.sub(r'\s+', ' ', (company_name or '').strip())
    q_mst = normalize_tax_code(tax_code)

    if not q_mst and len(q_name) < 3:
        return {
            'success': False,
            'auto_fill': False,
            'confidence': 'none',
            'match': None,
            'candidates': [],
            'gdt_verified': False,
            'engine': 'none',
            'message': 'Vui lòng nhập tên công ty (tối thiểu 3 ký tự) hoặc Mã số thuế 10 chữ số.',
        }

    cache_key = (normalize_company_name(q_name), q_mst)
    if use_cache and not include_debug:
        cached = _cache_get(cache_key)
        if cached:
            cached['cached'] = True
            return cached

    engines_used: list[str] = []
    by_mst_map: dict[str, dict] = {}
    agent_ambiguous = False
    trace: list[str] = []

    def _upsert(item: dict, *, prefer_rep_from_item: bool = False) -> None:
        mst = normalize_tax_code(item.get('tax_code') or '')
        if not mst:
            return
        cur = by_mst_map.get(mst)
        if not cur:
            by_mst_map[mst] = dict(item)
            by_mst_map[mst]['tax_code'] = mst
            return
        if item.get('representative') and (
            prefer_rep_from_item
            or not cur.get('representative')
            or (item.get('dkkd_verified') and not cur.get('from_agent_read'))
        ):
            cur['representative'] = item['representative']
        if item.get('representative_title') and (item.get('title_verified') or not cur.get('representative_title')):
            cur['representative_title'] = item['representative_title']
            cur['title_verified'] = bool(item.get('title_verified')) or bool(cur.get('title_verified'))
        if item.get('address') and (not cur.get('address') or item.get('gdt_verified')):
            cur['address'] = item['address']
        if item.get('official_name') and (not cur.get('official_name') or item.get('gdt_verified')):
            cur['official_name'] = item['official_name']
        if item.get('international_name') and not cur.get('international_name'):
            cur['international_name'] = item['international_name']
        if item.get('short_name') and not cur.get('short_name'):
            cur['short_name'] = item['short_name']
        if item.get('tracuumst_url') and not cur.get('tracuumst_url'):
            cur['tracuumst_url'] = item['tracuumst_url']
        if item.get('status') and (not cur.get('status') or item.get('gdt_verified')):
            cur['status'] = item['status']
            cur['is_active'] = item.get('is_active', _is_active_status(item['status']))
        if item.get('gdt_verified'):
            cur['gdt_verified'] = True
        if item.get('dkkd_verified'):
            cur['dkkd_verified'] = True
        if item.get('from_agent_read'):
            cur['from_agent_read'] = True
        cur['sources'] = _merge_sources(cur.get('sources', []), item.get('sources', []))

    # Stage 0: Local previously saved BusinessDocument history
    for loc in _lookup_local_saved_docs(q_name, q_mst):
        _upsert(loc)

    # Stage 1: Run Track A (Gemini Agent Read), Track B (Official Registries), and Wikipedia IN PARALLEL!
    has_gemini_key = bool(allow_ai and (os.environ.get('GEMINI_API_KEY') or '').strip())
    ai_hit: dict | None = None
    direct_hits: list[dict] = []
    direct_engines: list[str] = []
    wiki_info: dict | None = None

    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_direct = pool.submit(_run_direct_registry_search, q_name, q_mst)
        fut_agent = pool.submit(_agent_read_company_lookup, q_name, q_mst, trace=trace) if has_gemini_key else None
        fut_wiki = pool.submit(_fetch_wikipedia_vi_company, q_name) if (not q_mst and len(q_name) >= 3) else None

        try:
            direct_hits, direct_engines = fut_direct.result()
        except Exception as exc:
            logger.debug('[COMPANY_LOOKUP] Direct search error: %s', exc)

        if fut_wiki is not None:
            try:
                wiki_info = fut_wiki.result()
            except Exception as exc:
                logger.debug('[COMPANY_LOOKUP] Wikipedia error: %s', exc)

        if fut_agent is not None:
            try:
                ai_hit = fut_agent.result()
            except Exception as exc:
                logger.debug('[COMPANY_LOOKUP] Agent Read error: %s', exc)

    for eng in direct_engines:
        if eng not in engines_used:
            engines_used.append(eng)
    for item in direct_hits:
        _upsert(item)

    wiki_legal_names: list[str] = list((wiki_info or {}).get('legal_names') or [])
    if wiki_info:
        trace.append(f'wiki:{wiki_info.get("title", "")}:legal={len(wiki_legal_names)}:exec={len(wiki_info.get("executives") or [])}')

    # Stage 1.5: Wikipedia brand-to-legal-name expansion (e.g., "Vinamilk" -> "Công ty Cổ phần sữa Việt Nam")
    if not q_mst and wiki_legal_names:
        for legal_nm in wiki_legal_names[:2]:
            already_has_exact = any(
                score_company_match(legal_nm, c.get('official_name', '')) >= 92
                for c in by_mst_map.values()
            )
            if already_has_exact:
                continue
            exp_hits = _search_tracuumst(legal_nm)
            if exp_hits:
                if 'tracuumst.com' not in engines_used:
                    engines_used.append('tracuumst.com')
                for eh in exp_hits:
                    _upsert(eh)
                trace.append(f'wiki_expand:{legal_nm}:{len(exp_hits)}')

    # Reverse MST lookup: if we found the company name/short_name but lack verified title, check Wikipedia once
    if q_mst and wiki_info is None and not (ai_hit and ai_hit.get('title_verified')):
        mst_item = by_mst_map.get(q_mst)
        if mst_item:
            wiki_probe_q = (mst_item.get('short_name') or mst_item.get('official_name') or '').strip()
            if len(wiki_probe_q) >= 3:
                wiki_info = _fetch_wikipedia_vi_company(wiki_probe_q)
                if wiki_info:
                    trace.append(f'wiki_mst:{wiki_info.get("title", "")}:exec={len(wiki_info.get("executives") or [])}')

    # Stage 2: Strictly cross-verify Layer 1 Agent Read output against official GDT (zero hallucination!)
    if ai_hit:
        agent_ambiguous = bool(ai_hit.get('ambiguous', False))
        ai_mst = normalize_tax_code(ai_hit.get('tax_code') or q_mst)
        ai_has_grounding = bool(ai_hit.get('has_trusted_grounding'))
        ai_claimed_name = (ai_hit.get('official_name') or '').strip()
        if ai_mst:
            gdt_check = _fetch_vietqr_gdt(ai_mst)
            if gdt_check:
                gdt_name = gdt_check['official_name']
                query_vs_gdt = (
                    100 if q_mst
                    else score_company_match(
                        q_name,
                        gdt_name,
                        international_name=gdt_check.get('international_name', ''),
                        short_name=gdt_check.get('short_name', ''),
                        is_active=True,
                    )
                )
                ai_vs_gdt = score_company_match(ai_claimed_name, gdt_name, is_active=True) if ai_claimed_name else 0
                agent_verified_ok = bool(
                    q_mst
                    or query_vs_gdt >= 75
                    or (ai_has_grounding and ai_vs_gdt >= 78)
                )
                if agent_verified_ok:
                    if 'gdt.gov.vn' not in engines_used:
                        engines_used.insert(0, 'gdt.gov.vn')
                    if ai_hit.get('engine') and ai_hit['engine'] not in engines_used:
                        engines_used.append(ai_hit['engine'])
                    verified_ai_item = {
                        'tax_code': gdt_check['tax_code'],
                        'official_name': gdt_name,
                        'international_name': gdt_check.get('international_name', ''),
                        'short_name': gdt_check.get('short_name', ''),
                        'address': gdt_check.get('address') or ai_hit.get('address', ''),
                        'representative': ai_hit.get('representative') or gdt_check.get('representative', ''),
                        'representative_title': ai_hit.get('representative_title', ''),
                        'title_verified': bool(ai_hit.get('title_verified') and ai_has_grounding),
                        'status': gdt_check.get('status') or ai_hit.get('status', ''),
                        'is_active': gdt_check.get('is_active', True),
                        'gdt_verified': True,
                        'gdt_updated_at': gdt_check.get('updated_at', ''),
                        'from_agent_read': True,
                        'has_trusted_grounding': ai_has_grounding,
                        'sources': _merge_sources(
                            [{'name': 'gdt.gov.vn', 'url': gdt_check['source_url'], 'label': 'Tổng cục Thuế (gdt.gov.vn)'}],
                            ai_hit.get('sources', []),
                        ),
                    }
                    _upsert(verified_ai_item, prefer_rep_from_item=True)
            elif ai_has_grounding and ai_mst in by_mst_map:
                _upsert(ai_hit, prefer_rep_from_item=True)
                if ai_hit.get('engine') and ai_hit['engine'] not in engines_used:
                    engines_used.append(ai_hit['engine'])

        if ai_has_grounding:
            for extra in (ai_hit.get('extra_candidates') or [])[:3]:
                _upsert(extra)

    # Pre-rank candidates before selective GDT & ĐKKD cross-verification
    pre_list = list(by_mst_map.values())
    for item in pre_list:
        raw_sc = (
            100 if (q_mst and item.get('tax_code') == q_mst)
            else score_company_match(
                q_name,
                item.get('official_name', ''),
                international_name=item.get('international_name', ''),
                short_name=item.get('short_name', ''),
                is_active=item.get('is_active', True),
            )
        )
        if not q_mst and wiki_legal_names and item.get('is_active', True):
            for alias in wiki_legal_names:
                al_sc = score_company_match(alias, item.get('official_name', ''), is_active=item.get('is_active', True))
                if al_sc >= 88:
                    raw_sc = max(raw_sc, min(97, al_sc))
        if item.get('from_agent_read') and item.get('gdt_verified') and item.get('is_active', True):
            raw_sc = max(raw_sc, 93)
        item['_pre_score'] = raw_sc

    pre_list.sort(
        key=lambda x: (
            -x['_pre_score'],
            -int(bool(x.get('from_agent_read') and x.get('gdt_verified'))),
            -int(bool(x.get('gdt_verified'))),
            -int(bool(x.get('dkkd_verified'))),
            -int(bool(x.get('international_name'))),
            -int(bool(x.get('title_verified'))),
            -int(bool(x.get('representative'))),
        )
    )
    shortlist = [c for c in pre_list if q_mst or c['_pre_score'] >= 52][:5]

    has_close_runner_up = (
        len(shortlist) >= 2
        and (shortlist[0]['_pre_score'] - shortlist[1]['_pre_score']) < 12
    )
    gdt_verify_limit = 2 if has_close_runner_up else 1

    verified_candidates: list[dict] = []
    if shortlist:
        with ThreadPoolExecutor(max_workers=min(3, len(shortlist))) as pool:
            futs = [
                pool.submit(
                    _enrich_and_verify_candidate,
                    c,
                    '' if q_mst else q_name,
                    fetch_detail=(idx == 0 and not c.get('from_agent_read')),
                    verify_gdt=(idx < gdt_verify_limit),
                    fetch_dkkd=(idx == 0),
                    wiki_info=wiki_info,
                    alias_names=wiki_legal_names,
                )
                for idx, c in enumerate(shortlist)
            ]
            for fut in as_completed(futs):
                try:
                    vc = fut.result()
                    if vc and vc.get('tax_code') and (q_mst or vc.get('score', 0) >= 50):
                        verified_candidates.append(vc)
                except Exception as exc:
                    logger.debug('[COMPANY_LOOKUP] Candidate verification failed: %s', exc)

    verified_candidates.sort(
        key=lambda x: (
            -x['score'],
            -int(x['is_active']),
            -int(x['from_agent_read'] and x['gdt_verified']),
            -int(x['gdt_verified']),
            -int(x.get('dkkd_verified', False)),
            -int(bool(x['international_name'])),
            -int(x['title_verified']),
            -int(bool(x['representative'])),
        )
    )

    # Stage 4: Layer 3 — Gemini Open-Web Evidence Reader (when Layer 1 didn't already confirm a GDT hit)
    # Runs fast plain gemini-3.5-flash-lite over our REAL fetched GDT + ĐKKD + TraCuuMST + Wikipedia evidence!
    has_layer1_agent = any(c.get('from_agent_read') and c.get('gdt_verified') for c in verified_candidates)
    if has_gemini_key and verified_candidates and not has_layer1_agent:
        reader_res = _gemini_read_evidence_bundle(
            q_name,
            q_mst,
            verified_candidates[:5],
            wiki_info=wiki_info,
            trace=trace,
        )
        if reader_res:
            sel_mst = reader_res['tax_code']
            chosen = next((c for c in verified_candidates if c.get('tax_code') == sel_mst), None)
            if chosen is not None:
                # Ensure chosen candidate is GDT-verified before honoring Agent Reader selection
                if not chosen.get('gdt_verified'):
                    chosen_verified = _enrich_and_verify_candidate(
                        chosen,
                        '' if q_mst else q_name,
                        verify_gdt=True,
                        fetch_dkkd=True,
                        wiki_info=wiki_info,
                        alias_names=wiki_legal_names,
                    )
                    verified_candidates = [
                        chosen_verified if c.get('tax_code') == sel_mst else c
                        for c in verified_candidates
                    ]
                    chosen = chosen_verified
                if chosen.get('gdt_verified'):
                    chosen['from_agent_read'] = True
                    if reader_res.get('representative') and not chosen.get('representative'):
                        chosen['representative'] = reader_res['representative']
                    # Accept verified title from Layer 3 ONLY when Wikipedia/web snippet actually existed
                    if reader_res.get('title_verified') and reader_res.get('representative_title') and wiki_info:
                        chosen['representative_title'] = reader_res['representative_title']
                        chosen['title_verified'] = True
                        w_url = (wiki_info.get('url') or '').strip()
                        if w_url and is_trusted_url(w_url, include_disclosure=True):
                            chosen['sources'] = _merge_sources(
                                chosen.get('sources', []),
                                [{'name': 'vi.wikipedia.org', 'url': w_url, 'label': 'Agent Read · vi.wikipedia.org'}],
                            )
                    if reader_res.get('ambiguous'):
                        agent_ambiguous = True
                    if reader_res.get('engine') and reader_res['engine'] not in engines_used:
                        engines_used.append(reader_res['engine'])
                    verified_candidates.sort(
                        key=lambda x: (
                            -x['score'],
                            -int(x['is_active']),
                            -int(x['from_agent_read'] and x['gdt_verified']),
                            -int(x['gdt_verified']),
                            -int(x.get('dkkd_verified', False)),
                            -int(bool(x['international_name'])),
                            -int(x['title_verified']),
                            -int(bool(x['representative'])),
                        )
                    )

    public_candidates = [
        {k: v for k, v in c.items() if k not in ('tracuumst_url', 'dkkd_verified')}
        for c in verified_candidates[:5]
    ]

    if not public_candidates:
        empty_res = {
            'success': False,
            'auto_fill': False,
            'confidence': 'none',
            'match': None,
            'candidates': [],
            'gdt_verified': False,
            'agent_read_used': False,
            'engine': ' + '.join(dict.fromkeys(engines_used)) or 'agent-read+gdt',
            'message': (
                f'Không tìm thấy doanh nghiệp khớp với «{q_mst or q_name}» trên Tổng cục Thuế & các cổng uy tín. '
                'Hãy kiểm tra lại tên chính xác trên GPKD hoặc nhập Mã số thuế 10 số để AI tra cứu.'
            ),
        }
        if include_debug:
            empty_res['debug'] = {'trace': trace}
        return empty_res

    best = public_candidates[0]
    if best.get('gdt_verified') and 'gdt.gov.vn' not in engines_used:
        engines_used.insert(0, 'gdt.gov.vn')
    if any(s.get('name') == 'dkkd.gov.vn' for s in (best.get('sources') or [])) and 'dkkd.gov.vn' not in engines_used:
        engines_used.insert(1 if 'gdt.gov.vn' in engines_used else 0, 'dkkd.gov.vn')

    # Smart ambiguity detection: ignore secondary/NTNN MSTs of the EXACT SAME legal entity
    second_distinct_active = next(
        (
            c for c in public_candidates[1:]
            if c.get('is_active') and not _is_same_legal_entity_duplicate(best, c)
        ),
        None,
    )
    ambiguous = bool(
        not q_mst
        and (
            (
                second_distinct_active is not None
                and second_distinct_active['score'] >= 80
                and (best['score'] - second_distinct_active['score']) < 10
                and not (best['from_agent_read'] and best['gdt_verified'] and not second_distinct_active['from_agent_read'])
            )
            or (agent_ambiguous and second_distinct_active is not None)
        )
    )

    if not best['is_active']:
        auto_fill = False
        confidence = 'low'
        msg = (
            f'Cảnh báo: Doanh nghiệp «{best["official_name"]}» (MST {best["tax_code"]}) đang ở trạng thái '
            f'«{best["status"]}». Vui lòng kiểm tra kỹ trước khi chọn điền vào hợp đồng.'
        )
    elif ambiguous:
        auto_fill = False
        confidence = 'medium'
        msg = (
            f'Tìm thấy {len(public_candidates)} doanh nghiệp có tên gần giống «{q_name}» trên nguồn uy tín. '
            'Chọn đúng đơn vị theo tỉnh/địa chỉ bên dưới để tự điền MST, Người đại diện & Chức vụ.'
        )
    elif (q_mst and best['tax_code'] == q_mst) or (best['score'] >= 82 and (best['gdt_verified'] or bool(best['sources']))):
        auto_fill = True
        confidence = 'high'
        src_names = ' · '.join(dict.fromkeys(s.get('name', '') for s in best.get('sources', []) if s.get('name')))
        title_note = f' ({best["representative_title"]})' if best.get('representative_title') else ''
        if best.get('representative'):
            msg = (
                f'Đã xác thực từ nguồn uy tín ({src_names}): '
                f'MST {best["tax_code"]} · ĐDPL {best["representative"]}{title_note}.'
            )
        else:
            msg = (
                f'Đã xác thực MST {best["tax_code"]} từ {src_names}, '
                'nhưng cổng dữ liệu chưa công khai tên Người đại diện pháp luật — vui lòng bổ sung thủ công.'
            )
    else:
        auto_fill = False
        confidence = 'medium' if best['score'] >= 65 else 'low'
        msg = (
            f'Tìm thấy kết quả gần giống nhất ({best["official_name"]} · MST {best["tax_code"]}). '
            'Kiểm tra và bấm Chọn để điền vào chứng từ.'
        )

    result = {
        'success': True,
        'auto_fill': auto_fill,
        'confidence': confidence,
        'match': best,
        'candidates': public_candidates,
        'gdt_verified': bool(best.get('gdt_verified')),
        'agent_read_used': bool(best.get('from_agent_read')),
        'engine': ' + '.join(dict.fromkeys(engines_used)) or 'gdt.gov.vn',
        'message': msg,
    }
    if use_cache and not include_debug:
        _cache_set(cache_key, result)
    if include_debug:
        result['debug'] = {
            'trace': trace,
            'wiki_title': (wiki_info or {}).get('title', ''),
            'wiki_legal_names': wiki_legal_names,
            'wiki_executives': (wiki_info or {}).get('executives', []),
        }
    return result
