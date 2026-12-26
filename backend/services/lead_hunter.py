"""Autonomous 24/24 & On-Demand Vietnamese B2B Lead Hunter Engine for TAGLUXE.

Discovers real Vietnamese organizations (enterprises, tech orgs, universities, hospitals,
associations & events) from zero-CAPTCHA public sources (GitHub Vietnam Orgs API,
Wikidata Open Knowledge Graph, optional Gemini Search Grounding), crawls official public
pages with strict SSRF protection to verify real public contact emails, deduplicates
against TAGLUXE CRM/Quotes/Opt-out lists, and persists cursor state so every run
discovers fresh leads relentlessly.
"""
import ipaddress
import json
import logging
import os
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

import requests

from backend.database import db
from backend.models import CustomerProfile, OutboundProspect, Quote, SiteSetting
from backend.services.agent_company import (
    _validate_outreach_email,
    agent_ingest_prospects,
    agent_send_prospect_now,
    get_company_config,
    get_email_transport_status,
)
from backend.services.settings_storage import read_setting
from backend.time_utils import vietnam_now

logger = logging.getLogger(__name__)

HUNTER_STATE_KEY = '_hunter_discovery_state'

_BROWSER_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.8',
}
_API_HEADERS = {
    'User-Agent': 'TAGLUXE-B2B-Hunter/1.0 (https://tagluxe.store)',
    'Accept': 'application/json',
}

_EMAIL_SCAN_RE = re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}')
_MAILTO_RE = re.compile(r'mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24})', re.IGNORECASE)
_HREF_RE = re.compile(r'href=["\']([^"\'#]+)["\']', re.IGNORECASE)
_SCRIPT_STYLE_RE = re.compile(r'<(script|style|noscript)[^>]*>.*?</\1>', re.IGNORECASE | re.DOTALL)

_BAD_EMAIL_DOMAINS = (
    'example.com', 'example.vn', 'domain.com', 'email.com', 'test.com',
    'sentry.io', 'wixpress.com', 'wix.com', 'w3.org', 'schema.org',
    'github.com', 'users.noreply.github.com', 'githubusercontent.com',
    'googletagmanager.com', 'google.com', 'googleapis.com', 'gstatic.com',
    'facebook.com', 'fbcdn.net', 'twitter.com', 'x.com', 'linkedin.com',
    'cloudflare.com', 'wordpress.org', 'wordpress.com', 'wp.com',
    'gravatar.com', 'bootstrapcdn.com', 'fontawesome.com', 'jquery.com',
    'tagluxe.store',
)
_BAD_EMAIL_EXT = (
    '.png', '.jpg', '.jpeg', '.webp', '.svg', '.gif', '.ico',
    '.css', '.js', '.woff', '.woff2', '.ttf', '.eot', '.mp4', '.pdf',
)
_PREFERRED_LOCAL_PREFIXES = (
    'events', 'event', 'btc', 'sukien', 'hr', 'nhansu', 'tuyendung', 'recruitment',
    'tuyensinh', 'ctsv', 'congtacsinhvien', 'truyenthong', 'marketing', 'pr',
    'contact', 'lienhe', 'info', 'admin', 'hanhchinh', 'cskh', 'office',
    'hi', 'hello', 'sales', 'business', 'partnership', 'support',
)

# Rotating discovery streams strictly targeting high-purchase-intent Vietnamese B2B buyers
HUNT_STREAMS = [
    {
        'key': 'github_vn_orgs',
        'label': 'Doanh nghiệp Công nghệ & Tech Việt Nam',
        'kind': 'github_orgs',
        'query': 'location:Vietnam type:org',
        'icp': 'doanh_nghiep',
        'product': 'lanyard',
        'est_qty': 120,
        'platform': 'github',
    },
    {
        'key': 'wikidata_universities',
        'label': 'Trường Đại học & Học viện Việt Nam',
        'kind': 'wikidata',
        'wd_class': 'Q3918',
        'icp': 'truong_hoc',
        'product': 'lanyard',
        'est_qty': 300,
        'platform': 'web',
    },
    {
        'key': 'wikidata_companies',
        'label': 'Doanh nghiệp & Tập đoàn Việt Nam',
        'kind': 'wikidata',
        'wd_class': 'Q4830453',
        'icp': 'doanh_nghiep',
        'product': 'pvc',
        'est_qty': 150,
        'platform': 'web',
    },
    {
        'key': 'github_hcm_orgs',
        'label': 'Doanh nghiệp & Startup TP.HCM',
        'kind': 'github_orgs',
        'query': 'location:"Ho Chi Minh" type:org',
        'icp': 'doanh_nghiep',
        'product': 'lanyard',
        'est_qty': 100,
        'platform': 'github',
    },
    {
        'key': 'wikidata_hospitals',
        'label': 'Bệnh viện & Phòng khám Tư nhân / Quốc tế',
        'kind': 'wikidata',
        'wd_class': 'Q16917',
        'icp': 'benh_vien',
        'product': 'pvc',
        'est_qty': 200,
        'platform': 'web',
    },
    {
        'key': 'github_hn_orgs',
        'label': 'Doanh nghiệp & Công ty Hà Nội',
        'kind': 'github_orgs',
        'query': 'location:Hanoi type:org',
        'icp': 'doanh_nghiep',
        'product': 'holder',
        'est_qty': 100,
        'platform': 'github',
    },
]


