"""First-party lightweight aggregated traffic & conversion funnel telemetry for TAGLUXE."""
import re
from datetime import timedelta
from sqlalchemy import func
from backend.database import db
from backend.models import DailyTrafficMetric, Quote
from backend.time_utils import vietnam_now

ALLOWED_EVENTS = frozenset({
    'page_view',
    'product_view',
    'landing_view',
    'guide_view',
    'calc_interact',
    'upsell_click',
    'zalo_click',
    'quote_submit',
    'demo_submit',
    'pdf_download',
    'quote_share_view',
    'mockup_export',
    'banner_click',
})

_BOT_RE = re.compile(
    r'bot|crawler|spider|slurp|curl|wget|python-requests|go-http-client|headlesschrome|lighthouse|uptime|monitor|pingdom|ahrefs|semrush|mj12bot',
    re.I,
)


def is_bot_user_agent(ua: str) -> bool:
    return bool(_BOT_RE.search(ua or ''))


def _clean_path(raw: str) -> str:
    p = str(raw or '/').strip().split('?', 1)[0].split('#', 1)[0]
    if not p.startswith('/'):
        p = '/' + p
    if len(p) > 1 and p.endswith('/'):
        p = p.rstrip('/')
    return p[:160] or '/'


def _clean_tag(raw: str, default: str = '', limit: int = 80) -> str:
    val = re.sub(r'[^a-zA-Z0-9._:/\- ]+', '', str(raw or '').strip())
    return (val[:limit] or default)


def record_traffic_event(event_name: str, path: str = '/', utm_source: str = 'direct',
                         utm_campaign: str = '', value_vnd: int = 0) -> bool:
    """Upserts a single daily aggregated funnel counter without bloating Supabase Free storage."""
    ev = str(event_name or '').strip().lower()
    if ev not in ALLOWED_EVENTS:
        return False

    now = vietnam_now()
    today = now.date()
    c_path = _clean_path(path)
    c_src = _clean_tag(utm_source, default='direct', limit=80).lower()
    c_camp = _clean_tag(utm_campaign, default='', limit=100)
    try:
        val = max(0, min(10_000_000_000, int(value_vnd or 0)))
    except (TypeError, ValueError):
        val = 0

    try:
        row = DailyTrafficMetric.query.filter_by(
            metric_date=today,
            event_name=ev,
            path=c_path,
            utm_source=c_src,
            utm_campaign=c_camp,
        ).first()
        if row is None:
            row = DailyTrafficMetric(
                metric_date=today,
                event_name=ev,
                path=c_path,
                utm_source=c_src,
                utm_campaign=c_camp,
                hits=1,
                value_vnd=val,
                updated_at=now,
            )
            db.session.add(row)
        else:
            row.hits = int(row.hits or 0) + 1
            row.value_vnd = int(row.value_vnd or 0) + val
            row.updated_at = now
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


