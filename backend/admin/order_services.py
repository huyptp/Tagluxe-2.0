"""Order management & weekly batch supplier costing engine (1-8, 9-16, 17-24, 25-end of month)."""
import calendar
import json
import re
import unicodedata
import uuid
from datetime import date
from flask import has_app_context
from sqlalchemy import func, case
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from backend.database import db
from backend.models import Accessory, CustomerOrder, PriceTier, SiteSetting, SupplierCostTier
from backend.admin.workspace_services import local_today
from backend.time_utils import vietnam_now

SUPPLIER_TYPES_SETTING_KEY = 'supplier_product_types'
SUPPLIER_ACCESSORIES_SETTING_KEY = 'supplier_accessory_costs'
DEFAULT_SUPPLIER_ACCESSORY_COSTS = {
    'breakaway': 1000,
    'quick_release': 1000,
    'stopper': 1000,
    'adjuster': 1000,
    'black_hook': 1000,
    'm_c_nh_a_1819e1': 0,
}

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

BUILTIN_TIER_ITEMS = (
    {'key': 'lanyard', 'label': 'Dây đeo thẻ', 'short': 'Dây đeo', 'color': '#14533C', 'tiered': True, 'builtin': True},
    {'key': 'pvc', 'label': 'Thẻ nhựa PVC', 'short': 'Thẻ nhựa', 'color': '#7C3AED', 'tiered': True, 'builtin': True},
    {'key': 'holder', 'label': 'Vỏ đựng thẻ', 'short': 'Vỏ thẻ', 'color': '#0284C7', 'tiered': True, 'builtin': True},
)

BUILTIN_MANUAL_ITEMS = (
    {'key': 'accessory', 'label': 'Phụ kiện rời', 'short': 'Phụ kiện', 'color': '#DB2777', 'tiered': False, 'builtin': True},
    {'key': 'other', 'label': 'Sản phẩm khác', 'short': 'Khác', 'color': '#64748B', 'tiered': False, 'builtin': True},
)

STARTER_CUSTOM_TYPES = (
    {'key': 'lanyard_plain', 'label': 'Dây đeo trơn', 'short': 'Dây trơn', 'color': '#0D9488'},
    {'key': 'holder_plain', 'label': 'Vỏ thẻ trơn', 'short': 'Vỏ trơn', 'color': '#2563EB'},
)

CUSTOM_COLOR_PALETTE = (
    '#0D9488', '#2563EB', '#D97706', '#059669',
    '#DC2626', '#4F46E5', '#C026D3', '#0891B2',
)

LEGACY_PRODUCT_TYPES = {
    'combo': 'Bộ cũ (tách lẻ)',
}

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

STARTER_CUSTOM_TIERS = {
    'lanyard_plain': [
        (1, 50, 5000),
        (51, 200, 4000),
        (201, 9999999, 3500),
    ],
    'holder_plain': [
        (1, 50, 4000),
        (51, 200, 3000),
        (201, 9999999, 2500),
    ],
}

BATCH_KEY_RE = re.compile(r'^(\d{4})-(\d{2})-C([1-4])$')
HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
RESERVED_CATEGORY_KEYS = {'all', 'combo', 'lanyard', 'pvc', 'holder', 'accessory', 'other'}


def _strip_accents(text: str) -> str:
    s = (text or '').replace('đ', 'd').replace('Đ', 'D')
    return ''.join(ch for ch in unicodedata.normalize('NFD', s) if unicodedata.category(ch) != 'Mn')


def _slugify_category_key(name: str, existing_keys: set) -> str:
    base = re.sub(r'[^a-z0-9]+', '_', _strip_accents(name).lower()).strip('_')
    if not base or base[0].isdigit() or base in RESERVED_CATEGORY_KEYS:
        base = f'sp_{base or "moi"}'
    base = base[:30].rstrip('_') or 'sp_moi'
    candidate = base
    n = 2
    while candidate in existing_keys or candidate in RESERVED_CATEGORY_KEYS:
        suffix = f'_{n}'
        candidate = f'{base[:32 - len(suffix)]}{suffix}'
        n += 1
    return candidate


