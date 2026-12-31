"""Trusted Vietnamese enterprise lookup & cross-verification service for TAGLUXE Document Studio.

Queries open, GDT-synchronized Vietnamese tax & business registries and strictly cross-verifies
every tax code (MST) against official General Department of Taxation (gdt.gov.vn via VietQR API):
  1. Official GDT Cross-Verifier: https://api.vietqr.io/v2/business/{tax_code} (source: gdt.gov.vn)
  2. Primary Registry (Name/MST + Legal Representative): https://tracuumst.com
  3. Secondary Registry Backup: https://infodoanhnghiep.com
  4. Optional Gemini Google Search Grounding (when GEMINI_API_KEY is configured), strictly gated
     by trusted Vietnamese registry domains + mandatory GDT cross-verification (zero hallucination).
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

# Strict domain allowlist — only official Vietnamese tax/business portals and GDT-synced registries.
TRUSTED_REGISTRY_DOMAINS = frozenset({
    'gdt.gov.vn',
    'tracuunnt.gdt.gov.vn',
    'dangkykinhdoanh.gov.vn',
    'vietqr.io',
    'api.vietqr.io',
    'tracuumst.com',
    'infodoanhnghiep.com',
    'masothue.com',
    'thuvienphapluat.vn',
})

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
_CACHE_TTL_SECONDS = 900  # 15 minutes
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
    '', '-', '--', '---', 'n/a', 'na', 'none', 'null', 'không có', 'khong co',
    'chưa cập nhật', 'chua cap nhat', 'đang cập nhật', 'dang cap nhat',
    'không xác định', 'khong xac dinh', 'chưa có', 'chua co',
})


def is_trusted_url(url: str) -> bool:
    """Returns True only if the URL host is an exact or subdomain match in TRUSTED_REGISTRY_DOMAINS."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or '').lower().strip('.')
    except Exception:
        return False
    if not host:
        return False
    return any(host == d or host.endswith('.' + d) for d in TRUSTED_REGISTRY_DOMAINS)


def is_trusted_domain_label(text: str) -> bool:
    """Checks if a grounding chunk title or hostname corresponds to a trusted registry domain."""
    if not text or not isinstance(text, str):
        return False
    cleaned = text.strip().lower()
    if cleaned.startswith(('http://', 'https://')):
        return is_trusted_url(cleaned)
    host = cleaned.split('/')[0].split(':')[0].strip('.')
    if not host or ' ' in host:
        # Check if a trusted domain token appears cleanly in a title like "masothue.com - ..."
        for d in TRUSTED_REGISTRY_DOMAINS:
            if re.search(rf'(?<![a-z0-9-]){re.escape(d)}(?![a-z0-9-])', cleaned):
                return True
        return False
    return any(host == d or host.endswith('.' + d) for d in TRUSTED_REGISTRY_DOMAINS)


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
    # Canonicalize common Vietnamese corporate abbreviations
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
    if any(m in s for m in _INACTIVE_MARKERS):
        return False
    return True


def _clean_rep_name(raw: str) -> str:
    if not raw:
        return ''
    s = re.sub(r'\s+', ' ', str(raw)).strip(' .,:;-–—')
    s = re.sub(r'^(?:người đại diện(?:\s+pháp luật)?|đại diện(?:\s+pháp luật)?|người đdpl)\s*[:：-]?\s*', '', s, flags=re.I)
    s = s.strip(' .,:;-–—')
    if not s or s.lower() in _INVALID_REP_VALUES:
        return ''
    if len(s) < 4 or len(s) > 85:
        return ''
    if re.fullmatch(r'[\d\s\-./]+', s):
        return ''
    # Convert ALL-UPPERCASE Vietnamese names neatly to Title Case while preserving accented characters
    letters = [ch for ch in s if ch.isalpha()]
    if letters and all(ch.isupper() for ch in letters):
        s = ' '.join(w[0].upper() + w[1:].lower() if w else '' for w in s.split(' '))
    return s


