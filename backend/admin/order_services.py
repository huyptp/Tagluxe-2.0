"""Order management & weekly batch supplier costing engine (1-8, 9-16, 17-24, 25-end of month)."""
import calendar
import re
import uuid
from datetime import date
from sqlalchemy import func, case
from backend.database import db
from backend.models import CustomerOrder, SupplierCostTier
from backend.admin.workspace_services import local_today
from backend.time_utils import vietnam_now

PRODUCT_TYPES = {
    'lanyard': 'Dây đeo thẻ',
    'pvc': 'Thẻ nhựa PVC',
    'holder': 'Vỏ đựng thẻ',
    'accessory': 'Phụ kiện rời',
    'other': 'Sản phẩm khác',
}

PRODUCT_TYPE_SHORT = {
    'lanyard': 'Dây đeo',
    'pvc': 'Thẻ nhựa',
    'holder': 'Vỏ thẻ',
    'accessory': 'Phụ kiện',
    'other': 'Khác',
}

LEGACY_PRODUCT_TYPES = {
    'combo': 'Bộ cũ (tách lẻ)',
}


def product_type_label(ptype: str, short: bool = False) -> str:
    if short:
        return PRODUCT_TYPE_SHORT.get(ptype) or LEGACY_PRODUCT_TYPES.get(ptype) or PRODUCT_TYPES.get(ptype, ptype or 'Khác')
    return PRODUCT_TYPES.get(ptype) or LEGACY_PRODUCT_TYPES.get(ptype, ptype or 'Sản phẩm khác')


TIER_CATEGORIES = ('lanyard', 'pvc', 'holder')

ORDER_STATUSES = (
    'Chờ duyệt mockup',
    'Đang sản xuất',
    'Đã giao khách',
    'Đã hủy',
)

DEFAULT_SUPPLIER_TIERS = [
    ('lanyard', 1, 50, 12000),
    ('lanyard', 51, 100, 10000),
    ('lanyard', 101, 300, 8500),
    ('lanyard', 301, 500, 7500),
    ('lanyard', 501, 1000, 6800),
    ('lanyard', 1001, 9999999, 6000),

    ('pvc', 1, 50, 7000),
    ('pvc', 51, 200, 5000),
    ('pvc', 201, 500, 4200),
    ('pvc', 501, 9999999, 3500),

    ('holder', 1, 50, 14000),
    ('holder', 51, 200, 11000),
    ('holder', 201, 500, 9500),
    ('holder', 501, 9999999, 8000),
]

BATCH_KEY_RE = re.compile(r'^(\d{4})-(\d{2})-C([1-4])$')


def ensure_default_supplier_tiers():
    """Seed starter supplier cost tiers once if the table is completely empty."""
    if SupplierCostTier.query.count() == 0:
        for cat, min_q, max_q, price in DEFAULT_SUPPLIER_TIERS:
            db.session.add(SupplierCostTier(category=cat, min_qty=min_q, max_qty=max_q, unit_price=price))
        db.session.commit()


def default_batch_key(d: date) -> str:
    """Maps a calendar date to one of 4 fixed monthly batches: 1-8, 9-16, 17-24, 25-end."""
    if not isinstance(d, date):
        d = local_today()
    if d.day <= 8:
        slot = 1
    elif d.day <= 16:
        slot = 2
    elif d.day <= 24:
        slot = 3
    else:
        slot = 4
    return f'{d.year:04d}-{d.month:02d}-C{slot}'


def parse_batch_key(batch_key: str):
    """Returns (year, month, slot) if valid, else None."""
    m = BATCH_KEY_RE.match((batch_key or '').strip())
    if not m:
        return None
    year, month, slot = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        return None
    return year, month, slot


def batch_date_range(batch_key: str):
    """Returns (start_day, end_day, month, year, slot) for display."""
    parsed = parse_batch_key(batch_key)
    if not parsed:
        return None
    year, month, slot = parsed
    last_day = calendar.monthrange(year, month)[1]
    ranges = {1: (1, 8), 2: (9, 16), 3: (17, 24), 4: (25, last_day)}
    d1, d2 = ranges[slot]
    return d1, d2, month, year, slot