def _load_supplier_types_setting(seed_if_missing: bool = True) -> dict:
    if not has_app_context():
        return {'custom_items': [dict(item) for item in STARTER_CUSTOM_TYPES], 'archived': {}}
    try:
        row = db.session.get(SiteSetting, SUPPLIER_TYPES_SETTING_KEY)
    except SQLAlchemyError:
        return {'custom_items': [dict(item) for item in STARTER_CUSTOM_TYPES], 'archived': {}}

    if row is None:
        initial = {'custom_items': [dict(item) for item in STARTER_CUSTOM_TYPES], 'archived': {}}
        if not seed_if_missing:
            return initial
        try:
            db.session.add(SiteSetting(
                key=SUPPLIER_TYPES_SETTING_KEY,
                value_json=json.dumps(initial, ensure_ascii=False),
            ))
            for cat_key, tiers in STARTER_CUSTOM_TIERS.items():
                if SupplierCostTier.query.filter_by(category=cat_key).count() == 0:
                    for mn, mx, pr in tiers:
                        db.session.add(SupplierCostTier(category=cat_key, min_qty=mn, max_qty=mx, unit_price=pr))
            db.session.commit()
            return initial
        except IntegrityError:
            db.session.rollback()
            row = db.session.get(SiteSetting, SUPPLIER_TYPES_SETTING_KEY)
        except SQLAlchemyError:
            db.session.rollback()
            return initial

    try:
        data = json.loads(row.value_json or '{}') if row else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    raw_items = data.get('custom_items')
    clean_items = []
    seen = set(RESERVED_CATEGORY_KEYS)
    if isinstance(raw_items, list):
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                continue
            key = str(it.get('key') or '').strip()[:36]
            label = str(it.get('label') or '').strip()[:60]
            if not key or not label or key in seen or not re.match(r'^[a-z0-9_]+$', key):
                continue
            seen.add(key)
            short = str(it.get('short') or label).strip()[:24] or label[:24]
            color = str(it.get('color') or '').strip()
            if not HEX_COLOR_RE.match(color):
                color = CUSTOM_COLOR_PALETTE[idx % len(CUSTOM_COLOR_PALETTE)]
            try:
                sell_price = max(0, int(it.get('sell_price') or 0))
            except (TypeError, ValueError):
                sell_price = 0
            clean_items.append({'key': key, 'label': label, 'short': short, 'color': color, 'sell_price': sell_price})
    archived = data.get('archived') if isinstance(data.get('archived'), dict) else {}
    return {'custom_items': clean_items, 'archived': archived}


def _save_supplier_types_setting(data: dict) -> None:
    row = db.session.get(SiteSetting, SUPPLIER_TYPES_SETTING_KEY)
    if row is None:
        row = SiteSetting(key=SUPPLIER_TYPES_SETTING_KEY)
        db.session.add(row)
    row.value_json = json.dumps(data, ensure_ascii=False)


def get_supplier_product_catalog():
    """Returns ordered list of all active supplier product types (built-in tiered + custom tiered + manual-only)."""
    cfg = _load_supplier_types_setting(seed_if_missing=True)
    catalog = [dict(item) for item in BUILTIN_TIER_ITEMS]
    for it in cfg['custom_items']:
        catalog.append({
            'key': it['key'],
            'label': it['label'],
            'short': it['short'],
            'color': it['color'],
            'sell_price': int(it.get('sell_price') or 0),
            'tiered': True,
            'builtin': False,
        })
    catalog.extend(dict(item) for item in BUILTIN_MANUAL_ITEMS)
    return catalog


def get_custom_category_sell_prices() -> dict:
    """Returns {category_key: default_sell_price} for custom categories that have a configured default retail price."""
    cfg = _load_supplier_types_setting(seed_if_missing=True)
    return {
        it['key']: max(0, int(it.get('sell_price') or 0))
        for it in cfg['custom_items']
        if int(it.get('sell_price') or 0) > 0
    }


def update_custom_category_sell_price(category_key: str, sell_price: int) -> bool:
    """Updates optional default retail sell_price for a custom category."""
    key = (category_key or '').strip()
    if not key or key in RESERVED_CATEGORY_KEYS:
        return False
    cfg = _load_supplier_types_setting(seed_if_missing=True)
    changed = False
    for it in cfg['custom_items']:
        if it['key'] == key:
            it['sell_price'] = max(0, int(sell_price or 0))
            changed = True
            break
    if changed:
        _save_supplier_types_setting(cfg)
    return changed


def get_product_types() -> dict:
    return {item['key']: item['label'] for item in get_supplier_product_catalog()}


def get_product_type_short() -> dict:
    return {item['key']: item['short'] for item in get_supplier_product_catalog()}


def get_product_type_colors() -> dict:
    colors = {item['key']: item['color'] for item in get_supplier_product_catalog()}
    colors.setdefault('combo', '#F59E0B')
    return colors


def get_tier_categories() -> tuple:
    return tuple(item['key'] for item in get_supplier_product_catalog() if item['tiered'])


def get_custom_category_keys() -> set:
    return {item['key'] for item in get_supplier_product_catalog() if not item['builtin']}


def product_type_label(ptype: str, short: bool = False) -> str:
    catalog = get_supplier_product_catalog()
    for item in catalog:
        if item['key'] == ptype:
            return item['short'] if short else item['label']
    cfg = _load_supplier_types_setting(seed_if_missing=False)
    arch = cfg.get('archived', {}).get(ptype)
    if isinstance(arch, dict):
        return (arch.get('short') or arch.get('label') or ptype) if short else (arch.get('label') or ptype)
    if ptype in LEGACY_PRODUCT_TYPES:
        return LEGACY_PRODUCT_TYPES[ptype]
    return ptype or ('Khác' if short else 'Sản phẩm khác')