def get_hunter_state() -> dict:
    raw = read_setting(HUNTER_STATE_KEY)
    state = raw if isinstance(raw, dict) else {}
    state.setdefault('stream_index', 0)
    state.setdefault('offsets', {})
    state.setdefault('visited_urls', [])
    state.setdefault('last_hunt_at', '')
    state.setdefault('last_hunt_summary', '')
    state.setdefault('total_hunts', 0)
    return state


def _save_hunter_state(state: dict) -> None:
    visited = state.get('visited_urls') or []
    if len(visited) > 400:
        state['visited_urls'] = visited[-400:]
    row = db.session.get(SiteSetting, HUNTER_STATE_KEY)
    if row is None:
        row = SiteSetting(key=HUNTER_STATE_KEY)
        db.session.add(row)
    row.value_json = json.dumps(state, ensure_ascii=False)
    db.session.commit()


def _is_safe_public_url(url: str) -> bool:
    """SSRF guard: allows only public http/https hostnames resolving to globally routable IPs."""
    try:
        parsed = urlsplit(str(url or '').strip())
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return False
        host = parsed.hostname.lower().strip('.')
        if host in ('localhost', '127.0.0.1', '0.0.0.0', '::1') or host.endswith(('.local', '.internal', '.localhost')):
            return False
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos[:4]:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                return False
        return True
    except Exception:
        return False


def _safe_fetch_html(url: str, max_bytes: int = 260_000, timeout: tuple = (3.5, 6.0)) -> tuple:
    """Fetches an HTML page safely (SSRF-checked, size-capped). Returns (final_url, html_text)."""
    if not _is_safe_public_url(url):
        return '', ''
    try:
        with requests.get(url, headers=_BROWSER_HEADERS, timeout=timeout, stream=True, allow_redirects=True) as resp:
            if resp.status_code >= 400:
                return '', ''
            if resp.url and not _is_safe_public_url(resp.url):
                return '', ''
            ctype = (resp.headers.get('Content-Type') or '').lower()
            if ctype and ('text/' not in ctype and 'html' not in ctype and 'xml' not in ctype):
                return '', ''
            chunks = []
            total = 0
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total >= max_bytes:
                    break
            raw = b''.join(chunks)
            encoding = resp.encoding or 'utf-8'
            return resp.url or url, raw.decode(encoding, errors='ignore')
    except Exception:
        return '', ''


def _score_email_candidate(email: str, site_host: str) -> int:
    local, dom = email.split('@', 1)
    score = 10
    if site_host and (dom == site_host or dom.endswith('.' + site_host) or site_host.endswith('.' + dom)):
        score += 30
    for idx, pref in enumerate(_PREFERRED_LOCAL_PREFIXES):
        if local == pref or local.startswith(pref + '.') or local.startswith(pref + '_'):
            score += max(8, 28 - idx)
            break
    if dom in ('gmail.com', 'yahoo.com', 'outlook.com'):
        score -= 10
    return score


def _extract_emails_from_html(html: str, site_host: str = '') -> list:
    if not html:
        return []
    raw_candidates = []
    for m in _MAILTO_RE.findall(html):
        raw_candidates.append(m)
    clean_html = _SCRIPT_STYLE_RE.sub(' ', html)
    for m in _EMAIL_SCAN_RE.findall(clean_html):
        raw_candidates.append(m)

    valid = {}
    for raw in raw_candidates:
        em = _validate_outreach_email(raw)
        if not em:
            continue
        if any(em.endswith(ext) for ext in _BAD_EMAIL_EXT):
            continue
        dom = em.split('@', 1)[1]
        if any(dom == b or dom.endswith('.' + b) for b in _BAD_EMAIL_DOMAINS):
            continue
        if em not in valid:
            valid[em] = _score_email_candidate(em, site_host)

    return [k for k, _ in sorted(valid.items(), key=lambda kv: (-kv[1], kv[0]))]