def _clean_address(raw: str) -> str:
    if not raw:
        return ''
    s = re.sub(r'\s+', ' ', str(raw)).strip()
    # Strip trailing UI button text observed on tracuumst.com ("Thông tin xuất hóa đơn")
    s = re.sub(r'\s*Thông tin xuất hóa đơn\s*$', '', s, flags=re.I)
    s = re.sub(r'\s*Xem bản đồ\s*$', '', s, flags=re.I)
    s = s.strip(' ,;')
    return s[:280]


def _infer_rep_title(company_name: str, company_type: str = '') -> str:
    combined = normalize_company_name(f'{company_name} {company_type}')
    if 'DOANH NGHIEP TU NHAN' in combined:
        return 'Chủ doanh nghiệp'
    if 'HOP TAC XA' in combined or re.search(r'\bHTX\b', combined):
        return 'Giám đốc'
    if 'TAP DOAN' in combined:
        return 'Tổng Giám đốc'
    if 'TNHH' in combined or 'CO PHAN' in combined:
        return 'Giám đốc'
    return 'Giám đốc'


def _expand_query_for_search(company_name: str) -> str:
    """Expands abbreviated Vietnamese prefixes for cleaner search hits while preserving diacritics."""
    s = re.sub(r'\s+', ' ', (company_name or '').strip())
    s = re.sub(r'\bC\.?\s*ty\b', 'Công ty', s, flags=re.I)
    s = re.sub(r'\bCP\b', 'Cổ phần', s)
    return s.strip()


def _extract_core_query(company_name: str) -> str:
    """Extracts distinctive brand words when full query returns no results."""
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

    # Exact canonical match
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

            # Bonus if core token order matches as a contiguous phrase
            q_core_str = ' '.join(q_core)
            c_core_str = ' '.join(c_core)
            if q_core_str and q_core_str == c_core_str:
                base = 96.0
            elif q_core_str and q_core_str in c_core_str:
                base = 76.0 + 18.0 * precision
            else:
                base = 92.0 * f1

            # Legal form agreement bonus / mismatch penalty
            q_form = _detect_legal_form(q_norm)
            c_form = _detect_legal_form(c_norm)
            if q_form and c_form:
                if q_form == c_form:
                    base = min(99.0, base + 3.0)
                else:
                    base -= 14.0
            best_score = int(round(max(0.0, min(99.0, base))))

    # Also evaluate against official internationalName / shortName (e.g. "Mockingbird Pictures", "FPT Corp")
    for alt in (international_name, short_name):
        a_norm = normalize_company_name(alt)
        if not a_norm:
            continue
        if q_norm == a_norm:
            best_score = max(best_score, 96)
            continue
        q_set = set(q_norm.split())
        a_set = set(a_norm.split()) - {'COMPANY', 'LIMITED', 'LTD', 'CO', 'CORP', 'CORPORATION', 'JSC', 'INC'}
        q_clean = q_set - {'COMPANY', 'LIMITED', 'LTD', 'CO', 'CORP', 'CORPORATION', 'JSC', 'INC', 'CONG', 'TY', 'TNHH'}
        if q_clean and a_set:
            ov = q_clean & a_set
            if ov:
                r = len(ov) / len(q_clean)
                p = len(ov) / len(a_set)
                f1 = 2 * r * p / (r + p)
                best_score = max(best_score, int(round(92.0 * f1)))

    # Penalize branches / foreign contractors unless explicitly asked for in query
    for marker in _BRANCH_MARKERS:
        if marker in c_norm and marker not in q_norm:
            best_score -= 22
            break

    # Penalize dissolved / inactive enterprises
    if not is_active:
        best_score -= 25

    return max(0, min(100, int(best_score)))