def create_custom_supplier_category(
    name: str, short_label: str = '', default_price: int = 0, color: str = '', default_sell_price: int = 0
) -> dict:
    """Adds a new tiered supplier product category to SiteSetting and seeds its initial SupplierCostTier."""
    clean_name = re.sub(r'\s+', ' ', (name or '').strip())[:60]
    if len(clean_name) < 2:
        raise ValueError('Vui lòng nhập tên loại sản phẩm từ 2 ký tự trở lên.')
    clean_short = re.sub(r'\s+', ' ', (short_label or '').strip())[:24] or clean_name[:20]

    cfg = _load_supplier_types_setting(seed_if_missing=True)
    existing_keys = {item['key'] for item in get_supplier_product_catalog()}
    # Block duplicate Vietnamese display name
    norm_new = _strip_accents(clean_name).lower()
    for item in get_supplier_product_catalog():
        if _strip_accents(item['label']).lower() == norm_new:
            raise ValueError(f'Loại sản phẩm "{item["label"]}" đã tồn tại trong bảng giá.')

    key = _slugify_category_key(clean_name, existing_keys)
    clean_color = (color or '').strip()
    if not HEX_COLOR_RE.match(clean_color):
        used_colors = {item['color'].upper() for item in get_supplier_product_catalog()}
        clean_color = next(
            (c for c in CUSTOM_COLOR_PALETTE if c.upper() not in used_colors),
            CUSTOM_COLOR_PALETTE[len(cfg['custom_items']) % len(CUSTOM_COLOR_PALETTE)],
        )

    sell_val = max(0, int(default_sell_price or 0))
    entry = {'key': key, 'label': clean_name, 'short': clean_short, 'color': clean_color, 'sell_price': sell_val}
    cfg['custom_items'].append(entry)
    cfg['archived'].pop(key, None)
    _save_supplier_types_setting(cfg)

    price_val = max(0, int(default_price or 0))
    SupplierCostTier.query.filter_by(category=key).delete(synchronize_session=False)
    db.session.add(SupplierCostTier(category=key, min_qty=1, max_qty=9999999, unit_price=price_val))
    return entry


def delete_custom_supplier_category(category_key: str) -> dict:
    """Removes a custom tiered category from active catalog & tiers while archiving its label for historical orders."""
    key = (category_key or '').strip()
    if not key or key in RESERVED_CATEGORY_KEYS:
        raise ValueError('Không thể xóa nhóm sản phẩm mặc định của hệ thống.')
    cfg = _load_supplier_types_setting(seed_if_missing=True)
    removed = None
    remaining = []
    for it in cfg['custom_items']:
        if it['key'] == key:
            removed = it
        else:
            remaining.append(it)
    if not removed:
        raise ValueError('Không tìm thấy loại sản phẩm tùy chỉnh cần xóa.')
    cfg['custom_items'] = remaining
    cfg['archived'][key] = {'label': removed['label'], 'short': removed['short']}
    _save_supplier_types_setting(cfg)
    SupplierCostTier.query.filter_by(category=key).delete(synchronize_session=False)
    return removed


def is_lanyard_product_type(ptype: str, label: str = '') -> bool:
    """Returns True if `ptype` represents a lanyard item that can carry lanyard accessories."""
    key = (ptype or '').strip().lower()
    if not key:
        return False
    if key in ('lanyard', 'lanyard_plain') or key.startswith('lanyard'):
        return True
    if key in ('pvc', 'holder', 'holder_plain', 'accessory', 'other', 'combo'):
        return False
    lbl = label or product_type_label(key)
    norm = _strip_accents((lbl or '').lower())
    return bool(re.search(r'\bday\b', norm)) or ('lanyard' in norm) or ('lanyard' in key)


def get_lanyard_product_types() -> set:
    return {
        item['key']
        for item in get_supplier_product_catalog()
        if is_lanyard_product_type(item['key'], item['label'])
    }


def _short_accessory_name(name: str) -> str:
    clean = re.sub(r'\s+', ' ', (name or '').strip())
    short_map = {
        'khoa an toan sau gay': 'Khóa an toàn',
        'khoa phu thao roi nhanh': 'Khóa phụ',
        'cuc that thu do dai day': 'Cục thắt dây',
        'cuc that do dai day': 'Cục thắt dây',
        'tang do tang giam do dai': 'Tăng đơ',
        'moc kim loai den mo': 'Móc đen mờ',
        'moc khoa mau den': 'Móc đen mờ',
        'moc nhua': 'Móc nhựa',
    }
    norm = _strip_accents(clean.lower())
    if norm in short_map:
        return short_map[norm]
    return clean[:20] + ('…' if len(clean) > 20 else '')