def get_traffic_funnel_summary(days: int = 7) -> dict:
    """Returns 7-day/30-day visitor funnel, top traffic sources, and top SEO landing pages."""
    today = vietnam_now().date()
    since = today - timedelta(days=max(1, days) - 1)

    rows = (
        db.session.query(
            DailyTrafficMetric.event_name,
            func.coalesce(func.sum(DailyTrafficMetric.hits), 0),
            func.coalesce(func.sum(DailyTrafficMetric.value_vnd), 0),
        )
        .filter(DailyTrafficMetric.metric_date >= since)
        .group_by(DailyTrafficMetric.event_name)
        .all()
    )
    counts = {ev: int(h or 0) for ev, h, _ in rows}
    values = {ev: int(v or 0) for ev, _, v in rows}

    pageviews = counts.get('page_view', 0)
    calc_interacts = counts.get('calc_interact', 0)
    zalo_clicks = counts.get('zalo_click', 0)
    quote_submits = counts.get('quote_submit', 0)
    demo_submits = counts.get('demo_submit', 0)
    pdf_downloads = counts.get('pdf_download', 0)
    mockup_exports = counts.get('mockup_export', 0)
    upsell_clicks = counts.get('upsell_click', 0)
    total_leads = quote_submits + demo_submits
    cvr_pct = round((total_leads / pageviews) * 100, 2) if pageviews > 0 else 0.0
    zalo_ctr_pct = round((zalo_clicks / pageviews) * 100, 2) if pageviews > 0 else 0.0

    # Top traffic sources (page_view + leads)
    src_rows = (
        db.session.query(
            DailyTrafficMetric.utm_source,
            DailyTrafficMetric.event_name,
            func.coalesce(func.sum(DailyTrafficMetric.hits), 0),
            func.coalesce(func.sum(DailyTrafficMetric.value_vnd), 0),
        )
        .filter(DailyTrafficMetric.metric_date >= since)
        .group_by(DailyTrafficMetric.utm_source, DailyTrafficMetric.event_name)
        .all()
    )
    src_map = {}
    for src, ev, h, val in src_rows:
        entry = src_map.setdefault(src or 'direct', {'source': src or 'direct', 'views': 0, 'leads': 0, 'zalo': 0, 'value_vnd': 0})
        if ev == 'page_view':
            entry['views'] += int(h or 0)
        elif ev in ('quote_submit', 'demo_submit'):
            entry['leads'] += int(h or 0)
            entry['value_vnd'] += int(val or 0)
        elif ev == 'zalo_click':
            entry['zalo'] += int(h or 0)
    top_sources = sorted(src_map.values(), key=lambda x: (x['leads'], x['views']), reverse=True)[:8]

    # Top landing pages
    path_rows = (
        db.session.query(
            DailyTrafficMetric.path,
            DailyTrafficMetric.event_name,
            func.coalesce(func.sum(DailyTrafficMetric.hits), 0),
        )
        .filter(
            DailyTrafficMetric.metric_date >= since,
            DailyTrafficMetric.event_name.in_(('page_view', 'quote_submit', 'zalo_click', 'pdf_download')),
        )
        .group_by(DailyTrafficMetric.path, DailyTrafficMetric.event_name)
        .all()
    )
    path_map = {}
    for p, ev, h in path_rows:
        entry = path_map.setdefault(p or '/', {'path': p or '/', 'views': 0, 'leads': 0, 'zalo': 0, 'pdfs': 0})
        if ev == 'page_view':
            entry['views'] += int(h or 0)
        elif ev == 'quote_submit':
            entry['leads'] += int(h or 0)
        elif ev == 'zalo_click':
            entry['zalo'] += int(h or 0)
        elif ev == 'pdf_download':
            entry['pdfs'] += int(h or 0)
    top_pages = sorted(path_map.values(), key=lambda x: (x['views'], x['leads']), reverse=True)[:10]

    # Real quotes attributed via UTM in last N days
    since_dt = vietnam_now() - timedelta(days=max(1, days))
    utm_quotes = (
        db.session.query(Quote.utm_source, func.count(Quote.id), func.coalesce(func.sum(Quote.total_price), 0))
        .filter(Quote.created_at >= since_dt)
        .group_by(Quote.utm_source)
        .all()
    )
    attributed_quotes = [
        {'source': (s or 'direct'), 'quotes': int(c or 0), 'value_vnd': int(v or 0)}
        for s, c, v in utm_quotes
    ]

    return {
        'period_days': days,
        'pageviews': pageviews,
        'calc_interacts': calc_interacts,
        'upsell_clicks': upsell_clicks,
        'zalo_clicks': zalo_clicks,
        'quote_submits': quote_submits,
        'demo_submits': demo_submits,
        'total_leads': total_leads,
        'pdf_downloads': pdf_downloads,
        'mockup_exports': mockup_exports,
        'submitted_value_vnd': values.get('quote_submit', 0),
        'visitor_to_lead_pct': cvr_pct,
        'zalo_ctr_pct': zalo_ctr_pct,
        'top_sources': top_sources,
        'top_landing_pages': top_pages,
        'attributed_quotes': attributed_quotes,
    }