def _html_to_plain_excerpt(html: str, max_chars: int = 3000) -> str:
    if not html:
        return ''
    no_script = _SCRIPT_STYLE_RE.sub(' ', html)
    text = re.sub(r'<[^>]+>', ' ', no_script)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:max_chars]


def _find_contact_subpages(base_url: str, html: str) -> list:
    if not html or not base_url:
        return []
    base_host = (urlsplit(base_url).hostname or '').lower()
    subpages = []
    seen = {base_url.rstrip('/')}
    for href in _HREF_RE.findall(html):
        low = href.lower().strip()
        if low.startswith(('javascript:', 'mailto:', 'tel:', 'data:')):
            continue
        if any(kw in low for kw in ('lien-he', 'lienhe', 'contact', 'gioi-thieu', 'about')):
            full = urljoin(base_url, href)
            if (urlsplit(full).hostname or '').lower() == base_host:
                norm = full.rstrip('/')
                if norm not in seen:
                    seen.add(norm)
                    subpages.append(full)
                    if len(subpages) >= 2:
                        break
    return subpages


def extract_contact_emails_and_text(url: str) -> tuple:
    """Crawls homepage + up to 2 contact subpages. Returns (emails: list[str], page_text: str)."""
    final_url, html = _safe_fetch_html(url)
    if not html:
        return [], ''
    site_host = (urlsplit(final_url or url).hostname or '').lower().removeprefix('www.')
    page_text = _html_to_plain_excerpt(html)
    emails = _extract_emails_from_html(html, site_host=site_host)
    if emails:
        return emails, page_text
    for sub in _find_contact_subpages(final_url or url, html):
        _, sub_html = _safe_fetch_html(sub, max_bytes=180_000, timeout=(3.0, 5.0))
        sub_emails = _extract_emails_from_html(sub_html, site_host=site_host)
        if sub_emails:
            return sub_emails, page_text
    return [], page_text


def extract_contact_emails_from_site(url: str) -> list:
    emails, _ = extract_contact_emails_and_text(url)
    return emails