def _load_supplier_accessories_setting() -> dict:
    default_cfg = {'costs': dict(DEFAULT_SUPPLIER_ACCESSORY_COSTS), 'custom': [], 'archived': {}}
    if not has_app_context():
        return default_cfg
    try:
        row = db.session.get(SiteSetting, SUPPLIER_ACCESSORIES_SETTING_KEY)
    except SQLAlchemyError:
        return default_cfg
    if row is None:
        return default_cfg
    try:
        data = json.loads(row.value_json or '{}')
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    costs = {}
    if isinstance(data.get('costs'), dict):
        for k, v in data['costs'].items():
            try:
                costs[str(k).strip()] = max(0, int(v))
            except (TypeError, ValueError):
                pass
    custom = []
    seen = set()
    if isinstance(data.get('custom'), list):
        for it in data['custom']:
            if not isinstance(it, dict):
                continue
            aid = str(it.get('id') or '').strip()[:40]
            name = re.sub(r'\s+', ' ', str(it.get('name') or '').strip())[:80]
            if not aid or not name or aid in seen or not re.match(r'^[a-z0-9_]+$', aid):
                continue
            seen.add(aid)
            try:
                sp = max(0, int(it.get('supplier_price') or 0))
            except (TypeError, ValueError):
                sp = 0
            try:
                wp = max(0, int(it.get('web_price') or 0))
            except (TypeError, ValueError):
                wp = 0
            custom.append({'id': aid, 'name': name, 'supplier_price': sp, 'web_price': wp})
    archived = data.get('archived') if isinstance(data.get('archived'), dict) else {}
    return {'costs': costs, 'custom': custom, 'archived': archived}


def _save_supplier_accessories_setting(data: dict) -> None:
    row = db.session.get(SiteSetting, SUPPLIER_ACCESSORIES_SETTING_KEY)
    if row is None:
        row = SiteSetting(key=SUPPLIER_ACCESSORIES_SETTING_KEY)
        db.session.add(row)
    row.value_json = json.dumps(data, ensure_ascii=False)


def get_lanyard_accessory_catalog() -> list:
    """
    Returns unified list of lanyard accessories merging:
      1. Live web lanyard accessories from `accessories` table (category='lanyard_acc') + their configured factory cost
      2. Optional custom lanyard accessories defined in SiteSetting('supplier_accessory_costs')
    Each item: {'id', 'name', 'short', 'supplier_price', 'web_price', 'source': 'web'|'custom', 'visible': bool}
    """
    cfg = _load_supplier_accessories_setting()
    costs_map = cfg['costs']
    items = []
    seen_ids = set()

    if has_app_context():
        try:
            web_rows = Accessory.query.filter_by(category='lanyard_acc').order_by(
                Accessory.sort_order.asc(), Accessory.id.asc()
            ).all()
        except SQLAlchemyError:
            web_rows = []
    else:
        web_rows = []

    for a in web_rows:
        web_p = max(0, int(a.price or 0))
        if a.id in costs_map:
            sup_p = costs_map[a.id]
        elif a.id in DEFAULT_SUPPLIER_ACCESSORY_COSTS:
            sup_p = DEFAULT_SUPPLIER_ACCESSORY_COSTS[a.id]
        else:
            sup_p = 1000 if web_p > 0 else 0
        seen_ids.add(a.id)
        items.append({
            'id': a.id,
            'name': a.name,
            'short': _short_accessory_name(a.name),
            'supplier_price': int(sup_p),
            'web_price': web_p,
            'source': 'web',
            'visible': bool(a.visible),
        })

    for it in cfg['custom']:
        if it['id'] in seen_ids:
            continue
        seen_ids.add(it['id'])
        sup_p = costs_map.get(it['id'], it['supplier_price'])
        items.append({
            'id': it['id'],
            'name': it['name'],
            'short': _short_accessory_name(it['name']),
            'supplier_price': int(sup_p),
            'web_price': int(it['web_price']),
            'source': 'custom',
            'visible': True,
        })

    return items