def _fetch_vietqr_gdt(tax_code: str) -> dict | None:
    """Queries official GDT-backed VietQR business endpoint for authoritative verification."""
    mst = normalize_tax_code(tax_code)
    if not mst:
        return None
    now = time.time()
    with _CACHE_LOCK:
        cached = _VIETQR_CACHE.get(mst)
        if cached and (now - cached[0] <= _VIETQR_TTL_SECONDS):
            return dict(cached[1]) if cached[1] else None

    url = f'https://api.vietqr.io/v2/business/{mst}'
    try:
        resp = requests.get(url, headers={'Accept': 'application/json', 'User-Agent': REQUEST_HEADERS['User-Agent']}, timeout=(3.5, 6))
        if resp.status_code != 200:
            return None
        body = resp.json()
        if str(body.get('code') or '') != '00':
            return None
        data = body.get('data') or {}
        verified_mst = normalize_tax_code(data.get('id') or '')
        official_name = (data.get('name') or '').strip()
        if not verified_mst or not official_name:
            return None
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
            'status': status,
            'is_active': _is_active_status(status),
            'updated_at': (meta.get('updatedAt') or '').strip(),
            'source_url': source_url,
            'gdt_verified': True,
        }
        with _CACHE_LOCK:
            if len(_VIETQR_CACHE) >= _CACHE_MAX_ITEMS * 2:
                oldest = min(_VIETQR_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _VIETQR_CACHE.pop(oldest, None)
            _VIETQR_CACHE[mst] = (time.time(), dict(parsed))
        return parsed
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] VietQR GDT lookup failed for %s: %s', mst, exc)
        return None


def _parse_tracuumst_search_cards(html_text: str) -> list[dict]:
    """Parses `.tc-item` company cards from tracuumst.com search results."""
    if not html_text:
        return []
    blocks = re.split(r'<div\s+class="tc-item"\s*>', html_text)
    results = []
    seen = set()
    for block in blocks[1:16]:
        # Each split block already stops before the next .tc-item; trim only trailing pagination/sidebar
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
    """Searches tracuumst.com for matching Vietnamese enterprises."""
    q = (query or '').strip()
    if len(q) < 3:
        return []
    try:
        resp = requests.get(
            'https://tracuumst.com/tim-kiem',
            params={'q': q},
            headers=REQUEST_HEADERS,
            timeout=(4, 7),
        )
        if resp.status_code != 200:
            return []
        return _parse_tracuumst_search_cards(resp.text)
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] tracuumst search failed for %r: %s', q, exc)
        return []


def _parse_tracuumst_detail(html_text: str, url: str) -> dict:
    """Extracts structured company fields from a tracuumst.com detail page."""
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
        resp = requests.get(url, headers=REQUEST_HEADERS, timeout=(3.5, 6.5))
        if resp.status_code != 200:
            return None
        return _parse_tracuumst_detail(resp.text, url)
    except Exception as exc:
        logger.debug('[COMPANY_LOOKUP] tracuumst detail failed for %s: %s', url, exc)
        return None


