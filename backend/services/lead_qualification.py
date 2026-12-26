"""Strict B2B Lead Qualification & Anti-Junk Guardrails for TAGLUXE Lead Hunter.

Prevents blind scraping and ensures only high-purchase-intent Vietnamese B2B prospects
enter the CRM approval queue:
1. Hard-blocks past events, recap posts, and events too close to produce (< min_event_lead_days, default 10 days).
2. Hard-blocks government/police/military/public-bidding agencies (.gov.vn, Bo Cong An, UBND, So...).
3. Hard-blocks printing / lanyard / gift-printing competitors.
4. Hard-blocks non-commercial hobby/student repos without real business websites.
5. Scores genuine buyer intent (0-100) and requires score >= min_lead_score (default 65).
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlsplit

from backend.time_utils import vietnam_now

# Free webmail providers (penalized unless backed by strong verified private org signals)
_FREE_EMAIL_DOMAINS = {
    'gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.com.vn',
    'hotmail.com', 'outlook.com', 'live.com', 'icloud.com', 'zoho.com',
}

# Direct buying / decision-maker inbox prefixes
_BUYING_INBOX_PREFIXES = (
    'hr', 'nhansu', 'tuyendung', 'recruitment', 'talent',
    'events', 'event', 'btc', 'sukien',
    'procurement', 'muahang', 'purchasing', 'admin', 'hanhchinh',
    'marketing', 'pr', 'truyenthong', 'brand', 'comms',
    'ctsv', 'congtacsinhvien', 'tuyensinh', 'doanthanhnien',
    'contact', 'lienhe', 'info', 'hello', 'hi', 'sales', 'business', 'office', 'cskh',
)

# Hard blocklist #1: Government, police, military, state public-bidding bodies
_GOV_DOMAIN_SUFFIXES = (
    '.gov.vn', '.gov', 'chinhphu.vn', 'bocongan.gov.vn', 'mod.gov.vn',
    'tphcm.gov.vn', 'hanoi.gov.vn', 'danang.gov.vn',
)
_GOV_NAME_KEYWORDS = (
    'bộ công an', 'bo cong an', 'công an nhân dân', 'công an tỉnh', 'công an thành phố',
    'bộ quốc phòng', 'quân đội nhân dân', 'bệnh viện quân y', 'quân khu ',
    'ủy ban nhân dân', 'uỷ ban nhân dân', 'ubnd ', 'hội đồng nhân dân', 'hdnd ',
    'mặt trận tổ quốc', 'đảng ủy', 'tỉnh ủy', 'thành ủy',
    'viện kiểm sát', 'tòa án nhân dân', 'toà án nhân dân',
    'sở khoa học', 'sở y tế', 'sở giáo dục', 'sở thông tin', 'sở công thương',
    'sở văn hóa', 'sở tài chính', 'sở kế hoạch', 'sở xây dựng', 'sở nội vụ',
    'sở giao thông', 'sở du lịch', 'sở nông nghiệp', 'sở lao động', 'sở tư pháp',
    'tổng cục ', 'chi cục ', 'cục thuế', 'cục hải quan', 'cục quản lý',
    'bộ y tế', 'bộ giáo dục', 'bộ tài chính', 'bộ công thương', 'bộ nội vụ', 'bộ ngoại giao',
    'bệnh viện đa khoa tỉnh', 'bệnh viện đa khoa huyện', 'bệnh viện công an',
    'trung tâm y tế huyện', 'trung tâm y tế quận', 'trạm y tế ',
    'đại sứ quán', 'lãnh sự quán', 'bảo tàng lịch sử', 'bảo tàng mỹ thuật', 'thư viện quốc gia',
    'yhctbca',
)

# Hard blocklist #2: Printing / Lanyard / Gift competitors (never pitch competitors)
_COMPETITOR_KEYWORDS = (
    'in dây đeo', 'in day deo', 'dây đeo thẻ', 'day deo the', 'lanyard',
    'in thẻ nhựa', 'in the nhua', 'xưởng in ', 'xuong in ', 'công ty in ấn',
    'in ấn quảng cáo', 'in an quang cao', 'quà tặng doanh nghiệp', 'qua tang doanh nghiep',
    'quà tặng quảng cáo', 'in chuyển nhiệt', 'in lụa', 'in uv ', 'in nhanh ',
    'printshop', 'printing house', 'printing company', 'in ấn bao bì', 'in bao bì',
)

# Hard blocklist #3: Non-commercial personal / homework / toy repos
_TOY_ORG_KEYWORDS = (
    'homework', 'assignment', 'student project', 'study group', 'dotfiles',
    'awesome-', 'ctf team', 'competitive programming', 'bài tập lớn', 'nhóm học tập',
    'đồ án môn', 'personal archive', 'my-org', 'test-org',
)

# Event-like & past-event recap markers
_EVENT_KEYWORDS = (
    'sự kiện', 'su kien', 'hội thảo', 'hoi thao', 'hội nghị', 'hoi nghi',
    'triển lãm', 'trien lam', 'summit', 'techday', 'tech day', 'expo',
    'marathon', 'festival', 'concert', 'conference', 'symposium', 'forum',
    'workshop', 'gala', 'award', 'championship', 'tournament', 'hackathons', 'hackathon',
)
_EVENT_AGENCY_KEYWORDS = (
    'công ty tổ chức sự kiện', 'tổ chức sự kiện chuyên nghiệp', 'event agency',
    'event management', 'truyền thông & sự kiện', 'truyền thông và sự kiện',
    'dịch vụ tổ chức sự kiện', 'event organizer', 'media & event', 'events agency',
)
_PAST_EVENT_PHRASES = (
    'đã diễn ra', 'da dien ra', 'khép lại thành công', 'khep lai thanh cong',
    'tổng kết sự kiện', 'tong ket su kien', 'nhìn lại sự kiện', 'nhin lai su kien',
    'vừa diễn ra', 'vua dien ra', 'thành công tốt đẹp', 'thanh cong tot dep',
    'kết thúc tốt đẹp', 'bế mạc', 'be mac', 'đã kết thúc', 'event recap',
    'recap sự kiện', 'highlight sự kiện', 'sau khi kết thúc', 'đã tổ chức thành công',
)

# Private / high-intent clinic & hospital whitelist indicators (versus public state hospitals)
_PRIVATE_MEDICAL_KEYWORDS = (
    'quốc tế', 'quoc te', 'tư nhân', 'tu nhan', 'nha khoa', 'thẩm mỹ', 'tham my',
    'phòng khám đa khoa', 'phòng khám quốc tế', 'clinic', 'international hospital',
    'vinmec', 'tâm anh', 'tam anh', 'hoàn mỹ', 'hoan my', 'thu cúc', 'thu cuc',
    'hồng ngọc', 'hong ngoc', 'medlatec', 'phương đông', 'phuong dong', 'fv hospital',
    'việt pháp', 'viet phap', 'hạnh phúc', 'hanh phuc', 'gia an', 'city international',
    'bệnh viện mắt sài gòn', 'careplus', 'raffles', 'family medical', 'columbia asia',
    'đại học y dược', 'phenikaa',
)

# Regex patterns for extracting concrete dates in Vietnamese & ISO formats
_ISO_DATE_RE = re.compile(r'\b(202\d)-(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])\b')
_VN_DMY_RE = re.compile(r'\b(0?[1-9]|[12]\d|3[01])[/.\-](0?[1-9]|1[0-2])[/.\-](202\d)\b')
_VN_PROSE_DATE_RE = re.compile(
    r'ngày\s+(0?[1-9]|[12]\d|3[01])\s+tháng\s+(0?[1-9]|1[0-2])(?:\s+năm|\s*[/.-])\s*(202\d)',
    re.IGNORECASE,
)
_VN_MONTH_YEAR_RE = re.compile(
    r'tháng\s+(0?[1-9]|1[0-2])(?:\s+năm|\s*[/.-])\s*(202\d)',
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r'\b(202[0-9])\b')


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def extract_dates_from_text(text: str) -> list[date]:
    """Extracts concrete calendar dates from Vietnamese/English text or URLs."""
    if not text:
        return []
    found = set()
    for y, m, d in _ISO_DATE_RE.findall(text):
        dt = _safe_date(y, m, d)
        if dt:
            found.add(dt)
    for d, m, y in _VN_DMY_RE.findall(text):
        dt = _safe_date(y, m, d)
        if dt:
            found.add(dt)
    for d, m, y in _VN_PROSE_DATE_RE.findall(text):
        dt = _safe_date(y, m, d)
        if dt:
            found.add(dt)
    for m, y in _VN_MONTH_YEAR_RE.findall(text):
        # Conservative: use day 15 of mentioned month so past months reject cleanly
        dt = _safe_date(y, m, 15)
        if dt:
            found.add(dt)
    return sorted(found)


def _host_of(url: str) -> str:
    try:
        return (urlsplit(str(url or '').strip()).hostname or '').lower().removeprefix('www.')
    except Exception:
        return ''


def evaluate_prospect_qualification(
    candidate: dict,
    *,
    page_text: str = '',
    today: date | None = None,
    min_event_lead_days: int = 10,
    min_lead_score: int = 65,
) -> dict:
    """Strictly qualifies a Vietnamese B2B prospect before saving to TAGLUXE CRM.

    Returns:
        {
            'qualified': bool,
            'score': int (0-100),
            'reason': str,
            'reasons_pos': list[str],
            'detected_event_date': str (YYYY-MM-DD or ''),
        }
    """
    ref_today = today or vietnam_now().date()
    lead_days = max(3, min(60, int(min_event_lead_days or 10)))
    min_score = max(40, min(95, int(min_lead_score or 65)))
    min_event_date = ref_today + timedelta(days=lead_days)

    company = str(candidate.get('company_or_org') or candidate.get('company') or '').strip()
    email = str(candidate.get('email') or '').strip().lower()
    source_url = str(candidate.get('source_url') or candidate.get('website') or '').strip()
    website = str(candidate.get('website') or source_url).strip()
    icp = str(candidate.get('icp_segment') or 'doanh_nghiep').strip().lower()
    signal = str(candidate.get('signal_summary') or '').strip()
    event_date_raw = str(candidate.get('event_date') or '').strip()
    platform = str(candidate.get('source_platform') or '').strip().lower()
    est_qty = int(candidate.get('estimated_qty') or 100)

    email_local, email_dom = (email.split('@', 1) if '@' in email else ('', ''))
    site_host = _host_of(website)
    source_host = _host_of(source_url)
    title_and_signal = f'{company} {signal}'.lower()
    full_text = f'{company} {signal} {event_date_raw} {source_url} {page_text[:4000]}'.lower()

    # --- HARD CHECK 0: Non-buyer technical / webmaster / system inbox addresses ---
    _non_buyer_locals = {
        'web.admin', 'webmaster', 'sysadmin', 'postmaster', 'hostmaster', 'admin.web',
        'it', 'it.support', 'noreply', 'no-reply', 'donotreply', 'mailer-daemon',
        'root', 'abuse', 'security', 'privacy', 'dpo', 'legal',
    }
    if email_local and (email_local in _non_buyer_locals or email_local.startswith(('web.admin', 'webmaster', 'noreply', 'no-reply'))):
        return {
            'qualified': False,
            'score': 0,
            'reason': f'Bỏ qua hộp thư kỹ thuật/quản trị web ({email_local}@) — không phải bộ phận mua hàng',
            'reasons_pos': [],
            'detected_event_date': '',
        }

    # --- HARD CHECK 1: Government / Police / Military / Public-bidding entities ---
    for dom in (email_dom, site_host, source_host):
        if dom and any(dom == suf.lstrip('.') or dom.endswith(suf) for suf in _GOV_DOMAIN_SUFFIXES):
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Bỏ qua cơ quan nhà nước ({dom}) — đấu thầu công, không phù hợp chào hàng qua email',
                'reasons_pos': [],
                'detected_event_date': '',
            }
    gov_check_text = re.sub(r'\bcơ\s+sở\b', '', title_and_signal)
    for kw in _GOV_NAME_KEYWORDS:
        if kw in gov_check_text or kw in email_local:
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Bỏ qua đơn vị hành chính / công an / nhà nước ("{kw.strip()}") — khả năng mua qua email rất thấp',
                'reasons_pos': [],
                'detected_event_date': '',
            }

    # --- HARD CHECK 2: Printing / Lanyard / Gift Competitors ---
    for kw in _COMPETITOR_KEYWORDS:
        if kw in title_and_signal or (site_host and kw.replace(' ', '') in site_host):
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Bỏ qua đối thủ cùng ngành in ấn / quà tặng ("{kw.strip()}")',
                'reasons_pos': [],
                'detected_event_date': '',
            }

    # --- HARD CHECK 3: Non-commercial hobby / student repos (GitHub / personal) ---
    for kw in _TOY_ORG_KEYWORDS:
        if kw in title_and_signal:
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Bỏ qua nhóm cá nhân / dự án học tập nhỏ ("{kw}") — không có nhu cầu mua B2B',
                'reasons_pos': [],
                'detected_event_date': '',
            }
    if platform == 'github':
        has_real_site = bool(site_host) and site_host not in ('github.com', 'github.io', 'facebook.com', 't.me', 'discord.gg')
        if not has_real_site:
            return {
                'qualified': False,
                'score': 0,
                'reason': 'Tổ chức GitHub không có website doanh nghiệp riêng — không đủ tin cậy mua hàng',
                'reasons_pos': [],
                'detected_event_date': '',
            }

    # --- HARD CHECK 4: Private/International filter for Hospitals (check org name/domain, NOT generic page prose) ---
    if icp == 'benh_vien':
        medical_identity = f'{company} {site_host} {email_dom}'.lower()
        is_private_medical = any(kw in medical_identity for kw in _PRIVATE_MEDICAL_KEYWORDS)
        if not is_private_medical:
            return {
                'qualified': False,
                'score': 0,
                'reason': 'Bệnh viện công lập / chưa xác minh là bệnh viện hoặc phòng khám tư nhân/quốc tế',
                'reasons_pos': [],
                'detected_event_date': '',
            }

    # --- HARD CHECK 5: Past / Too-Close Event Blocker (NEVER pitch yesterday's event!) ---
    is_event_agency = any(kw in full_text for kw in _EVENT_AGENCY_KEYWORDS)
    company_low = company.lower()
    is_event_candidate = (
        icp == 'su_kien'
        or bool(event_date_raw)
        or (not is_event_agency and any(kw in company_low for kw in _EVENT_KEYWORDS))
    )
    detected_future_date: date | None = None

    # Always block explicit past-event recap posts regardless of ICP
    if not is_event_agency:
        for phrase in _PAST_EVENT_PHRASES:
            if phrase in title_and_signal:
                return {
                    'qualified': False,
                    'score': 0,
                    'reason': f'Sự kiện đã diễn ra ("{phrase}") — tuyệt đối không gửi chào hàng sự kiện cũ',
                    'reasons_pos': [],
                    'detected_event_date': '',
                }

    if is_event_candidate and not is_event_agency:
        # 5a. Past recap wording in full crawled page -> instant reject
        for phrase in _PAST_EVENT_PHRASES:
            if phrase in full_text:
                return {
                    'qualified': False,
                    'score': 0,
                    'reason': f'Sự kiện đã diễn ra ("{phrase}") — tuyệt đối không gửi chào hàng sự kiện cũ',
                    'reasons_pos': [],
                    'detected_event_date': '',
                }

        # 5b. Check concrete dates from event_date, title, signal, URL, and page snippet
        explicit_dates = extract_dates_from_text(f'{event_date_raw} {company} {signal} {source_url}')
        page_dates = extract_dates_from_text(page_text[:4000]) if page_text else []
        all_dates = sorted(set(explicit_dates + page_dates))
        future_dates = [d for d in all_dates if d >= min_event_date]

        if all_dates and not future_dates:
            latest = all_dates[-1].strftime('%d/%m/%Y')
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Sự kiện đã qua hoặc quá sát ngày ({latest}, cần trước tối thiểu {lead_days} ngày để kịp sản xuất)',
                'reasons_pos': [],
                'detected_event_date': all_dates[-1].isoformat(),
            }

        if future_dates:
            detected_future_date = future_dates[0]
        else:
            # 5c. Check explicit year in event title / URL (e.g. "Summit 2026" when min_event_date is already 2027!)
            title_years = [int(y) for y in _YEAR_RE.findall(f'{company} {signal} {source_url}')]
            if title_years and max(title_years) < min_event_date.year:
                return {
                    'qualified': False,
                    'score': 0,
                    'reason': f'Sự kiện thuộc năm {max(title_years)} (quá cũ / quá sát ngày sang {min_event_date.year}) — bỏ qua',
                    'reasons_pos': [],
                    'detected_event_date': '',
                }
            # 5d. Strict rule: one-off events MUST have a verified future date >= today + lead_days
            return {
                'qualified': False,
                'score': 0,
                'reason': f'Sự kiện chưa có ngày tổ chức sắp tới rõ ràng (yêu cầu cách hôm nay ≥ {lead_days} ngày) — không cào đại',
                'reasons_pos': [],
                'detected_event_date': '',
            }

    # --- BUYER-INTENT SCORING (0 - 100) ---
    score = 0
    reasons_pos = []

    if icp == 'su_kien':
        score += 40
        if detected_future_date:
            reasons_pos.append(f'Sự kiện sắp diễn ra ({detected_future_date.strftime("%d/%m/%Y")})')
        elif is_event_agency:
            reasons_pos.append('Đơn vị tổ chức sự kiện chuyên nghiệp (nhu cầu quanh năm)')
    elif icp == 'doanh_nghiep':
        score += 35
        reasons_pos.append('Doanh nghiệp tư nhân có nhu cầu thẻ/dây nhân viên')
    elif icp == 'truong_hoc':
        score += 35
        reasons_pos.append('Trường ĐH / Trung tâm đào tạo (nhu cầu sinh viên & CLB quanh năm)')
    elif icp == 'benh_vien':
        score += 35
        reasons_pos.append('Bệnh viện / Phòng khám tư nhân & quốc tế')
    else:
        score += 28
        reasons_pos.append('CLB / Cộng đồng hoạt động định kỳ')

    # Email domain quality
    is_free_mail = email_dom in _FREE_EMAIL_DOMAINS
    if is_free_mail:
        score -= 10
    elif email_dom:
        score += 25
        reasons_pos.append(f'Email tên miền riêng (@{email_dom})')
        if site_host and (email_dom == site_host or email_dom.endswith('.' + site_host) or site_host.endswith('.' + email_dom)):
            score += 5

    # Buying department inbox
    if any(email_local == p or email_local.startswith(p + '.') or email_local.startswith(p + '_') for p in _BUYING_INBOX_PREFIXES):
        score += 15
        reasons_pos.append(f'Hộp thư đúng phòng ban phụ trách ({email_local}@)')

    # Real website presence
    if site_host and site_host not in ('facebook.com', 'linkedin.com', 'github.com'):
        score += 10
        if site_host.endswith('.vn'):
            score += 5

    # Buying signal / scale bonus
    if detected_future_date:
        score += 15
    elif any(kw in full_text for kw in ('tuyển dụng', 'career', 'nhân sự', 'sinh viên', 'phòng khám', 'nha khoa', 'hội thảo', 'sự kiện', 'khách hàng', 'giải pháp', 'công ty', 'tập đoàn', 'corporation', 'company', 'university', 'academy', 'studio', 'agency')):
        score += 10
        reasons_pos.append('Có tín hiệu hoạt động doanh nghiệp / tổ chức rõ ràng')

    if est_qty >= 50:
        score += 5

    score = max(0, min(100, score))

    if score < min_score:
        return {
            'qualified': False,
            'score': score,
            'reason': f'Điểm tiềm năng mua thấp ({score}/100 < ngưỡng {min_score}) — ưu tiên giữ danh sách sạch',
            'reasons_pos': reasons_pos,
            'detected_event_date': detected_future_date.isoformat() if detected_future_date else '',
        }

    return {
        'qualified': True,
        'score': score,
        'reason': ' · '.join(reasons_pos[:3]),
        'reasons_pos': reasons_pos,
        'detected_event_date': detected_future_date.isoformat() if detected_future_date else '',
    }