def resolve_order_accessories(raw_items, product_type: str = 'lanyard'):
    """
    Resolves submitted accessory IDs or Vietnamese labels against the live catalog.
    Returns (selected_ids: list[str], total_supplier_unit: int, total_web_unit: int, selected_names: list[str]).
    Non-lanyard product types always return empty accessories and 0 surcharges.
    """
    if not is_lanyard_product_type(product_type):
        return [], 0, 0, []
    if not raw_items:
        return [], 0, 0, []
    if isinstance(raw_items, str):
        raw_str = raw_items.strip()
        if raw_str.startswith('['):
            try:
                parsed = json.loads(raw_str)
                raw_list = parsed if isinstance(parsed, list) else []
            except Exception:
                raw_list = [x.strip() for x in raw_str.split(',') if x.strip()]
        else:
            raw_list = [x.strip() for x in raw_str.split(',') if x.strip()]
    else:
        raw_list = [str(x or '').strip() for x in raw_items if str(x or '').strip()]

    if not raw_list:
        return [], 0, 0, []

    catalog = get_lanyard_accessory_catalog()
    by_id = {it['id'].lower(): it for it in catalog}
    by_name = {_strip_accents(it['name'].lower()): it for it in catalog}
    by_short = {_strip_accents(it['short'].lower()): it for it in catalog}

    selected_ids = []
    selected_names = []
    sup_total = 0
    web_total = 0
    seen = set()
    for token in raw_list:
        low = token.lower()
        norm = _strip_accents(low)
        matched = by_id.get(low) or by_name.get(norm) or by_short.get(norm)
        if not matched or matched['id'] in seen:
            continue
        seen.add(matched['id'])
        selected_ids.append(matched['id'])
        selected_names.append(matched['name'])
        sup_total += int(matched['supplier_price'])
        web_total += int(matched['web_price'])

    return selected_ids, sup_total, web_total, selected_names


def order_accessory_labels(order_or_ids, short: bool = False) -> list:
    """Returns readable Vietnamese labels for an order's selected accessories (including archived custom ones)."""
    ids = order_or_ids.accessory_ids if hasattr(order_or_ids, 'accessory_ids') else (order_or_ids or [])
    if not ids:
        return []
    catalog_map = {it['id']: it for it in get_lanyard_accessory_catalog()}
    archived = _load_supplier_accessories_setting().get('archived', {})
    labels = []
    for aid in ids:
        it = catalog_map.get(aid)
        if it:
            labels.append(it['short'] if short else it['name'])
        elif aid in archived:
            name = str(archived[aid])
            labels.append(_short_accessory_name(name) if short else name)
        else:
            labels.append(aid)
    return labels


def update_supplier_accessory_costs(cost_map: dict, custom_web_map: dict = None) -> int:
    """Updates factory unit costs (and custom accessory web prices) in SiteSetting."""
    cfg = _load_supplier_accessories_setting()
    web_map = custom_web_map or {}
    updated = 0
    for aid, val in (cost_map or {}).items():
        clean_id = str(aid or '').strip()
        if not clean_id:
            continue
        cfg['costs'][clean_id] = max(0, int(val or 0))
        updated += 1
    for it in cfg['custom']:
        if it['id'] in cfg['costs']:
            it['supplier_price'] = cfg['costs'][it['id']]
        if it['id'] in web_map:
            it['web_price'] = max(0, int(web_map[it['id']] or 0))
    _save_supplier_accessories_setting(cfg)
    return updated


def create_custom_lanyard_accessory(name: str, supplier_price: int = 0, web_price: int = 0) -> dict:
    """Adds a custom lanyard accessory (with both factory cost and web sell fee) to SiteSetting."""
    clean_name = re.sub(r'\s+', ' ', (name or '').strip())[:80]
    if len(clean_name) < 2:
        raise ValueError('Vui lòng nhập tên phụ kiện từ 2 ký tự trở lên.')
    catalog = get_lanyard_accessory_catalog()
    norm_new = _strip_accents(clean_name.lower())
    for item in catalog:
        if _strip_accents(item['name'].lower()) == norm_new:
            raise ValueError(f'Phụ kiện "{item["name"]}" đã tồn tại.')

    existing_ids = {item['id'] for item in catalog}
    base = re.sub(r'[^a-z0-9]+', '_', norm_new).strip('_')[:28] or 'pk_day'
    if base[0].isdigit():
        base = f'pk_{base}'
    aid = base
    n = 2
    while aid in existing_ids:
        aid = f'{base[:26]}_{n}'
        n += 1

    sp = max(0, int(supplier_price or 0))
    wp = max(0, int(web_price or 0))
    cfg = _load_supplier_accessories_setting()
    entry = {'id': aid, 'name': clean_name, 'supplier_price': sp, 'web_price': wp}
    cfg['custom'].append(entry)
    cfg['costs'][aid] = sp
    cfg['archived'].pop(aid, None)
    _save_supplier_accessories_setting(cfg)
    return {**entry, 'short': _short_accessory_name(clean_name), 'source': 'custom', 'visible': True}


def delete_custom_lanyard_accessory(acc_id: str) -> dict:
    """Deletes a custom lanyard accessory while archiving its name for historical orders."""
    aid = (acc_id or '').strip()
    cfg = _load_supplier_accessories_setting()
    removed = None
    remaining = []
    for it in cfg['custom']:
        if it['id'] == aid:
            removed = it
        else:
            remaining.append(it)
    if not removed:
        raise ValueError('Chỉ có thể xóa phụ kiện tùy chỉnh (phụ kiện web quản lý tại Bảng giá & phụ kiện).')
    cfg['custom'] = remaining
    cfg['costs'].pop(aid, None)
    cfg['archived'][aid] = removed['name']
    _save_supplier_accessories_setting(cfg)
    return removed