def _fetch_github_org_candidates(stream: dict, offset: int, limit: int = 8) -> tuple:
    """Fetches a page of real Vietnamese GitHub orgs with public emails and official company websites."""
    page = max(1, (offset // max(1, limit)) + 1)
    if page > 30:
        page = 1
    gh_headers = dict(_API_HEADERS)
    gh_headers['Accept'] = 'application/vnd.github+json'
    gh_token = (os.environ.get('GITHUB_TOKEN') or '').strip()
    if gh_token:
        gh_headers['Authorization'] = f'Bearer {gh_token}'

    try:
        resp = requests.get(
            'https://api.github.com/search/users',
            params={'q': stream['query'], 'sort': 'followers', 'per_page': limit, 'page': page},
            headers=gh_headers,
            timeout=(4, 8),
        )
        if resp.status_code != 200:
            return [], offset, f'GitHub HTTP {resp.status_code}'
        items = resp.json().get('items') or []
        if not items:
            return [], 0, 'Hết trang GitHub — quay vòng từ trang 1'
        candidates = []
        for it in items:
            u_url = it.get('url')
            if not u_url:
                continue
            try:
                ur = requests.get(u_url, headers=gh_headers, timeout=(3, 6))
                if ur.status_code != 200:
                    continue
                u = ur.json()
            except Exception:
                continue
            org_name = (u.get('name') or u.get('login') or '').strip()
            blog = (u.get('blog') or '').strip()
            if blog and not blog.startswith(('http://', 'https://')):
                blog = 'https://' + blog
            # Skip tiny/toy orgs with no real external website
            if not blog:
                continue
            loc = (u.get('location') or 'Việt Nam').strip()
            desc = (u.get('description') or '').strip()
            signal = f'Doanh nghiệp công nghệ tại {loc}'
            if desc:
                signal += f' — {desc[:160]}'
            candidates.append({
                'company_or_org': org_name,
                'email': (u.get('email') or '').strip(),
                'source_url': blog,
                'website': blog,
                'source_platform': stream['platform'],
                'icp_segment': stream['icp'],
                'recommended_product': stream['product'],
                'estimated_qty': stream['est_qty'],
                'contact_name': 'Phòng Hành chính / Nhân sự',
                'signal_summary': signal,
            })
        return candidates, offset + len(items), f'GitHub trang {page}: lấy {len(candidates)} tổ chức có website riêng'
    except Exception as exc:
        return [], offset, f'Lỗi GitHub API: {type(exc).__name__}'


def _fetch_wikidata_candidates(stream: dict, offset: int, limit: int = 12) -> tuple:
    """Queries Wikidata SPARQL for real Vietnamese universities, private clinics & enterprises with websites."""
    wd_class = stream['wd_class']
    sparql = (
        'SELECT DISTINCT ?itemLabel ?website WHERE {\n'
        '  ?item wdt:P17 wd:Q881 ;\n'
        f'        wdt:P31/wdt:P279* wd:{wd_class} ;\n'
        '        wdt:P856 ?website .\n'
        '  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }\n'
        f'}} LIMIT {int(limit)} OFFSET {int(offset)}'
    )
    try:
        resp = requests.get(
            'https://query.wikidata.org/sparql',
            params={'query': sparql, 'format': 'json'},
            headers=_API_HEADERS,
            timeout=(5, 12),
        )
        if resp.status_code != 200:
            return [], offset, f'Wikidata HTTP {resp.status_code}'
        bindings = (resp.json().get('results') or {}).get('bindings') or []
        if not bindings:
            return [], 0, f'Hết danh sách {stream["key"]} — quay vòng từ đầu'

        contact_by_icp = {
            'truong_hoc': 'Phòng Công tác Sinh viên / Truyền thông',
            'benh_vien': 'Phòng Hành chính / Nhân sự',
            'doanh_nghiep': 'Phòng Hành chính Nhân sự / Mua hàng',
        }
        signal_by_icp = {
            'truong_hoc': 'Trường đại học / học viện tại Việt Nam có nhu cầu thẻ & dây đeo sinh viên, CLB định kỳ',
            'benh_vien': 'Bệnh viện / phòng khám tư nhân quốc tế tại Việt Nam cần thẻ nhận diện đội ngũ y bác sĩ',
            'doanh_nghiep': 'Doanh nghiệp đang hoạt động tại Việt Nam có nhu cầu đồng bộ thẻ & dây đeo nhân viên',
        }
        candidates = []
        seen_urls = set()
        for b in bindings:
            name = (b.get('itemLabel') or {}).get('value', '').strip()
            site = (b.get('website') or {}).get('value', '').strip()
            if not name or not site or name.startswith('Q'):
                continue
            norm_site = site.rstrip('/').lower()
            if norm_site in seen_urls:
                continue
            seen_urls.add(norm_site)
            candidates.append({
                'company_or_org': name,
                'email': '',
                'source_url': site,
                'website': site,
                'source_platform': stream['platform'],
                'icp_segment': stream['icp'],
                'recommended_product': stream['product'],
                'estimated_qty': stream['est_qty'],
                'contact_name': contact_by_icp.get(stream['icp'], 'Phòng Hành chính'),
                'signal_summary': signal_by_icp.get(stream['icp'], 'Đơn vị hoạt động tại Việt Nam'),
            })
        return candidates, offset + len(bindings), f'Wikidata ({stream["key"]}) offset {offset}: lấy {len(candidates)} đơn vị'
    except Exception as exc:
        return [], offset, f'Lỗi Wikidata: {type(exc).__name__}'


def _existing_email_set() -> set:
    emails = {
        (r[0] or '').strip().lower()
        for r in db.session.query(OutboundProspect.email).all()
        if r[0]
    }
    emails.update(
        (r[0] or '').strip().lower()
        for r in db.session.query(CustomerProfile.email).filter(CustomerProfile.email != '').all()
        if r[0]
    )
    emails.update(
        (r[0] or '').strip().lower()
        for r in db.session.query(Quote.email).filter(Quote.email != '').all()
        if r[0]
    )
    return emails


def run_live_hunt_step(
    icp_filter: str = 'all',
    target_new: int = 1,
    max_seconds: int = 18,
    auto_send: bool = False,
    actor: str = 'agent:hunter',
    site_origin: str = 'https://tagluxe.store',
) -> dict:
    """Runs one bounded live discovery step with strict daily caps & buyer-intent qualification (no blind junk scraping)."""
    from backend.services.lead_qualification import evaluate_prospect_qualification

    cfg = get_company_config()
    if not cfg.get('company_enabled') or not cfg.get('auto_hunt_prospects', True):
        return {
            'success': False,
            'error': 'Phòng Săn Khách đang tạm tắt trong cấu hình Công ty AI.',
            'found_count': 0,
            'has_more': False,
        }

    # Hard Guardrail A: Daily qualified discovery cap + pending approval backlog cap
    now_vn = vietnam_now()
    today_start = now_vn.replace(hour=0, minute=0, second=0, microsecond=0)
    discovered_today = OutboundProspect.query.filter(OutboundProspect.created_at >= today_start).count()
    max_daily_discover = max(1, int(cfg.get('max_daily_prospects_discovered', 8)))
    pending_backlog = OutboundProspect.query.filter_by(status='pending_approval').count()
    min_lead_score = max(40, int(cfg.get('min_lead_score', 65)))
    min_event_lead_days = max(3, int(cfg.get('min_event_lead_days', 10)))

    if discovered_today >= max_daily_discover:
        msg = f'Đã đạt giới hạn săn khách chất lượng hôm nay ({discovered_today}/{max_daily_discover} khách) — tự dừng để tránh cào rác dữ liệu.'
        return {
            'success': True,
            'capped': True,
            'found_count': 0,
            'has_more': False,
            'discovered_today': discovered_today,
            'max_daily_prospects_discovered': max_daily_discover,
            'trace': [f'🛑 {msg}'],
            'message': msg,
        }

    if pending_backlog >= 15:
        msg = f'Đang có {pending_backlog} khách chờ duyệt trên bảng — vui lòng duyệt/bỏ bớt trước khi săn thêm để giữ danh sách sạch.'
        return {
            'success': True,
            'capped': True,
            'found_count': 0,
            'has_more': False,
            'discovered_today': discovered_today,
            'max_daily_prospects_discovered': max_daily_discover,
            'trace': [f'🛑 {msg}'],
            'message': msg,
        }

    remaining_daily = max(1, max_daily_discover - discovered_today)
    target_new = max(1, min(remaining_daily, min(10, int(target_new or 1))))
    max_seconds = max(6, min(45, int(max_seconds or 18)))
    started = time.monotonic()

    icp_clean = str(icp_filter or 'all').strip().lower()
    streams = [s for s in HUNT_STREAMS if icp_clean in ('', 'all') or s['icp'] == icp_clean]
    if not streams:
        streams = list(HUNT_STREAMS)

    state = get_hunter_state()
    offsets = dict(state.get('offsets') or {})
    visited_set = set(state.get('visited_urls') or [])
    existing_emails = _existing_email_set()

    trace = []
    discovered_ready = []
    scanned_sites = 0
    skipped_dups = 0
    skipped_unqualified = 0
    stream_idx = int(state.get('stream_index') or 0) % len(streams)

    streams_tried = 0
    while streams_tried < min(3, len(streams)) and len(discovered_ready) < target_new:
        if (time.monotonic() - started) >= max_seconds:
            break
        stream = streams[stream_idx]
        stream_idx = (stream_idx + 1) % len(streams)
        streams_tried += 1

        cur_offset = int(offsets.get(stream['key'], 0) or 0)
        if stream['kind'] == 'github_orgs':
            candidates, next_offset, note = _fetch_github_org_candidates(stream, cur_offset, limit=8)
        else:
            candidates, next_offset, note = _fetch_wikidata_candidates(stream, cur_offset, limit=10)

        offsets[stream['key']] = next_offset
        trace.append(f'[{stream["label"]}] {note}')

        for cand in candidates:
            if len(discovered_ready) >= target_new or (time.monotonic() - started) >= max_seconds:
                break

            site_url = (cand.get('website') or cand.get('source_url') or '').strip()
            norm_site = site_url.rstrip('/').lower()

            # Pre-check org name / URL BEFORE wasting HTTP crawl time (instant skip for gov/police/competitors/past events)
            pre_q = evaluate_prospect_qualification(
                cand,
                today=now_vn.date(),
                min_event_lead_days=min_event_lead_days,
                min_lead_score=1,  # Only run hard blockers in pre-check before email is extracted
            )
            if not pre_q['qualified'] and pre_q['score'] == 0:
                skipped_unqualified += 1
                trace.append(f'✕ Lọc bỏ: {cand["company_or_org"]} — {pre_q["reason"]}')
                if norm_site:
                    visited_set.add(norm_site)
                continue

            page_text = ''
            chosen_email = _validate_outreach_email(cand.get('email', ''))
            if chosen_email and chosen_email in existing_emails:
                skipped_dups += 1
                chosen_email = ''

            if not chosen_email and site_url and norm_site not in visited_set:
                visited_set.add(norm_site)
                scanned_sites += 1
                site_emails, page_text = extract_contact_emails_and_text(site_url)
                for em in site_emails:
                    if em in existing_emails:
                        skipped_dups += 1
                        continue
                    chosen_email = em
                    break

            if not chosen_email:
                continue

            cand_check = dict(cand, email=chosen_email)
            qual = evaluate_prospect_qualification(
                cand_check,
                page_text=page_text,
                today=now_vn.date(),
                min_event_lead_days=min_event_lead_days,
                min_lead_score=min_lead_score,
            )
            if not qual['qualified']:
                skipped_unqualified += 1
                trace.append(f'✕ Lọc bỏ ({qual["score"]}/100): {cand["company_or_org"]} <{chosen_email}> — {qual["reason"]}')
                continue

            final_score = qual['score']
            final_reason = qual['reason']
            ai_tag = ''
            if cfg.get('gemini_configured'):
                from backend.services.agent_company import ai_verify_prospect_with_gemini
                ai_check = ai_verify_prospect_with_gemini(cand_check, page_text=page_text, cfg=cfg)
                if ai_check is not None:
                    if not ai_check['approved'] or ai_check['score'] < min_lead_score:
                        skipped_unqualified += 1
                        trace.append(
                            f'✕ AI {ai_check["model"]} lọc bỏ ({ai_check["score"]}/100): '
                            f'{cand["company_or_org"]} <{chosen_email}> — {ai_check["reason"] or "Không đủ tín hiệu mua B2B"}'
                        )
                        continue
                    final_score = int(round((qual['score'] + ai_check['score']) / 2))
                    if ai_check.get('reason'):
                        final_reason = ai_check['reason']
                    ai_tag = f'AI {ai_check["model"]} · '

            existing_emails.add(chosen_email)
            cand['email'] = chosen_email
            cand['signal_summary'] = f'[{ai_tag}Điểm mua {final_score}/100] {final_reason}'
            if qual.get('detected_event_date'):
                cand['event_date'] = qual['detected_event_date']
            discovered_ready.append(cand)
            trace.append(f'✓ Đạt chuẩn ({ai_tag}{final_score}/100): {cand["company_or_org"]} ({chosen_email}) — {final_reason}')

    created_prospects = []
    auto_sent_count = 0
    if discovered_ready:
        ing = agent_ingest_prospects(discovered_ready, actor=actor, site_origin=site_origin)
        if ing.get('success'):
            created_prospects = ing.get('prospects') or []
            if (
                auto_send
                and not cfg.get('require_outreach_approval', True)
                and get_email_transport_status().get('configured')
                and get_email_transport_status().get('provider') != 'smtp'
            ):
                for pr in created_prospects:
                    if pr.get('status') == 'approved':
                        sres = agent_send_prospect_now(pr['id'], actor=actor, auto_approve=False)
                        if sres.get('success') and sres.get('sent'):
                            auto_sent_count += 1
                            pr['status'] = 'sent'

    elapsed_sec = round(time.monotonic() - started, 1)
    now_str = vietnam_now().strftime('%d/%m/%Y %H:%M:%S')
    new_discovered_today = discovered_today + len(created_prospects)
    state['stream_index'] = stream_idx
    state['offsets'] = offsets
    state['visited_urls'] = list(visited_set)[-400:]
    state['last_hunt_at'] = now_str
    state['total_hunts'] = int(state.get('total_hunts') or 0) + 1
    state['last_hunt_summary'] = (
        f'Đạt chuẩn {len(created_prospects)} khách (hôm nay {new_discovered_today}/{max_daily_discover} · quét {scanned_sites} site · lọc bỏ {skipped_unqualified} rác/không phù hợp) trong {elapsed_sec}s'
    )
    _save_hunter_state(state)

    return {
        'success': True,
        'capped': new_discovered_today >= max_daily_discover,
        'found_count': len(created_prospects),
        'auto_sent_count': auto_sent_count,
        'scanned_sites': scanned_sites,
        'skipped_duplicates': skipped_dups,
        'skipped_unqualified': skipped_unqualified,
        'discovered_today': new_discovered_today,
        'max_daily_prospects_discovered': max_daily_discover,
        'elapsed_sec': elapsed_sec,
        'prospects': created_prospects,
        'trace': trace,
        'has_more': new_discovered_today < max_daily_discover,
        'last_hunt_at': now_str,
    }