def batch_label(batch_key: str, short: bool = False) -> str:
    info = batch_date_range(batch_key)
    if not info:
        return batch_key or 'Chưa phân cụm'
    d1, d2, month, year, slot = info
    if short:
        return f'Cụm {slot} ({d1:02d}–{d2:02d}/{month:02d})'
    return f'Cụm {slot} ({d1:02d}–{d2:02d}/{month:02d}/{year})'


def batch_week_tag(batch_key: str) -> str:
    """Compact spreadsheet week label matching '1-8/12', '9-16/12', '17-24/12', '25-31/12'."""
    info = batch_date_range(batch_key)
    if not info:
        return batch_key or ''
    d1, d2, month, _year, _slot = info
    return f'{d1}-{d2}/{month}'


def month_batches(year: int, month: int):
    """Returns list of dicts describing the 4 batches in a given month."""
    last_day = calendar.monthrange(year, month)[1]
    specs = [(1, 1, 8), (2, 9, 16), (3, 17, 24), (4, 25, last_day)]
    return [
        {
            'key': f'{year:04d}-{month:02d}-C{slot}',
            'slot': slot,
            'range_text': f'{d1:02d}–{d2:02d}/{month:02d}',
            'label': f'Cụm {slot} ({d1:02d}–{d2:02d}/{month:02d})',
            'full_label': f'Cụm {slot} ({d1:02d}–{d2:02d}/{month:02d}/{year})',
        }
        for slot, d1, d2 in specs
    ]


def adjacent_batch_options(year: int, month: int):
    """Returns previous month C4 + all 4 batches of current month + next month C1 for manual reassignment."""
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)
    opts = [month_batches(prev_y, prev_m)[-1]]
    opts.extend(month_batches(year, month))
    opts.append(month_batches(next_y, next_m)[0])
    return opts


def parse_year_month(raw: str):
    """Parses YYYY-MM or defaults to Vietnam today's (year, month)."""
    today = local_today()
    m = re.match(r'^(\d{4})-(\d{2})$', (raw or '').strip())
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 2000 <= y <= 2100 and 1 <= mo <= 12:
            return y, mo
    return today.year, today.month


def generate_order_id() -> str:
    stamp = vietnam_now().strftime('%y%m%d')
    return f'DH{stamp}-{uuid.uuid4().hex[:4].upper()}'


def infer_product_type(category_text: str) -> str:
    low = (category_text or '').lower()
    has_lanyard = ('dây' in low) or bool(re.search(r'\bday\b', low)) or ('lanyard' in low)
    has_pvc = any(k in low for k in ('pvc', 'thẻ nhựa', 'the nhua', 'thẻ pvc', 'the pvc'))
    has_holder = any(
        k in low
        for k in ('vỏ', 'vo dung', 'vo the', 'vo trong', 'bao thẻ', 'bao the', 'bao đựng', 'bao dung', 'holder', 'silicon', 'abs')
    )
    if has_pvc and not has_lanyard:
        return 'pvc'
    if has_holder and not has_lanyard:
        return 'holder'
    if has_lanyard:
        return 'lanyard'
    if has_pvc:
        return 'pvc'
    if has_holder:
        return 'holder'
    if any(k in low for k in ('phụ kiện', 'phu kien', 'yoyo', 'nút chặn', 'nut chan', 'móc', 'khóa')):
        return 'accessory'
    return 'lanyard'


def lookup_supplier_tier_price(category: str, total_qty: int) -> int:
    """Looks up wholesale supplier unit cost for (category, total_batch_qty)."""
    if total_qty <= 0 or category not in TIER_CATEGORIES:
        return 0
    ensure_default_supplier_tiers()
    tiers = SupplierCostTier.query.filter_by(category=category).order_by(SupplierCostTier.min_qty.asc()).all()
    if not tiers:
        return 0
    for t in tiers:
        if t.min_qty <= total_qty <= t.max_qty:
            return int(t.unit_price)
    if total_qty < tiers[0].min_qty:
        return int(tiers[0].unit_price)
    # Gap-safe fallback: pick the highest configured bracket whose min_qty <= total_qty
    matched = tiers[0]
    for t in tiers:
        if t.min_qty <= total_qty:
            matched = t
        else:
            break
    return int(matched.unit_price)