def recalculate_orders_using_accessories() -> int:
    """Refreshes accessory_cost_unit and total supplier cost for all active orders that carry lanyard accessories."""
    catalog_map = {it['id']: it for it in get_lanyard_accessory_catalog()}
    orders = CustomerOrder.query.filter(
        CustomerOrder.order_status != 'Đã hủy',
        CustomerOrder.accessories_json != '[]',
        CustomerOrder.accessories_json != '',
    ).all()
    affected_batches = set()
    updated = 0
    for o in orders:
        ids = o.accessory_ids
        if not ids or not is_lanyard_product_type(o.product_type):
            continue
        new_acc_cost = sum(int(catalog_map[aid]['supplier_price']) for aid in ids if aid in catalog_map)
        old_acc_cost = int(o.accessory_cost_unit or 0)
        if new_acc_cost == old_acc_cost:
            continue
        o.accessory_cost_unit = new_acc_cost
        updated += 1
        if o.manual_cost_override:
            o.cost_unit_price = max(0, int(o.cost_unit_price or 0) - old_acc_cost + new_acc_cost)
            o.cost_total = max(0, int(o.quantity or 0)) * o.cost_unit_price + max(0, int(o.cost_extra or 0))
        else:
            affected_batches.add((o.batch_key, o.product_type))
    db.session.flush()
    for bkey, ptype in affected_batches:
        recalculate_batch_costs(bkey, include_manual=False, only_category=ptype)
    return updated


def ensure_default_supplier_tiers():
    """Seed starter supplier cost tiers once for built-in categories if empty, plus starter custom categories."""
    if SupplierCostTier.query.filter(SupplierCostTier.category.in_(TIER_CATEGORIES)).count() == 0:
        for cat, min_q, max_q, price in DEFAULT_SUPPLIER_TIERS:
            db.session.add(SupplierCostTier(category=cat, min_qty=min_q, max_qty=max_q, unit_price=price))
        db.session.commit()
    _load_supplier_types_setting(seed_if_missing=True)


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
    raw_low = (category_text or '').strip().lower()
    norm = _strip_accents(raw_low)
    catalog = get_supplier_product_catalog()
    active_keys = {item['key'] for item in catalog}

    # 1. Match user/starter custom categories first (longest phrase wins)
    custom_candidates = []
    for item in catalog:
        if item.get('builtin'):
            continue
        for phrase in (item.get('label') or '', item.get('short') or ''):
            pnorm = _strip_accents(phrase.strip().lower())
            if len(pnorm) >= 3:
                custom_candidates.append((len(pnorm), pnorm, item['key']))
    custom_candidates.sort(key=lambda x: x[0], reverse=True)
    for _plen, pnorm, key in custom_candidates:
        if pnorm in norm:
            return key

    # 2. Common plain lanyard / plain holder aliases when starter custom categories exist
    if 'lanyard_plain' in active_keys and any(
        k in norm for k in ('day tron', 'day deo tron', 'day khong in', 'day ko in', 'day mau tron')
    ):
        return 'lanyard_plain'
    if 'holder_plain' in active_keys and any(
        k in norm for k in ('vo tron', 'vo the tron', 'vo trong', 'bao trong', 'bao tron', 'vo khong in', 'vo ko in')
    ):
        return 'holder_plain'

    # 3. Standard built-in categories
    has_lanyard = ('dây' in raw_low) or bool(re.search(r'\bday\b', norm)) or ('lanyard' in norm)
    has_pvc = any(k in norm for k in ('pvc', 'the nhua', 'the pvc'))
    has_holder = any(
        k in norm
        for k in ('vo dung', 'vo the', 'vo trong', 'bao the', 'bao dung', 'holder', 'silicon', 'abs')
    ) or ('vỏ' in raw_low) or bool(re.search(r'\bvo\b', norm))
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
    if any(k in norm for k in ('phu kien', 'yoyo', 'nut chan', 'moc', 'khoa')):
        return 'accessory'
    return 'lanyard'