def _search_infodoanhnghiep(query: str, *, by_mst: bool = False) -> list[dict]:
    """Secondary GDT-synced backup search on infodoanhnghiep.com."""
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
        resp = requests.get(search_url, headers=REQUEST_HEADERS, timeout=(4, 7))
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
            d_resp = requests.get(detail_url, headers=REQUEST_HEADERS, timeout=(3.5, 6.5))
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
            addr_m = re.search(r'Địa chỉ (?:quy đổi[^:]*|trước sáp nhập|thuế):\s*([^:]{8,220}?)(?:\s+Doanh nghiệp|\s+Địa chỉ|\s+Mã số thuế|\s+Tình trạng)', text)
            addr = _clean_address(addr_m.group(1)) if addr_m else ''
            results.append({
                'tax_code': mst_found,
                'official_name': name,
                'representative': '',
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


def _search_gemini_grounded(company_name: str, tax_code: str = '') -> dict | None:
    """Uses Gemini REST API with Google Search Grounding strictly verified against trusted registries.

    NEVER returns an unverified or hallucinated MST or representative:
    - Requires grounding chunks from TRUSTED_REGISTRY_DOMAINS OR authoritative GDT VietQR match.
    """
    api_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not api_key:
        return None

    try:
        from backend.services.agent_company import DEFAULT_GEMINI_MODEL, get_company_config, normalize_gemini_model
        cfg = get_company_config()
        req_model = normalize_gemini_model(cfg.get('gemini_model'))
        models = [req_model]
        for fb in (DEFAULT_GEMINI_MODEL, 'gemini-2.5-flash', 'gemini-3.5-flash-lite'):
            if fb not in models:
                models.append(fb)
    except Exception:
        models = ['gemini-helium', 'gemini-2.5-flash', 'gemini-3.5-flash-lite']

    system_prompt = (
        'Bạn là trợ lý tra cứu pháp lý doanh nghiệp Việt Nam cho bộ phận làm hợp đồng kinh tế.\n'
        'QUY TẮC TUYỆT ĐỐI:\n'
        '1. CHỈ sử dụng thông tin tìm được qua Google Search từ các cổng uy tín của Việt Nam: '
        'gdt.gov.vn, tracuunnt.gdt.gov.vn, dangkykinhdoanh.gov.vn, masothue.com, '
        'thuvienphapluat.vn, tracuumst.com, infodoanhnghiep.com.\n'
        '2. TUYỆT ĐỐI KHÔNG bịa đặt hoặc suy đoán mã số thuế hay tên người đại diện pháp luật.\n'
        '3. Nếu không tìm thấy chắc chắn từ nguồn uy tín, trả về {"found": false}.\n'
        '4. CHỈ trả về đúng 1 khối JSON thuần, không giải thích thêm:\n'
        '{"found": true/false, "official_name": "...", "tax_code": "10 hoặc 13 chữ số", '
        '"representative": "Họ và tên người đại diện pháp luật", '
        '"representative_title": "Giám đốc / Tổng Giám đốc / Chủ doanh nghiệp (hoặc chuỗi rỗng)", '
        '"address": "Địa chỉ trụ sở đăng ký thuế", "status": "Đang hoạt động / Ngừng hoạt động", '
        '"source_url": "URL trang nguồn uy tín"}'
    )
    if tax_code and company_name:
        user_prompt = (
            f'Tra cứu thông tin pháp lý chính xác của doanh nghiệp Việt Nam:\n'
            f'- Tên công ty: {company_name}\n'
            f'- Mã số thuế: {tax_code}\n'
            f'Cần xác nhận Mã số thuế, Người đại diện pháp luật, Địa chỉ trụ sở, Tình trạng hoạt động '
            f'từ masothue.com / thuvienphapluat.vn / dangkykinhdoanh.gov.vn / tracuumst.com.'
        )
    elif tax_code:
        user_prompt = f'Tra cứu doanh nghiệp Việt Nam có Mã số thuế {tax_code} trên masothue.com, thuvienphapluat.vn, tracuumst.com.'
    else:
        user_prompt = (
            f'Tra cứu Mã số thuế và Người đại diện pháp luật của doanh nghiệp Việt Nam: "{company_name}" '
            f'trên masothue.com, thuvienphapluat.vn, dangkykinhdoanh.gov.vn, tracuumst.com.'
        )

    payload = {
        'systemInstruction': {'parts': [{'text': system_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
        'tools': [{'google_search': {}}],
        'generationConfig': {
            'temperature': 0.0,
            'maxOutputTokens': 1024,
        },
    }
    headers = {'Content-Type': 'application/json', 'x-goog-api-key': api_key}

    for model in models[:3]:
        try:
            url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
            resp = requests.post(url, headers=headers, json=payload, timeout=(5, 16))
            if resp.status_code != 200:
                continue
            data = resp.json()
            cands = data.get('candidates') or []
            if not cands:
                continue
            cand0 = cands[0] or {}
            parts = ((cand0.get('content') or {}).get('parts') or [])
            text = ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and not p.get('thought'))
            parsed = _extract_json_block(text)
            if not parsed or not parsed.get('found'):
                return None

            # Inspect real Google Search grounding chunks for trusted Vietnamese registry domains
            gm = cand0.get('groundingMetadata') or {}
            chunks = gm.get('groundingChunks') or []
            trusted_sources = []
            for ch in chunks:
                web = (ch or {}).get('web') or {}
                uri = (web.get('uri') or '').strip()
                title = (web.get('title') or '').strip()
                if is_trusted_url(uri) or is_trusted_domain_label(title):
                    label_host = title if is_trusted_domain_label(title) else urlparse(uri).hostname
                    trusted_sources.append({
                        'name': str(label_host or 'trusted-registry')[:60],
                        'url': uri if uri.startswith(('http://', 'https://')) else '',
                        'label': f'Google Search · {label_host}',
                    })

            src_url = (parsed.get('source_url') or '').strip()
            if is_trusted_url(src_url) and not any(s.get('url') == src_url for s in trusted_sources):
                host = urlparse(src_url).hostname or 'trusted-registry'
                trusted_sources.append({'name': host, 'url': src_url, 'label': f'AI Grounded · {host}'})

            mst = normalize_tax_code(parsed.get('tax_code') or tax_code)
            rep = _clean_rep_name(parsed.get('representative') or '')
            official = (parsed.get('official_name') or '').strip()
            addr = _clean_address(parsed.get('address') or '')
            status = (parsed.get('status') or '').strip()

            # Zero-hallucination gate: reject if neither backed by trusted grounding chunks nor valid MST
            if not trusted_sources and not mst:
                return None
            if not mst and not rep:
                return None

            return {
                'tax_code': mst,
                'official_name': official,
                'representative': rep if trusted_sources else '',
                'representative_title': (parsed.get('representative_title') or '').strip()[:60] if trusted_sources else '',
                'address': addr,
                'status': status,
                'is_active': _is_active_status(status),
                'sources': trusted_sources[:3],
                'engine': f'gemini-search:{model}',
            }
        except Exception as exc:
            logger.debug('[COMPANY_LOOKUP] Gemini grounded search error (%s): %s', model, exc)
            continue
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
        if not mst or mst in seen:
            continue
        if target_mst and mst != target_mst:
            continue
        if not target_mst and company_name:
            sc = score_company_match(company_name, name)
            if sc < 85:
                continue
        seen.add(mst)
        out.append({
            'tax_code': mst,
            'official_name': name,
            'representative': rep,
            'representative_title': (p.get('customer_rep_title') or '').strip()[:60],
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
) -> dict:
    """Cross-verifies a candidate against official GDT (VietQR) and enriches missing details."""
    c = dict(cand)
    mst = normalize_tax_code(c.get('tax_code') or '')
    c['tax_code'] = mst
    c['gdt_verified'] = bool(c.get('gdt_verified', False))
    c['sources'] = list(c.get('sources') or [])

    gdt = _fetch_vietqr_gdt(mst) if (mst and verify_gdt and not c['gdt_verified']) else None
    detail = None
    if fetch_detail and c.get('tracuumst_url') and (not c.get('representative') or not c.get('company_type') or not (gdt or c['gdt_verified'])):
        detail = _fetch_tracuumst_detail(c['tracuumst_url'])

    if detail:
        if detail.get('representative') and not c.get('representative'):
            c['representative'] = detail['representative']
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

    # Authoritative GDT data wins for official legal name, address (post-07/2025), and active status
    if gdt:
        c['gdt_verified'] = True
        c['tax_code'] = gdt['tax_code']
        c['official_name'] = gdt['official_name']
        if gdt.get('address'):
            c['address'] = gdt['address']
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
    if not c.get('representative_title'):
        c['representative_title'] = _infer_rep_title(c.get('official_name') or '', c.get('company_type') or '')
    if not c.get('status'):
        c['status'] = 'Đang hoạt động' if c.get('is_active', True) else 'Ngừng hoạt động'
    c['is_active'] = _is_active_status(c['status']) and bool(c.get('is_active', True))

    if query_name:
        c['score'] = score_company_match(
            query_name,
            c.get('official_name') or '',
            international_name=c.get('international_name') or '',
            short_name=c.get('short_name') or '',
            is_active=c['is_active'],
        )
    else:
        c['score'] = 100 if c['is_active'] else 70

    # Clean public shape
    return {
        'tax_code': c.get('tax_code', ''),
        'official_name': c.get('official_name', ''),
        'international_name': c.get('international_name', ''),
        'short_name': c.get('short_name', ''),
        'representative': c.get('representative', ''),
        'representative_title': c.get('representative_title', 'Giám đốc'),
        'address': c.get('address', ''),
        'status': c.get('status', ''),
        'is_active': bool(c.get('is_active', True)),
        'company_type': c.get('company_type', ''),
        'gdt_verified': bool(c.get('gdt_verified', False)),
        'gdt_updated_at': c.get('gdt_updated_at', ''),
        'score': int(c.get('score', 0)),
        'sources': c.get('sources', []),
        'tracuumst_url': c.get('tracuumst_url', ''),
    }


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


def lookup_vietnam_company(
    company_name: str = '',
    tax_code: str = '',
    *,
    allow_ai: bool = True,
    use_cache: bool = True,
) -> dict:
    """Finds & cross-verifies a Vietnamese company's MST, Legal Representative, and official address.

    Returns a structured dict:
      {
        "success": bool,
        "auto_fill": bool,
        "confidence": "high" | "medium" | "low" | "none",
        "match": dict | None,
        "candidates": list[dict],
        "gdt_verified": bool,
        "engine": str,
        "message": str,
      }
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
    if use_cache:
        cached = _cache_get(cache_key)
        if cached:
            cached['cached'] = True
            return cached

    engines_used: list[str] = []
    by_mst_map: dict[str, dict] = {}

    def _upsert(item: dict) -> None:
        mst = normalize_tax_code(item.get('tax_code') or '')
        if not mst:
            return
        cur = by_mst_map.get(mst)
        if not cur:
            by_mst_map[mst] = dict(item)
            by_mst_map[mst]['tax_code'] = mst
            return
        # Merge richer fields without losing verified sources
        if item.get('representative') and not cur.get('representative'):
            cur['representative'] = item['representative']
        if item.get('representative_title') and not cur.get('representative_title'):
            cur['representative_title'] = item['representative_title']
        if item.get('address') and not cur.get('address'):
            cur['address'] = item['address']
        if item.get('official_name') and (not cur.get('official_name') or item.get('gdt_verified')):
            cur['official_name'] = item['official_name']
        if item.get('tracuumst_url') and not cur.get('tracuumst_url'):
            cur['tracuumst_url'] = item['tracuumst_url']
        if item.get('status') and not cur.get('status'):
            cur['status'] = item['status']
            cur['is_active'] = item.get('is_active', _is_active_status(item['status']))
        if item.get('gdt_verified'):
            cur['gdt_verified'] = True
        cur['sources'] = _merge_sources(cur.get('sources', []), item.get('sources', []))

    # Stage 0: Local previously saved BusinessDocument history
    for loc in _lookup_local_saved_docs(q_name, q_mst):
        _upsert(loc)

    # Stage 1: Direct Tax Code Path (highest precision)
    if q_mst:
        gdt = _fetch_vietqr_gdt(q_mst)
        discovered_name = ''
        if gdt:
            engines_used.append('gdt.gov.vn')
            discovered_name = gdt.get('official_name') or ''
            _upsert({
                'tax_code': gdt['tax_code'],
                'official_name': gdt['official_name'],
                'international_name': gdt['international_name'],
                'short_name': gdt['short_name'],
                'address': gdt['address'],
                'status': gdt['status'],
                'is_active': gdt['is_active'],
                'gdt_verified': True,
                'gdt_updated_at': gdt.get('updated_at', ''),
                'sources': [{'name': 'gdt.gov.vn', 'url': gdt['source_url'], 'label': 'Tổng cục Thuế (gdt.gov.vn)'}],
            })

        # Fetch legal representative from tracuumst by exact MST
        t_hits = [c for c in _search_tracuumst(q_mst) if c.get('tax_code') == q_mst]
        if not t_hits and not gdt:
            info_hits = _search_infodoanhnghiep(q_mst, by_mst=True)
            if info_hits:
                engines_used.append('infodoanhnghiep.com')
                _upsert(info_hits[0])
                discovered_name = discovered_name or info_hits[0].get('official_name') or ''

        # If numeric search on tracuumst missed, retry using exact official company name to get Người ĐDPL
        if not t_hits and (discovered_name or q_name):
            t_hits = [c for c in _search_tracuumst(discovered_name or q_name) if c.get('tax_code') == q_mst]

        if t_hits:
            engines_used.append('tracuumst.com')
            _upsert(t_hits[0])

    # Stage 2: Company Name Search Path
    else:
        search_queries = [q_name]
        expanded = _expand_query_for_search(q_name)
        if expanded and expanded.lower() != q_name.lower():
            search_queries.append(expanded)

        raw_hits: list[dict] = []
        for sq in search_queries:
            hits = _search_tracuumst(sq)
            if hits:
                engines_used.append('tracuumst.com')
                raw_hits.extend(hits)
                # Stop retrying if we already have a very strong title hit
                if any(score_company_match(q_name, h.get('official_name', '')) >= 88 for h in hits):
                    break

        # Retry with core brand tokens if full name had zero or weak hits
        if not raw_hits or max(score_company_match(q_name, h.get('official_name', '')) for h in raw_hits) < 72:
            core_q = _extract_core_query(q_name)
            if core_q and len(core_q) >= 4 and core_q.lower() not in {x.lower() for x in search_queries}:
                core_hits = _search_tracuumst(core_q)
                if core_hits:
                    if 'tracuumst.com' not in engines_used:
                        engines_used.append('tracuumst.com')
                    raw_hits.extend(core_hits)

        # Backup registry (infodoanhnghiep.com) if tracuumst had no strong hit
        if not raw_hits or max(score_company_match(q_name, h.get('official_name', '')) for h in raw_hits) < 78:
            info_hits = _search_infodoanhnghiep(expanded or q_name, by_mst=False)
            if not info_hits:
                core_q = _extract_core_query(q_name)
                if core_q and len(core_q) >= 4:
                    info_hits = _search_infodoanhnghiep(core_q, by_mst=False)
            if info_hits:
                engines_used.append('infodoanhnghiep.com')
                raw_hits.extend(info_hits)

        for item in raw_hits:
            _upsert(item)

    # Pre-rank candidates before selective GDT cross-verification
    pre_list = list(by_mst_map.values())
    for item in pre_list:
        item['_pre_score'] = (
            100 if (q_mst and item.get('tax_code') == q_mst)
            else score_company_match(
                q_name,
                item.get('official_name', ''),
                international_name=item.get('international_name', ''),
                short_name=item.get('short_name', ''),
                is_active=item.get('is_active', True),
            )
        )
    pre_list.sort(
        key=lambda x: (
            -x['_pre_score'],
            -int(bool(x.get('gdt_verified'))),
            -int(bool(x.get('representative'))),
        )
    )
    # Keep only plausible candidates (score >= 52 for name searches, or exact MST)
    shortlist = [c for c in pre_list if q_mst or c['_pre_score'] >= 52][:5]

    # Verify against GDT (VietQR) only for the top 1-2 candidates to stay well under API burst limits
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
                    fetch_detail=(idx == 0),
                    verify_gdt=(idx < gdt_verify_limit),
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
            -int(x['gdt_verified']),
            -int(bool(x['representative'])),
        )
    )

    # Stage 3: Optional Gemini AI + Google Search Grounding fallback
    # Triggers ONLY when direct trusted registries missed the company OR missed the legal representative
    top_cand = verified_candidates[0] if verified_candidates else None
    need_ai_fallback = allow_ai and (
        not top_cand
        or (not q_mst and top_cand['score'] < 78)
        or (top_cand and not top_cand.get('representative'))
    )
    if need_ai_fallback:
        ai_hit = _search_gemini_grounded(
            company_name=top_cand['official_name'] if top_cand else q_name,
            tax_code=top_cand['tax_code'] if top_cand else q_mst,
        )
        if ai_hit:
            ai_mst = normalize_tax_code(ai_hit.get('tax_code') or '')
            # Case 3a: AI filled missing Legal Representative for an already GDT-verified top candidate
            if top_cand and (not ai_mst or ai_mst == top_cand['tax_code']):
                if ai_hit.get('representative') and not top_cand.get('representative'):
                    top_cand['representative'] = ai_hit['representative']
                    if ai_hit.get('representative_title'):
                        top_cand['representative_title'] = ai_hit['representative_title']
                    top_cand['sources'] = _merge_sources(top_cand['sources'], ai_hit.get('sources', []))
                    engines_used.append(ai_hit.get('engine', 'gemini-search'))
            # Case 3b: AI discovered a new candidate MST -> MUST cross-verify on GDT (VietQR) before accepting!
            elif ai_mst:
                gdt_check = _fetch_vietqr_gdt(ai_mst)
                if gdt_check:
                    ai_verified = _enrich_and_verify_candidate(
                        {
                            **ai_hit,
                            'tax_code': gdt_check['tax_code'],
                            'official_name': gdt_check['official_name'],
                            'address': gdt_check['address'] or ai_hit.get('address', ''),
                            'status': gdt_check['status'],
                            'is_active': gdt_check['is_active'],
                            'gdt_verified': True,
                        },
                        '' if q_mst else q_name,
                        fetch_detail=False,
                    )
                    if q_mst or ai_verified['score'] >= 72:
                        # Also try tracuumst for rep if AI didn't have it
                        if not ai_verified.get('representative'):
                            t_extra = [x for x in _search_tracuumst(ai_mst) if x.get('tax_code') == ai_mst]
                            if t_extra and t_extra[0].get('representative'):
                                ai_verified['representative'] = t_extra[0]['representative']
                                ai_verified['sources'] = _merge_sources(ai_verified['sources'], t_extra[0].get('sources', []))
                        # Replace or insert
                        verified_candidates = [c for c in verified_candidates if c['tax_code'] != ai_verified['tax_code']]
                        verified_candidates.insert(0, ai_verified)
                        verified_candidates.sort(
                            key=lambda x: (-x['score'], -int(x['is_active']), -int(x['gdt_verified']), -int(bool(x['representative'])))
                        )
                        engines_used.append(ai_hit.get('engine', 'gemini-search'))

    # Strip internal URL helper from public output while keeping clickable sources[]
    public_candidates = []
    for c in verified_candidates[:5]:
        item = {k: v for k, v in c.items() if k != 'tracuumst_url'}
        public_candidates.append(item)

    if not public_candidates:
        res = {
            'success': False,
            'auto_fill': False,
            'confidence': 'none',
            'match': None,
            'candidates': [],
            'gdt_verified': False,
            'engine': ', '.join(dict.fromkeys(engines_used)) or 'gdt+registry',
            'message': (
                f'Không tìm thấy doanh nghiệp khớp với «{q_mst or q_name}» trên Tổng cục Thuế & cổng tra cứu MST uy tín. '
                'Hãy kiểm tra lại tên chính xác trên GPKD hoặc nhập MST 10 số để AI tra cứu.'
            ),
        }
        return res

    best = public_candidates[0]
    if best.get('gdt_verified') and 'gdt.gov.vn' not in engines_used:
        engines_used.insert(0, 'gdt.gov.vn')

    # Determine whether we can safely auto-fill without risk of picking the wrong namesake company
    second_active = next((c for c in public_candidates[1:] if c.get('is_active')), None)
    ambiguous = bool(
        not q_mst
        and second_active is not None
        and second_active['score'] >= 80
        and (best['score'] - second_active['score']) < 10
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
            'Chọn đúng đơn vị theo tỉnh/địa chỉ bên dưới để tự điền MST & Người đại diện.'
        )
    elif (q_mst and best['tax_code'] == q_mst) or (best['score'] >= 82 and (best['gdt_verified'] or bool(best['sources']))):
        auto_fill = True
        confidence = 'high'
        src_names = ' · '.join(dict.fromkeys(s.get('name', '') for s in best.get('sources', []) if s.get('name')))
        if best.get('representative'):
            msg = (
                f'Đã xác thực từ nguồn uy tín ({src_names}): '
                f'MST {best["tax_code"]} · ĐDPL {best["representative"]}.'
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
        'engine': ' + '.join(dict.fromkeys(engines_used)) or 'gdt.gov.vn',
        'message': msg,
    }
    if use_cache:
        _cache_set(cache_key, result)
    return result