def recalculate_batch_costs(batch_key: str, include_manual: bool = False, only_category: str = None):
    """
    Recomputes weekly supplier unit cost for every non-cancelled order in `batch_key`
    based on the combined total quantity per single product_type in that batch
    (lanyard, pvc, holder calculated separately — never combined as combo/set).
    Orders marked `manual_cost_override=True` are preserved unless `include_manual=True`.
    When `only_category` is given, only orders of that product_type are updated.
    Returns dict {product_type: {'total_qty': int, 'tier_price': int, 'updated': int}}.
    """
    orders = CustomerOrder.query.filter_by(batch_key=batch_key).all()
    active_orders = [o for o in orders if o.order_status != 'Đã hủy']

    qty_by_type = {}
    for o in active_orders:
        qty_by_type[o.product_type] = qty_by_type.get(o.product_type, 0) + max(0, int(o.quantity or 0))

    summary = {}
    for ptype, total_qty in qty_by_type.items():
        tier_price = lookup_supplier_tier_price(ptype, total_qty)
        summary[ptype] = {'total_qty': total_qty, 'tier_price': tier_price, 'updated': 0}

    for o in active_orders:
        if only_category and o.product_type != only_category:
            continue
        info = summary.get(o.product_type)
        if not info or info['tier_price'] <= 0:
            continue
        if o.manual_cost_override and not include_manual:
            continue
        o.cost_unit_price = info['tier_price']
        o.cost_total = max(0, int(o.quantity or 0)) * info['tier_price'] + max(0, int(o.cost_extra or 0))
        if include_manual:
            o.manual_cost_override = False
        info['updated'] += 1

    return summary


def apply_manual_batch_rate(batch_key: str, product_type: str, unit_price: int, include_manual: bool = True) -> int:
    """Applies a manually negotiated supplier unit rate to all active orders of `product_type` in `batch_key`."""
    q = CustomerOrder.query.filter_by(batch_key=batch_key).filter(CustomerOrder.order_status != 'Đã hủy')
    if product_type and product_type != 'all':
        q = q.filter(CustomerOrder.product_type == product_type)
    orders = q.all()
    updated = 0
    for o in orders:
        if o.manual_cost_override and not include_manual:
            continue
        o.cost_unit_price = max(0, int(unit_price))
        o.cost_total = max(0, int(o.quantity or 0)) * o.cost_unit_price + max(0, int(o.cost_extra or 0))
        o.manual_cost_override = True
        updated += 1
    return updated


def batch_summary_metrics(orders):
    """Computes aggregated KPIs and per-product-type quantity/cost breakdown for a list of orders."""
    active = [o for o in orders if o.order_status != 'Đã hủy']
    total_orders = len(active)
    cancelled_orders = len(orders) - total_orders
    total_qty = sum(int(o.quantity or 0) for o in active)
    sell_total = sum(int(o.sell_total or 0) for o in active)
    cost_subtotal = sum(int(o.quantity or 0) * int(o.cost_unit_price or 0) for o in active)
    cost_extra_total = sum(int(o.cost_extra or 0) for o in active)
    cost_total = sum(int(o.cost_total or 0) for o in active)
    cost_unpaid = sum(int(o.cost_total or 0) for o in active if not o.supplier_paid)
    cost_paid = cost_total - cost_unpaid
    profit_total = sell_total - cost_total
    margin_pct = round((profit_total / sell_total) * 100, 1) if sell_total > 0 else 0.0

    by_type = {}
    for o in active:
        pt = o.product_type
        if pt not in by_type:
            by_type[pt] = {
                'type': pt,
                'label': product_type_label(pt),
                'count': 0,
                'qty': 0,
                'sell_total': 0,
                'cost_total': 0,
                'tier_price': 0,
            }
        entry = by_type[pt]
        entry['count'] += 1
        entry['qty'] += int(o.quantity or 0)
        entry['sell_total'] += int(o.sell_total or 0)
        entry['cost_total'] += int(o.cost_total or 0)

    distinct_batches = {o.batch_key for o in active if o.batch_key}
    is_single_batch = len(distinct_batches) == 1
    for pt, entry in by_type.items():
        entry['tier_price'] = lookup_supplier_tier_price(pt, entry['qty']) if is_single_batch else 0

    return {
        'total_orders': total_orders,
        'cancelled_orders': cancelled_orders,
        'total_qty': total_qty,
        'sell_total': sell_total,
        'cost_subtotal': cost_subtotal,
        'cost_extra_total': cost_extra_total,
        'cost_total': cost_total,
        'cost_unpaid': cost_unpaid,
        'cost_paid': cost_paid,
        'profit_total': profit_total,
        'margin_pct': margin_pct,
        'by_type': list(by_type.values()),
    }