def lookup_supplier_tier_price(category: str, total_qty: int) -> int:
    """Looks up wholesale supplier unit cost for (category, total_batch_qty)."""
    if total_qty <= 0 or category not in get_tier_categories():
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
        acc_cost = max(0, int(o.accessory_cost_unit or 0)) if is_lanyard_product_type(o.product_type) else 0
        o.cost_unit_price = info['tier_price'] + acc_cost
        o.cost_total = max(0, int(o.quantity or 0)) * o.cost_unit_price + max(0, int(o.cost_extra or 0))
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
        acc_cost = max(0, int(o.accessory_cost_unit or 0)) if is_lanyard_product_type(o.product_type) else 0
        o.cost_unit_price = max(0, int(unit_price)) + acc_cost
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
    priced_orders = sum(1 for o in active if int(o.sell_total or 0) > 0)
    missing_sell_orders = total_orders - priced_orders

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
                'profit_total': 0,
                'margin_pct': 0.0,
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
        entry['profit_total'] = entry['sell_total'] - entry['cost_total']
        entry['margin_pct'] = round((entry['profit_total'] / entry['sell_total']) * 100, 1) if entry['sell_total'] > 0 else 0.0

    return {
        'total_orders': total_orders,
        'cancelled_orders': cancelled_orders,
        'priced_orders': priced_orders,
        'missing_sell_orders': missing_sell_orders,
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
    grouped = {cat: [] for cat in get_tier_categories()}
    for t in SupplierCostTier.query.order_by(SupplierCostTier.category.asc(), SupplierCostTier.min_qty.asc()).all():
        if t.category in grouped:
            grouped[t.category].append(t)
    return grouped


def _lookup_tier_list_price(tiers: list, qty: int) -> int:
    if not tiers or qty <= 0:
        return 0
    for t in tiers:
        if t['min_qty'] <= qty <= t['max_qty']:
            return int(t['unit_price'])
    if qty < tiers[0]['min_qty']:
        return int(tiers[0]['unit_price'])
    matched = tiers[0]
    for t in tiers:
        if t['min_qty'] <= qty:
            matched = t
        else:
            break
    return int(matched['unit_price'])


def get_web_sell_tiers_map() -> dict:
    """Loads live customer-facing retail PriceTier rows from DB (/admin/accessories?tab=pricing)."""
    if not has_app_context():
        return {}
    try:
        rows = PriceTier.query.order_by(PriceTier.category.asc(), PriceTier.min_qty.asc()).all()
    except SQLAlchemyError:
        return {}
    out = {}
    for t in rows:
        cat = (t.category or '').strip()
        if not cat or cat == 'combo':
            continue
        out.setdefault(cat, []).append({
            'min_qty': int(t.min_qty or 1),
            'max_qty': int(t.max_qty or 9999999),
            'unit_price': int(t.unit_price or 0),
        })
    return out


def lookup_web_sell_unit_price(product_type: str, quantity: int, product_spec: str = '') -> int:
    """
    Looks up the customer retail unit price (excluding lanyard accessories) for ONE order
    based on its own `quantity`, `product_type`, and optional size/width hints in `product_spec`,
    using the live website PriceTier table + optional custom category default sell price.
    """
    qty = max(1, int(quantity or 0))
    ptype = (product_type or '').strip()
    if not ptype:
        return 0
    spec_norm = _strip_accents((product_spec or '').lower())
    web_tiers = get_web_sell_tiers_map()
    custom_sell = get_custom_category_sell_prices()

    if ptype == 'lanyard':
        base = _lookup_tier_list_price(web_tiers.get('lanyard', []), qty)
        if base <= 0:
            return 0
        width_adj = 0
        if re.search(r'(?:^|\D)(?:1[.,]5\s*cm|15\s*mm)(?:\b|$)', spec_norm):
            width_adj = -1000
        elif re.search(r'(?:^|\D)(?:2[.,]5\s*cm|25\s*mm)(?:\b|$)', spec_norm):
            width_adj = 2500
        return max(0, base + width_adj)

    if ptype == 'pvc':
        if re.search(r'9\s*[x×*]\s*12', spec_norm) and web_tiers.get('pvc_9x12'):
            return _lookup_tier_list_price(web_tiers['pvc_9x12'], qty)
        if re.search(r'7\s*[x×*]\s*11', spec_norm) and web_tiers.get('pvc_7x11'):
            return _lookup_tier_list_price(web_tiers['pvc_7x11'], qty)
        return _lookup_tier_list_price(web_tiers.get('pvc') or web_tiers.get('pvc_5.4x8.6') or [], qty)

    if ptype == 'holder':
        if 'silicon' in spec_norm and web_tiers.get('holder_silicone'):
            return _lookup_tier_list_price(web_tiers['holder_silicone'], qty)
        if any(k in spec_norm for k in ('tron', 'khong in', 'ko in')) and web_tiers.get('holder_plain'):
            return _lookup_tier_list_price(web_tiers['holder_plain'], qty)
        return _lookup_tier_list_price(web_tiers.get('holder', []), qty)

    if ptype == 'holder_plain':
        if custom_sell.get(ptype, 0) > 0:
            return int(custom_sell[ptype])
        if 'silicon' in spec_norm and web_tiers.get('holder_silicone'):
            return _lookup_tier_list_price(web_tiers['holder_silicone'], qty)
        return _lookup_tier_list_price(web_tiers.get('holder_plain', []), qty)

    if custom_sell.get(ptype, 0) > 0:
        return int(custom_sell[ptype])
    if web_tiers.get(ptype):
        return _lookup_tier_list_price(web_tiers[ptype], qty)

    lbl_norm = _strip_accents(product_type_label(ptype).lower())
    if 'silicon' in lbl_norm and web_tiers.get('holder_silicone'):
        return _lookup_tier_list_price(web_tiers['holder_silicone'], qty)
    if re.search(r'9\s*[x×*]\s*12', lbl_norm) and web_tiers.get('pvc_9x12'):
        return _lookup_tier_list_price(web_tiers['pvc_9x12'], qty)
    if re.search(r'7\s*[x×*]\s*11', lbl_norm) and web_tiers.get('pvc_7x11'):
        return _lookup_tier_list_price(web_tiers['pvc_7x11'], qty)
    return 0


def autofill_missing_sell_prices(orders) -> int:
    """Fills sell_unit_price & sell_total from web PriceTier (+ accessory web fee) ONLY for active unpriced orders."""
    updated = 0
    for o in orders:
        if o.order_status == 'Đã hủy':
            continue
        if int(o.sell_unit_price or 0) > 0 or int(o.sell_total or 0) > 0:
            continue
        qty = max(0, int(o.quantity or 0))
        if qty <= 0:
            continue
        base_web = lookup_web_sell_unit_price(o.product_type, qty, o.product_spec or '')
        if base_web <= 0:
            continue
        acc_sell = max(0, int(o.accessory_sell_unit or 0)) if is_lanyard_product_type(o.product_type) else 0
        o.sell_unit_price = base_web + acc_sell
        o.sell_total = qty * o.sell_unit_price
        updated += 1
    return updated


def build_tier_calc_payload(batch_keys=None):
    """Builds JSON-serializable tier + per-cluster quantity + web sell price map for live client-side previews."""
    supplier_tiers_grouped = get_grouped_supplier_tiers()
    product_types = get_product_types()
    product_type_short = get_product_type_short()
    product_type_colors = get_product_type_colors()
    tier_categories = get_tier_categories()
    custom_category_keys = get_custom_category_keys()

    cluster_qtys = {}
    keys = [k for k in (batch_keys or []) if k]
    if keys:
        rows = db.session.query(
            CustomerOrder.batch_key,
            CustomerOrder.product_type,
            func.coalesce(func.sum(CustomerOrder.quantity), 0),
        ).filter(
            CustomerOrder.batch_key.in_(keys),
            CustomerOrder.order_status != 'Đã hủy',
        ).group_by(CustomerOrder.batch_key, CustomerOrder.product_type).all()
        for bkey, ptype, qty in rows:
            cluster_qtys.setdefault(bkey, {})[ptype] = int(qty or 0)

    return {
        'tiers': {
            cat: [
                {'min_qty': int(t.min_qty), 'max_qty': int(t.max_qty), 'unit_price': int(t.unit_price)}
                for t in rows
            ]
            for cat, rows in supplier_tiers_grouped.items()
        },
        'web_sell_tiers': get_web_sell_tiers_map(),
        'custom_sell_prices': get_custom_category_sell_prices(),
        'tier_categories': list(tier_categories),
        'lanyard_types': sorted(get_lanyard_product_types()),
        'accessories': get_lanyard_accessory_catalog(),
        'colors': product_type_colors,
        'custom_matchers': [
            {
                'key': cat,
                'label': product_types.get(cat, cat),
                'short': product_type_short.get(cat, cat),
            }
            for cat in tier_categories
            if cat in custom_category_keys
        ],
        'cluster_qtys': cluster_qtys,
    }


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
            pt = o.product_type or 'other'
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
    colors_map = get_product_type_colors()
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
            'color': colors_map.get(item['type'], DONUT_PALETTE.get(item['type'], '#64748B')),
        })

    # Heatmap rows: active product types ordered by total monthly cost desc
    active_pts = sorted(
        heat_map.keys(),
        key=lambda pt: sum(heat_map[pt][s]['cost'] for s in (1, 2, 3, 4)),
        reverse=True,
    )
    if not active_pts:
        active_pts = list(get_tier_categories())[:5]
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

    # Top 5 highest-cost items in this month (also carry sell_total & profit for quick margin check)
    top_sorted = sorted(month_orders, key=lambda o: (int(o.cost_total or 0), int(o.quantity or 0)), reverse=True)[:5]
    top_max = max((int(o.cost_total or 0) for o in top_sorted), default=0)
    top_items = []
    for o in top_sorted:
        ct = int(o.cost_total or 0)
        st = int(o.sell_total or 0)
        pr = st - ct
        top_items.append({
            'id': o.id,
            'label': o.display_label,
            'customer_name': o.customer_name,
            'customer_phone': o.customer_phone,
            'qty': int(o.quantity or 0),
            'cost_total': ct,
            'sell_total': st,
            'profit': pr,
            'margin_pct': round((pr / st) * 100, 1) if st > 0 else 0.0,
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
            'priced_orders': cur_m['priced_orders'],
            'missing_sell_orders': cur_m['missing_sell_orders'],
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