def customer_order_summaries(phones):
    """Returns {phone: {'count', 'qty', 'sell_total', 'cost_total', 'latest_mockup'}} for customer list."""
    result = {p: {'count': 0, 'qty': 0, 'sell_total': 0, 'cost_total': 0, 'latest_mockup': ''} for p in phones}
    if not phones:
        return result
    rows = db.session.query(
        CustomerOrder.customer_phone,
        func.count(CustomerOrder.id),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.quantity), else_=0)), 0),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.sell_total), else_=0)), 0),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.cost_total), else_=0)), 0),
    ).filter(CustomerOrder.customer_phone.in_(phones)).group_by(CustomerOrder.customer_phone).all()
    for phone, cnt, qty, sell_t, cost_t in rows:
        if phone in result:
            result[phone].update(count=int(cnt or 0), qty=int(qty or 0), sell_total=int(sell_t or 0), cost_total=int(cost_t or 0))

    # Fetch latest mockup image per phone
    mockups = CustomerOrder.query.filter(
        CustomerOrder.customer_phone.in_(phones),
        CustomerOrder.mockup_image.isnot(None),
        CustomerOrder.mockup_image != '',
    ).order_by(CustomerOrder.order_date.desc(), CustomerOrder.created_at.desc()).all()
    for m in mockups:
        if m.customer_phone in result and not result[m.customer_phone]['latest_mockup']:
            result[m.customer_phone]['latest_mockup'] = m.mockup_url
    return result


def current_batch_overview():
    """Returns live stats for the current Vietnam date's weekly batch (used on Dashboard)."""
    today = local_today()
    bkey = default_batch_key(today)
    orders = CustomerOrder.query.filter_by(batch_key=bkey).all()
    metrics = batch_summary_metrics(orders)
    metrics['batch_key'] = bkey
    metrics['batch_label'] = batch_label(bkey)
    metrics['year_month'] = f'{today.year:04d}-{today.month:02d}'
    metrics['total_all_orders'] = CustomerOrder.query.filter(CustomerOrder.order_status != 'Đã hủy').count()
    return metrics


def get_grouped_supplier_tiers():
    """Returns dict {category: [SupplierCostTier, ...]} for UI editor."""
    ensure_default_supplier_tiers()
    grouped = {cat: [] for cat in TIER_CATEGORIES}
    for t in SupplierCostTier.query.order_by(SupplierCostTier.category.asc(), SupplierCostTier.min_qty.asc()).all():
        if t.category in grouped:
            grouped[t.category].append(t)
    return grouped


def available_order_months(selected_ym: str):
    """Returns sorted list of monthly archive pages containing orders, always including current & selected month."""
    today = local_today()
    current_ym = f'{today.year:04d}-{today.month:02d}'

    rows = db.session.query(
        func.substr(CustomerOrder.batch_key, 1, 7).label('ym'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', 1), else_=0)), 0).label('cnt'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.quantity), else_=0)), 0).label('qty'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.cost_total), else_=0)), 0).label('cost'),
    ).group_by(func.substr(CustomerOrder.batch_key, 1, 7)).all()

    by_ym = {}
    for ym, cnt, qty, cost in rows:
        if ym and re.match(r'^\d{4}-\d{2}$', ym):
            by_ym[ym] = {'ym': ym, 'count': int(cnt or 0), 'qty': int(qty or 0), 'cost': int(cost or 0)}

    for must_have in (current_ym, selected_ym):
        if must_have and re.match(r'^\d{4}-\d{2}$', must_have) and must_have not in by_ym:
            by_ym[must_have] = {'ym': must_have, 'count': 0, 'qty': 0, 'cost': 0}

    result = []
    for ym in sorted(by_ym.keys(), reverse=True):
        y, mo = ym.split('-')
        item = by_ym[ym]
        item['label'] = f'Tháng {int(mo):02d}/{y}'
        item['is_current'] = (ym == current_ym)
        result.append(item)
    return result


def _pct_delta(cur: int, prev: int):
    if prev == 0:
        return None if cur == 0 else 100.0
    return round(((cur - prev) / abs(prev)) * 100.0, 1)


def _shift_year_month(year: int, month: int, delta_months: int):
    idx = (year * 12 + (month - 1)) + delta_months
    return idx // 12, (idx % 12) + 1


DONUT_PALETTE = {
    'lanyard': '#14533C',
    'holder': '#0EA5E9',
    'combo': '#F59E0B',
    'pvc': '#8B5CF6',
    'accessory': '#EC4899',
    'other': '#64748B',
}


def monthly_supplier_dashboard_data(year: int, month: int):
    """Builds executive monthly analytics payload for the visual supplier dashboard."""
    ym_str = f'{year:04d}-{month:02d}'
    last_day = calendar.monthrange(year, month)[1]
    prev_y, prev_m = _shift_year_month(year, month, -1)
    prev_ym = f'{prev_y:04d}-{prev_m:02d}'

    batches = month_batches(year, month)
    month_orders = CustomerOrder.query.filter(
        CustomerOrder.batch_key.like(f'{ym_str}-C%'),
        CustomerOrder.order_status != 'Đã hủy',
    ).order_by(CustomerOrder.batch_key.asc(), CustomerOrder.order_date.asc(), CustomerOrder.id.asc()).all()

    prev_orders = CustomerOrder.query.filter(
        CustomerOrder.batch_key.like(f'{prev_ym}-C%'),
        CustomerOrder.order_status != 'Đã hủy',
    ).all()

    cur_m = batch_summary_metrics(month_orders)
    prev_m_stats = batch_summary_metrics(prev_orders)
    unpaid_orders = sum(1 for o in month_orders if not o.supplier_paid)
    vat_orders = sum(1 for o in month_orders if (o.vat_status or '').strip())

    # 4-cluster breakdown for sparklines + combo chart + heatmap
    combo_clusters = []
    spark_cost, spark_sell, spark_profit, spark_unpaid = [], [], [], []
    heat_map = {}  # product_type -> {1: {cost, qty}, 2: ..., 3: ..., 4: ...}
    for b in batches:
        slot = b['slot']
        b_orders = [o for o in month_orders if o.batch_key == b['key']]
        b_cost = sum(int(o.cost_total or 0) for o in b_orders)
        b_sell = sum(int(o.sell_total or 0) for o in b_orders)
        b_profit = b_sell - b_cost
        b_unpaid = sum(int(o.cost_total or 0) for o in b_orders if not o.supplier_paid)
        b_qty = sum(int(o.quantity or 0) for o in b_orders)
        combo_clusters.append({
            'key': b['key'],
            'slot': slot,
            'label': f'Cụm {slot}',
            'short_range': f'{b["range_text"]}',
            'week_tag': batch_week_tag(b['key']),
            'cost': b_cost,
            'sell': b_sell,
            'profit': b_profit,
            'unpaid': b_unpaid,
            'qty': b_qty,
            'orders': len(b_orders),
        })
        spark_cost.append(b_cost)
        spark_sell.append(b_sell)
        spark_profit.append(b_profit)
        spark_unpaid.append(b_unpaid)

        for o in b_orders:
            pt = o.product_type if o.product_type in PRODUCT_TYPES else 'other'
            if pt not in heat_map:
                heat_map[pt] = {s: {'cost': 0, 'qty': 0} for s in (1, 2, 3, 4)}
            heat_map[pt][slot]['cost'] += int(o.cost_total or 0)
            heat_map[pt][slot]['qty'] += int(o.quantity or 0)

    # Last 6 months combo series (ending at selected year/month)
    six_yms = []
    for offset in range(-5, 1):
        sy, sm = _shift_year_month(year, month, offset)
        six_yms.append((sy, sm, f'{sy:04d}-{sm:02d}', f'Tháng {sm:02d}/{sy}'))
    spans_multiple_years = len({x[0] for x in six_yms}) > 1
    six_ym_keys = [x[2] for x in six_yms]

    # Full 12 months of selected year for "Cả năm YYYY" chart mode
    year_ym_keys = [f'{year:04d}-{m:02d}' for m in range(1, 13)]
    all_query_yms = sorted(set(six_ym_keys) | set(year_ym_keys))

    agg_rows = db.session.query(
        func.substr(CustomerOrder.batch_key, 1, 7).label('ym'),
        func.count(CustomerOrder.id).label('cnt'),
        func.coalesce(func.sum(CustomerOrder.quantity), 0).label('qty'),
        func.coalesce(func.sum(CustomerOrder.cost_total), 0).label('cost'),
        func.coalesce(func.sum(CustomerOrder.sell_total), 0).label('sell'),
    ).filter(
        CustomerOrder.order_status != 'Đã hủy',
        func.substr(CustomerOrder.batch_key, 1, 7).in_(all_query_yms),
    ).group_by(func.substr(CustomerOrder.batch_key, 1, 7)).all()
    agg_by_ym = {
        r.ym: {'orders': int(r.cnt or 0), 'qty': int(r.qty or 0), 'cost': int(r.cost or 0), 'sell': int(r.sell or 0)}
        for r in agg_rows
    }
    combo_months = []
    for sy, sm, ym_k, full_lbl in six_yms:
        st = agg_by_ym.get(ym_k, {'orders': 0, 'qty': 0, 'cost': 0, 'sell': 0})
        short_lbl = f'T{sm:02d}/{str(sy)[-2:]}' if spans_multiple_years else f'T{sm:02d}'
        combo_months.append({
            'ym': ym_k,
            'label': short_lbl,
            'short_range': full_lbl,
            'cost': st['cost'],
            'sell': st['sell'],
            'profit': st['sell'] - st['cost'],
            'qty': st['qty'],
            'orders': st['orders'],
            'is_selected': (ym_k == ym_str),
        })

    combo_year = []
    for m_idx in range(1, 13):
        ym_k = f'{year:04d}-{m_idx:02d}'
        st = agg_by_ym.get(ym_k, {'orders': 0, 'qty': 0, 'cost': 0, 'sell': 0})
        combo_year.append({
            'ym': ym_k,
            'label': f'T{m_idx}',
            'short_range': f'Tháng {m_idx:02d}/{year}',
            'cost': st['cost'],
            'sell': st['sell'],
            'profit': st['sell'] - st['cost'],
            'qty': st['qty'],
            'orders': st['orders'],
            'is_selected': (ym_k == ym_str),
        })

    # Donut breakdown by product type (sorted by cost desc)
    total_cost_for_pct = sum(item['cost_total'] for item in cur_m['by_type'])
    donut_categories = []
    for item in sorted(cur_m['by_type'], key=lambda x: x['cost_total'], reverse=True):
        pct = round((item['cost_total'] / total_cost_for_pct) * 100, 1) if total_cost_for_pct > 0 else 0.0
        donut_categories.append({
            'type': item['type'],
            'label': item['label'],
            'cost': item['cost_total'],
            'qty': item['qty'],
            'orders': item['count'],
            'pct': pct,
            'color': DONUT_PALETTE.get(item['type'], '#64748B'),
        })

    # Heatmap rows: active product types ordered by total monthly cost desc
    active_pts = sorted(
        heat_map.keys(),
        key=lambda pt: sum(heat_map[pt][s]['cost'] for s in (1, 2, 3, 4)),
        reverse=True,
    )
    if not active_pts:
        active_pts = ['lanyard', 'pvc', 'holder']
        for pt in active_pts:
            heat_map[pt] = {s: {'cost': 0, 'qty': 0} for s in (1, 2, 3, 4)}

    max_cell_cost = max(
        (heat_map[pt][s]['cost'] for pt in active_pts for s in (1, 2, 3, 4)),
        default=0,
    )
    heatmap_rows = []
    for pt in active_pts:
        cells = []
        row_cost = 0
        row_qty = 0
        for s in (1, 2, 3, 4):
            c_cost = heat_map[pt][s]['cost']
            c_qty = heat_map[pt][s]['qty']
            row_cost += c_cost
            row_qty += c_qty
            intensity = round(c_cost / max_cell_cost, 3) if max_cell_cost > 0 and c_cost > 0 else 0.0
            cells.append({'slot': s, 'cost': c_cost, 'qty': c_qty, 'intensity': intensity})
        heatmap_rows.append({
            'type': pt,
            'label': product_type_label(pt),
            'cells': cells,
            'total_cost': row_cost,
            'total_qty': row_qty,
        })

    # Top 5 highest-cost items in this month
    top_sorted = sorted(month_orders, key=lambda o: (int(o.cost_total or 0), int(o.quantity or 0)), reverse=True)[:5]
    top_max = max((int(o.cost_total or 0) for o in top_sorted), default=0)
    top_items = []
    for o in top_sorted:
        ct = int(o.cost_total or 0)
        top_items.append({
            'id': o.id,
            'label': o.display_label,
            'customer_name': o.customer_name,
            'customer_phone': o.customer_phone,
            'qty': int(o.quantity or 0),
            'cost_total': ct,
            'week_tag': batch_week_tag(o.batch_key),
            'pct_of_max': round((ct / top_max) * 100, 1) if top_max > 0 else 0.0,
        })

    return {
        'year': year,
        'month': month,
        'year_month': ym_str,
        'month_label': f'Tháng {month:02d}/{year}',
        'date_range_text': f'01/{month:02d}/{year} – {last_day:02d}/{month:02d}/{year}',
        'prev_label': f'T{prev_m:02d}/{prev_y}',
        'kpi': {
            'cost_total': cur_m['cost_total'],
            'cost_subtotal': cur_m['cost_subtotal'],
            'cost_extra_total': cur_m['cost_extra_total'],
            'sell_total': cur_m['sell_total'],
            'profit_total': cur_m['profit_total'],
            'margin_pct': cur_m['margin_pct'],
            'cost_unpaid': cur_m['cost_unpaid'],
            'cost_paid': cur_m['cost_paid'],
            'total_orders': cur_m['total_orders'],
            'total_qty': cur_m['total_qty'],
            'unpaid_orders': unpaid_orders,
            'vat_orders': vat_orders,
            'deltas': {
                'cost_pct': _pct_delta(cur_m['cost_total'], prev_m_stats['cost_total']),
                'sell_pct': _pct_delta(cur_m['sell_total'], prev_m_stats['sell_total']),
                'profit_pct': _pct_delta(cur_m['profit_total'], prev_m_stats['profit_total']),
                'unpaid_pct': _pct_delta(cur_m['cost_unpaid'], prev_m_stats['cost_unpaid']),
            },
            'sparklines': {
                'cost': spark_cost,
                'sell': spark_sell,
                'profit': spark_profit,
                'unpaid': spark_unpaid,
            },
        },
        'combo_clusters': combo_clusters,
        'combo_months': combo_months,
        'combo_year': combo_year,
        'donut_categories': donut_categories,
        'heatmap': {
            'columns': [
                {'slot': b['slot'], 'key': b['key'], 'label': f'C{b["slot"]}', 'week_tag': batch_week_tag(b['key'])}
                for b in batches
            ],
            'rows': heatmap_rows,
            'max_cell_cost': max_cell_cost,
        },
        'top_items': top_items,
    }


def yearly_archive_navigation(selected_year: int, selected_month: int):
    """Builds unified Year -> 12-Month navigator data plus annual summary for any year."""
    today = local_today()
    current_ym = f'{today.year:04d}-{today.month:02d}'

    rows = db.session.query(
        func.substr(CustomerOrder.batch_key, 1, 7).label('ym'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', 1), else_=0)), 0).label('cnt'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.quantity), else_=0)), 0).label('qty'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.cost_total), else_=0)), 0).label('cost'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.sell_total), else_=0)), 0).label('sell'),
        func.coalesce(func.sum(case((CustomerOrder.order_status != 'Đã hủy', CustomerOrder.cost_extra), else_=0)), 0).label('extra'),
    ).group_by(func.substr(CustomerOrder.batch_key, 1, 7)).all()

    by_ym = {}
    years_map = {}
    for ym, cnt, qty, cost, sell, extra in rows:
        if not ym or not re.match(r'^\d{4}-\d{2}$', ym):
            continue
        y_int = int(ym[:4])
        entry = {
            'count': int(cnt or 0),
            'qty': int(qty or 0),
            'cost': int(cost or 0),
            'sell': int(sell or 0),
            'extra': int(extra or 0),
            'profit': int(sell or 0) - int(cost or 0),
        }
        by_ym[ym] = entry
        if y_int not in years_map:
            years_map[y_int] = {'count': 0, 'qty': 0, 'cost': 0, 'sell': 0, 'extra': 0, 'profit': 0, 'active_months': 0}
        ym_agg = years_map[y_int]
        ym_agg['count'] += entry['count']
        ym_agg['qty'] += entry['qty']
        ym_agg['cost'] += entry['cost']
        ym_agg['sell'] += entry['sell']
        ym_agg['extra'] += entry['extra']
        ym_agg['profit'] += entry['profit']
        if entry['count'] > 0:
            ym_agg['active_months'] += 1

    for must_y in (today.year, selected_year):
        if must_y not in years_map:
            years_map[must_y] = {'count': 0, 'qty': 0, 'cost': 0, 'sell': 0, 'extra': 0, 'profit': 0, 'active_months': 0}

    years_list = []
    for y_int in sorted(years_map.keys(), reverse=True):
        st = years_map[y_int]
        years_list.append({
            'year': y_int,
            'count': st['count'],
            'qty': st['qty'],
            'cost': st['cost'],
            'sell': st['sell'],
            'profit': st['profit'],
            'active_months': st['active_months'],
            'is_current': (y_int == today.year),
            'is_selected': (y_int == selected_year),
        })

    months_12 = []
    for m_idx in range(1, 13):
        ym_k = f'{selected_year:04d}-{m_idx:02d}'
        st = by_ym.get(ym_k, {'count': 0, 'qty': 0, 'cost': 0, 'sell': 0, 'extra': 0, 'profit': 0})
        months_12.append({
            'month': m_idx,
            'ym': ym_k,
            'short_label': f'Thg {m_idx}',
            'full_label': f'Tháng {m_idx:02d}/{selected_year}',
            'count': st['count'],
            'qty': st['qty'],
            'cost': st['cost'],
            'sell': st['sell'],
            'extra': st['extra'],
            'profit': st['profit'],
            'has_data': st['count'] > 0,
            'is_current': (ym_k == current_ym),
            'is_selected': (m_idx == selected_month),
        })

    sel_yr_stats = years_map[selected_year]
    return {
        'selected_year': selected_year,
        'selected_month': selected_month,
        'prev_year': max(2000, selected_year - 1),
        'next_year': min(2100, selected_year + 1),
        'current_ym': current_ym,
        'current_label': f'Tháng {today.month:02d}/{today.year}',
        'is_viewing_current': (selected_year == today.year and selected_month == today.month),
        'years': years_list,
        'months_12': months_12,
        'year_summary': {
            'year': selected_year,
            'count': sel_yr_stats['count'],
            'qty': sel_yr_stats['qty'],
            'cost': sel_yr_stats['cost'],
            'sell': sel_yr_stats['sell'],
            'extra': sel_yr_stats['extra'],
            'profit': sel_yr_stats['profit'],
            'active_months': sel_yr_stats['active_months'],
        },
    }


def latest_active_month_in_year(year: int) -> int:
    """When switching to another year pill, lands on the latest month that has orders (or current/Jan)."""
    today = local_today()
    row = db.session.query(
        func.max(func.substr(CustomerOrder.batch_key, 1, 7))
    ).filter(
        CustomerOrder.batch_key.like(f'{year:04d}-%'),
        CustomerOrder.order_status != 'Đã hủy',
    ).scalar()
    if row and re.match(r'^\d{4}-\d{2}$', row):
        return int(row[5:7])
    if year == today.year:
        return today.month
    return 1
