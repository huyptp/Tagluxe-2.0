"""Customer Orders, Mockup Uploads, Weekly Supplier Cost Batches (1-8, 9-16, 17-24, 25-end) & Excel Export."""
import json
import os
import uuid
from datetime import date
from flask import Response, abort, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from backend.config import UPLOAD_FOLDER
from backend.database import db
from backend.models import AuditLog, CustomerOrder, CustomerProfile, SupplierCostTier
from backend.services.media_storage import save_public_image
from backend.time_utils import vietnam_now
from backend.validators import normalize_phone
from backend.admin.routes import admin_bp, is_valid_image_file, login_required, validate_csrf, record_audit
from backend.admin.workspace_services import local_today
from backend.admin.order_services import (
    ORDER_STATUSES,
    adjacent_batch_options,
    apply_manual_batch_rate,
    autofill_missing_sell_prices,
    available_order_months,
    batch_date_range,
    batch_label,
    batch_summary_metrics,
    batch_week_tag,
    build_tier_calc_payload,
    create_custom_lanyard_accessory,
    create_custom_supplier_category,
    default_batch_key,
    delete_custom_lanyard_accessory,
    delete_custom_supplier_category,
    ensure_default_supplier_tiers,
    generate_order_id,
    get_custom_category_keys,
    get_custom_category_sell_prices,
    get_grouped_supplier_tiers,
    get_lanyard_accessory_catalog,
    get_lanyard_product_types,
    get_product_type_colors,
    get_product_type_short,
    get_product_types,
    get_tier_categories,
    get_web_sell_tiers_map,
    infer_product_type,
    is_lanyard_product_type,
    latest_active_month_in_year,
    lookup_supplier_tier_price,
    lookup_web_sell_unit_price,
    month_batches,
    monthly_supplier_dashboard_data,
    order_accessory_labels,
    parse_batch_key,
    parse_year_month,
    product_type_label,
    recalculate_batch_costs,
    recalculate_orders_using_accessories,
    resolve_order_accessories,
    update_custom_category_sell_price,
    update_supplier_accessory_costs,
    yearly_archive_navigation,
)
from backend.admin.excel_export import generate_supplier_settlement_xlsx


def _safe_admin_return(fallback_url: str) -> str:
    target = (request.form.get('return_to') or '').strip()
    if target.startswith('/admin/') and not target.startswith('//') and '\r' not in target and '\n' not in target:
        return target
    return fallback_url


def _parse_int(raw, default=0, min_val=0, max_val=2_000_000_000):
    text = str(raw or '').strip().replace('.', '').replace(',', '').replace(' ', '')
    if not text:
        return default
    try:
        val = int(text)
    except ValueError:
        return default
    return max(min_val, min(max_val, val))


def _save_mockup_upload(file_obj):
    if not file_obj or not file_obj.filename:
        return None
    if not is_valid_image_file(file_obj):
        raise ValueError('Ảnh mockup không hợp lệ. Vui lòng chọn tệp JPG, PNG hoặc WEBP.')
    ext = file_obj.filename.rsplit('.', 1)[-1].lower()
    if ext not in ('jpg', 'jpeg', 'png', 'webp', 'gif'):
        ext = 'jpg'
    safe_name = f'mockup_{vietnam_now().strftime("%y%m%d")}_{uuid.uuid4().hex[:8]}.{ext}'
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    save_path = os.path.join(UPLOAD_FOLDER, safe_name)
    save_public_image(file_obj, save_path)
    return f'/static/uploads/{safe_name}'


@admin_bp.route('/supplier-batches')
@login_required
def admin_supplier_batches():
    ensure_default_supplier_tiers()
    product_types = get_product_types()
    product_type_short = get_product_type_short()
    product_type_colors = get_product_type_colors()
    tier_categories = get_tier_categories()
    custom_category_keys = get_custom_category_keys()
    today = local_today()
    raw_month = (request.args.get('month') or '').strip()
    raw_year = (request.args.get('year') or '').strip()
    if not raw_month and raw_year.isdigit() and 2000 <= int(raw_year) <= 2100:
        year = int(raw_year)
        month = latest_active_month_in_year(year)
    else:
        year, month = parse_year_month(raw_month)
    ym_str = f'{year:04d}-{month:02d}'
    batches = month_batches(year, month)
    valid_keys = {b['key'] for b in batches}

    # Default each monthly page to ONE continuous color-coded ledger of all 4 batches in that month;
    # optional `?batch=YYYY-MM-C1..C4` focuses on a single cluster if desired.
    raw_batch = (request.args.get('batch') or '').strip()
    if raw_batch in valid_keys:
        selected_batch = raw_batch
    else:
        selected_batch = 'all'

    product_filter = (request.args.get('product_type') or '').strip()
    if product_filter not in product_types:
        product_filter = ''
    paid_filter = (request.args.get('paid') or '').strip()
    if paid_filter not in ('paid', 'unpaid'):
        paid_filter = ''
    sell_filter = (request.args.get('sell') or '').strip()
    if sell_filter not in ('missing', 'priced'):
        sell_filter = ''
    search_q = (request.args.get('q') or '').strip()[:120]

    # Full month summary for each of the 4 colored cluster cards
    month_orders = CustomerOrder.query.filter(
        CustomerOrder.batch_key.like(f'{ym_str}-C%')
    ).order_by(CustomerOrder.batch_key.asc(), CustomerOrder.order_date.asc(), CustomerOrder.id.asc()).all()

    batch_tabs = []
    batch_stats_map = {}
    cluster_type_summary = {}
    for b in batches:
        b_orders = [o for o in month_orders if o.batch_key == b['key'] and o.order_status != 'Đã hủy']
        b_info = {
            **b,
            'count': len(b_orders),
            'qty': sum(int(o.quantity or 0) for o in b_orders),
            'cost_total': sum(int(o.cost_total or 0) for o in b_orders),
            'sell_total': sum(int(o.sell_total or 0) for o in b_orders),
            'unpaid_count': sum(1 for o in b_orders if not o.supplier_paid),
        }
        batch_tabs.append(b_info)
        batch_stats_map[b['key']] = b_info

        by_pt = {}
        for o in b_orders:
            pt = o.product_type or 'other'
            if pt not in by_pt:
                by_pt[pt] = {
                    'type': pt,
                    'label': product_type_label(pt, short=True),
                    'full_label': product_type_label(pt),
                    'count': 0,
                    'qty': 0,
                    'cost_total': 0,
                    'tier_price': 0,
                }
            by_pt[pt]['count'] += 1
            by_pt[pt]['qty'] += int(o.quantity or 0)
            by_pt[pt]['cost_total'] += int(o.cost_total or 0)
        for pt, info in by_pt.items():
            info['tier_price'] = lookup_supplier_tier_price(pt, info['qty'])
        ordered = [by_pt[pt] for pt in product_types if pt in by_pt]
        ordered.extend(v for k, v in by_pt.items() if k not in product_types)
        cluster_type_summary[b['key']] = ordered

    if selected_batch == 'all':
        query = CustomerOrder.query.filter(CustomerOrder.batch_key.like(f'{ym_str}-C%'))
        period_title = f'Tháng {month:02d}/{year} (4 cụm liên tục)'
    else:
        query = CustomerOrder.query.filter(CustomerOrder.batch_key == selected_batch)
        period_title = batch_label(selected_batch)

    if product_filter:
        query = query.filter(CustomerOrder.product_type == product_filter)
    if paid_filter == 'paid':
        query = query.filter(CustomerOrder.supplier_paid.is_(True))
    elif paid_filter == 'unpaid':
        query = query.filter(CustomerOrder.supplier_paid.is_(False))
    if sell_filter == 'missing':
        query = query.filter(CustomerOrder.sell_total <= 0)
    elif sell_filter == 'priced':
        query = query.filter(CustomerOrder.sell_total > 0)
    if search_q:
        norm_phone = normalize_phone(search_q)
        query = query.filter(or_(
            CustomerOrder.customer_name.icontains(search_q, autoescape=True),
            CustomerOrder.customer_phone.contains(norm_phone or search_q, autoescape=True),
            CustomerOrder.id.icontains(search_q, autoescape=True),
            CustomerOrder.product_spec.icontains(search_q, autoescape=True),
        ))

    # Order continuously by Cluster (C1 -> C2 -> C3 -> C4) then date so same-cluster rows form clean colored bands
    orders = query.order_by(
        CustomerOrder.batch_key.asc(),
        CustomerOrder.order_date.asc(),
        CustomerOrder.created_at.asc(),
    ).all()
    metrics = batch_summary_metrics(orders)

    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)

    customers_quick = CustomerProfile.query.order_by(CustomerProfile.updated_at.desc()).limit(60).all()
    archive_months = available_order_months(ym_str)
    dashboard_data = monthly_supplier_dashboard_data(year, month)
    year_nav = yearly_archive_navigation(year, month)
    supplier_tiers_grouped = get_grouped_supplier_tiers()
    lanyard_accessories = get_lanyard_accessory_catalog()
    lanyard_types = get_lanyard_product_types()
    custom_sell_prices = get_custom_category_sell_prices()
    tier_calc_payload = {
        'tiers': {
            cat: [
                {'min_qty': int(t.min_qty), 'max_qty': int(t.max_qty), 'unit_price': int(t.unit_price)}
                for t in rows
            ]
            for cat, rows in supplier_tiers_grouped.items()
        },
        'web_sell_tiers': get_web_sell_tiers_map(),
        'custom_sell_prices': custom_sell_prices,
        'tier_categories': list(tier_categories),
        'lanyard_types': sorted(lanyard_types),
        'accessories': lanyard_accessories,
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
        'cluster_qtys': {
            bkey: {item['type']: int(item['qty']) for item in items}
            for bkey, items in cluster_type_summary.items()
        },
    }

    return render_template(
        'admin/supplier_batches.html',
        page_title=f'Quản lý nhập hàng · Tháng {month:02d}/{year}',
        selected_year=year,
        year_month=ym_str,
        month_label=f'Tháng {month:02d}/{year}',
        prev_month=f'{prev_y:04d}-{prev_m:02d}',
        next_month=f'{next_y:04d}-{next_m:02d}',
        archive_months=archive_months,
        year_nav=year_nav,
        dashboard_data=dashboard_data,
        selected_batch=selected_batch,
        period_title=period_title,
        batch_tabs=batch_tabs,
        batch_stats_map=batch_stats_map,
        cluster_type_summary=cluster_type_summary,
        tier_calc_payload=tier_calc_payload,
        batch_options=adjacent_batch_options(year, month),
        orders=orders,
        metrics=metrics,
        product_types=product_types,
        product_type_short=product_type_short,
        product_type_colors=product_type_colors,
        product_type_label=product_type_label,
        tier_categories=tier_categories,
        custom_category_keys=custom_category_keys,
        custom_sell_prices=custom_sell_prices,
        lanyard_accessories=lanyard_accessories,
        lanyard_types=lanyard_types,
        order_accessory_labels=order_accessory_labels,
        order_statuses=ORDER_STATUSES,
        supplier_tiers=supplier_tiers_grouped,
        filters={'product_type': product_filter, 'paid': paid_filter, 'sell': sell_filter, 'q': search_q},
        today_iso=today.isoformat(),
        default_batch=default_batch_key(today),
        customers_quick=customers_quick,
        batch_label=batch_label,
        batch_week_tag=batch_week_tag,
    )


@admin_bp.route('/orders/create', methods=['POST'])
@login_required
def admin_order_create():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    fallback = url_for('admin.admin_supplier_batches')
    return_to = _safe_admin_return(fallback)

    is_quick_row = request.form.get('quick_supplier_row') == '1'
    product_spec = (request.form.get('product_spec') or '').strip()[:255]
    raw_phone = request.form.get('customer_phone', '').strip()
    phone = normalize_phone(raw_phone)
    name = request.form.get('customer_name', '').strip()[:120]

    if is_quick_row and not phone:
        if not product_spec and len(name) < 2:
            flash('Vui lòng nhập Tên gợi nhớ cho dòng nhập hàng mới.', 'error')
            return redirect(return_to)
        phone = '0900000000'
        name = name or 'Nhập xưởng lẻ'

    if not phone:
        flash('Vui lòng nhập số điện thoại Việt Nam hợp lệ cho đơn hàng.', 'error')
        return redirect(return_to)

    profile = db.session.get(CustomerProfile, phone)
    if not name and profile:
        name = profile.customer_name
    if len(name) < 2:
        flash('Vui lòng nhập tên khách hàng từ 2 ký tự trở lên.', 'error')
        return redirect(return_to)

    chosen_batch = (request.form.get('batch_key') or '').strip()
    raw_date = (request.form.get('order_date') or '').strip()
    try:
        if raw_date:
            order_dt = date.fromisoformat(raw_date)
        elif chosen_batch and batch_date_range(chosen_batch):
            d1, _d2, bm, by, _slot = batch_date_range(chosen_batch)
            order_dt = date(by, bm, d1)
        else:
            order_dt = local_today()
        if not (2000 <= order_dt.year <= 2100):
            raise ValueError()
    except ValueError:
        flash('Ngày đơn hàng không hợp lệ.', 'error')
        return redirect(return_to)

    auto_batch = default_batch_key(order_dt)
    if chosen_batch and parse_batch_key(chosen_batch):
        batch_key = chosen_batch
        manual_batch = (chosen_batch != auto_batch)
    else:
        batch_key = auto_batch
        manual_batch = False

    product_types = get_product_types()
    tier_categories = get_tier_categories()
    raw_ptype = (request.form.get('product_type') or '').strip()
    if raw_ptype in product_types:
        product_type = raw_ptype
    elif is_quick_row and product_spec:
        product_type = infer_product_type(product_spec)
    else:
        product_type = 'lanyard'

    raw_accessories = request.form.getlist('accessories[]') or request.form.getlist('accessories')
    acc_ids, acc_cost_u, acc_sell_u, acc_names = resolve_order_accessories(raw_accessories, product_type)

    quantity = _parse_int(request.form.get('quantity'), default=10, min_val=1, max_val=10_000_000)
    raw_sell_unit = (request.form.get('sell_unit_price') or '').strip()
    base_sell_unit = _parse_int(raw_sell_unit, default=0, min_val=0)
    raw_sell_total = (request.form.get('sell_total') or '').strip()
    sell_excludes_acc = request.form.get('sell_price_excludes_acc') == '1'
    allow_empty_sell = request.form.get('allow_empty_sell') == '1'

    if raw_sell_unit != '':
        if base_sell_unit > 0:
            sell_unit_price = base_sell_unit + (acc_sell_u if sell_excludes_acc else 0)
            if raw_sell_total:
                sell_total = _parse_int(raw_sell_total, default=quantity * sell_unit_price, min_val=0)
            else:
                sell_total = quantity * sell_unit_price
        else:
            sell_unit_price = 0
            sell_total = _parse_int(raw_sell_total, default=0, min_val=0) if raw_sell_total else 0
    elif raw_sell_total != '':
        sell_total = _parse_int(raw_sell_total, default=0, min_val=0)
        sell_unit_price = round(sell_total / quantity) if quantity > 0 and sell_total > 0 else 0
    elif not allow_empty_sell:
        auto_web_base = lookup_web_sell_unit_price(product_type, quantity, product_spec)
        if auto_web_base > 0:
            sell_unit_price = auto_web_base + acc_sell_u
            sell_total = quantity * sell_unit_price
        else:
            sell_unit_price = 0
            sell_total = 0
    else:
        sell_unit_price = 0
        sell_total = 0

    raw_cost_unit = (request.form.get('cost_unit_price') or '').strip()
    cost_extra = _parse_int(request.form.get('cost_extra'), default=0, min_val=0)
    vat_status = (request.form.get('vat_status') or '').strip()[:60]
    if raw_cost_unit:
        cost_unit_price = _parse_int(raw_cost_unit, default=0, min_val=0)
        manual_cost = True
    else:
        cost_unit_price = 0
        manual_cost = False
    cost_total = quantity * cost_unit_price + cost_extra

    order_status = (request.form.get('order_status') or 'Đang sản xuất').strip()
    if order_status not in ORDER_STATUSES:
        order_status = 'Đang sản xuất'
    supplier_paid = request.form.get('supplier_paid') == '1'
    notes = (request.form.get('notes') or '').strip()[:3000]
    quote_id = (request.form.get('quote_id') or '').strip()[:32] or None

    try:
        mockup_path = _save_mockup_upload(request.files.get('mockup_file'))
    except (ValueError, RuntimeError) as exc:
        flash(str(exc), 'error')
        return redirect(return_to)

    try:
        now = vietnam_now()
        if not profile:
            db.session.add(CustomerProfile(
                phone=phone,
                customer_name=name,
                source='website' if quote_id else 'zalo',
                status='Đã chốt',
                version=1,
                created_at=now,
                updated_at=now,
                updated_by=session['admin_username'],
            ))

        order = CustomerOrder(
            id=generate_order_id(),
            customer_phone=phone,
            customer_name=name,
            quote_id=quote_id,
            order_date=order_dt,
            batch_key=batch_key,
            manual_batch_override=manual_batch,
            product_type=product_type,
            product_spec=product_spec,
            mockup_image=mockup_path,
            quantity=quantity,
            sell_unit_price=sell_unit_price,
            sell_total=sell_total,
            cost_unit_price=cost_unit_price,
            cost_extra=cost_extra,
            cost_total=cost_total,
            manual_cost_override=manual_cost,
            accessories_json=json.dumps(acc_ids, ensure_ascii=False),
            accessory_cost_unit=acc_cost_u,
            accessory_sell_unit=acc_sell_u,
            vat_status=vat_status,
            order_status=order_status,
            supplier_paid=supplier_paid,
            notes=notes,
            created_at=now,
            updated_at=now,
            updated_by=session['admin_username'],
        )
        db.session.add(order)
        db.session.flush()
        recalculate_batch_costs(batch_key, include_manual=False)
        acc_audit = f' + PK: {", ".join(acc_names)}' if acc_names else ''
        db.session.add(AuditLog(
            admin_user=session['admin_username'],
            action='create_order',
            target_type='order',
            target_id=order.id,
            details=f'Tạo đơn {order.id} ({quantity} {product_type_label(product_type)}{acc_audit}) · {batch_label(batch_key, short=True)}',
            ip_address=request.remote_addr,
        ))
        db.session.commit()
        ptype_short = product_type_label(product_type, short=True)
        g.admin_saved = {
            'order_id': order.id,
            'batch_key': batch_key,
            'batch_label': batch_label(batch_key, short=True),
            'order_month': batch_key[:7],
            'customer_phone': phone,
            'customer_name': name,
            'product_type': order.product_type,
            'accessories': acc_ids,
            'accessory_cost_unit': acc_cost_u,
            'accessory_sell_unit': acc_sell_u,
            'sell_unit_price': int(order.sell_unit_price or 0),
            'sell_total': int(order.sell_total or 0),
            'cost_unit_price': int(order.cost_unit_price or 0),
            'cost_total': int(order.cost_total or 0),
            'profit': int(order.profit),
        }
        profit_note = ''
        if int(order.sell_total or 0) > 0:
            sign = '+' if order.profit >= 0 else ''
            profit_note = f' · Bán {int(order.sell_total):,} đ (Lãi {sign}{int(order.profit):,} đ)'
        pk_note = f' + {len(acc_ids)} PK' if acc_ids else ''
        if int(order.cost_unit_price or 0) > 0:
            flash(
                f'Đã ghi đơn #{order.id} ({ptype_short}{pk_note} · {quantity:,} SL · nhập {int(order.cost_unit_price):,} đ{profit_note}) vào {batch_label(batch_key, short=True)}.',
                'success',
            )
        elif product_type not in tier_categories:
            flash(
                f'Đã ghi đơn #{order.id} ({ptype_short}{pk_note} · {quantity:,} SL{profit_note}) vào {batch_label(batch_key, short=True)}. Nhóm này cần nhập đơn giá tay.',
                'success',
            )
        else:
            flash(f'Đã ghi đơn hàng #{order.id}{profit_note} vào {batch_label(batch_key, short=True)} và cập nhật giá nhập cụm.', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa lưu được đơn hàng. Vui lòng thử lại.', 'error')

    return redirect(return_to)


@admin_bp.route('/orders/<order_id>/edit', methods=['GET', 'POST'])
@login_required
def admin_order_edit(order_id):
    order = db.get_or_404(CustomerOrder, order_id)
    product_types = get_product_types()
    tier_categories = get_tier_categories()
    lanyard_accessories = get_lanyard_accessory_catalog()
    lanyard_types = get_lanyard_product_types()
    parsed = parse_batch_key(order.batch_key)
    if parsed:
        y, m, _ = parsed
    else:
        y, m = order.order_date.year, order.order_date.month
    batch_options = adjacent_batch_options(y, m)
    if not any(b['key'] == order.batch_key for b in batch_options):
        batch_options.insert(0, {'key': order.batch_key, 'label': batch_label(order.batch_key)})

    if request.method == 'POST':
        if not validate_csrf():
            abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

        old_batch = order.batch_key
        old_qty = int(order.quantity or 0)
        old_cost_unit = int(order.cost_unit_price or 0)
        old_sell_unit = int(order.sell_unit_price or 0)
        old_sell_total = int(order.sell_total or 0)
        old_acc_cost = int(order.accessory_cost_unit or 0)
        old_acc_sell = int(order.accessory_sell_unit or 0)

        raw_date = (request.form.get('order_date') or '').strip()
        try:
            order_dt = date.fromisoformat(raw_date) if raw_date else order.order_date
            if not (2000 <= order_dt.year <= 2100):
                raise ValueError()
        except ValueError:
            flash('Ngày đơn hàng không hợp lệ.', 'error')
            return redirect(url_for('admin.admin_order_edit', order_id=order.id))

        auto_batch = default_batch_key(order_dt)
        chosen_batch = (request.form.get('batch_key') or '').strip()
        if chosen_batch == 'auto':
            new_batch = auto_batch
            manual_batch = False
        elif chosen_batch and parse_batch_key(chosen_batch):
            new_batch = chosen_batch
            manual_batch = (chosen_batch != auto_batch)
        else:
            new_batch = auto_batch
            manual_batch = False

        product_type = (request.form.get('product_type') or order.product_type).strip()
        if product_type not in product_types:
            product_type = order.product_type

        acc_submitted = request.form.get('accessories_submitted') == '1' or ('accessories[]' in request.form)
        if acc_submitted or not is_lanyard_product_type(product_type):
            raw_accs = request.form.getlist('accessories[]') or request.form.getlist('accessories')
            new_acc_ids, new_acc_cost, new_acc_sell, _acc_names = resolve_order_accessories(raw_accs, product_type)
        else:
            new_acc_ids = order.accessory_ids
            new_acc_cost = old_acc_cost
            new_acc_sell = old_acc_sell
        delta_acc_cost = new_acc_cost - old_acc_cost
        delta_acc_sell = new_acc_sell - old_acc_sell

        quantity = _parse_int(request.form.get('quantity'), default=order.quantity, min_val=1, max_val=10_000_000)
        sell_unit_price = _parse_int(request.form.get('sell_unit_price'), default=0, min_val=0)
        raw_sell_total = (request.form.get('sell_total') or '').strip()
        if delta_acc_sell != 0 and sell_unit_price == old_sell_unit and old_sell_unit > 0:
            sell_unit_price = max(0, old_sell_unit + delta_acc_sell)
            if not raw_sell_total or _parse_int(raw_sell_total, default=0) == old_sell_total:
                sell_total = max(0, (old_sell_total + quantity * delta_acc_sell) if quantity == old_qty else quantity * sell_unit_price)
            else:
                sell_total = _parse_int(raw_sell_total, default=quantity * sell_unit_price, min_val=0)
        elif raw_sell_total:
            sell_total = _parse_int(raw_sell_total, default=quantity * sell_unit_price, min_val=0)
            if sell_unit_price == 0 and quantity > 0 and sell_total > 0:
                sell_unit_price = round(sell_total / quantity)
        else:
            sell_total = quantity * sell_unit_price

        cost_mode = request.form.get('cost_mode', 'manual')
        cost_extra = _parse_int(request.form.get('cost_extra'), default=0, min_val=0)
        if cost_mode == 'auto':
            order.manual_cost_override = False
            if product_type not in tier_categories:
                order.cost_unit_price = new_acc_cost
        else:
            raw_cost = (request.form.get('cost_unit_price') or '').strip()
            if raw_cost:
                parsed_cost = _parse_int(raw_cost, default=old_cost_unit, min_val=0)
                if delta_acc_cost != 0 and parsed_cost == old_cost_unit:
                    parsed_cost = max(0, old_cost_unit + delta_acc_cost)
                order.cost_unit_price = parsed_cost
                order.manual_cost_override = True
            else:
                order.manual_cost_override = False
                if product_type not in tier_categories:
                    order.cost_unit_price = new_acc_cost

        order_status = (request.form.get('order_status') or order.order_status).strip()
        if order_status not in ORDER_STATUSES:
            order_status = order.order_status

        try:
            new_mockup = _save_mockup_upload(request.files.get('mockup_file'))
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), 'error')
            return redirect(url_for('admin.admin_order_edit', order_id=order.id))

        try:
            order.order_date = order_dt
            order.batch_key = new_batch
            order.manual_batch_override = manual_batch
            order.product_type = product_type
            order.product_spec = (request.form.get('product_spec') or '').strip()[:255]
            order.quantity = quantity
            order.sell_unit_price = sell_unit_price
            order.sell_total = sell_total
            order.cost_extra = cost_extra
            order.accessories_json = json.dumps(new_acc_ids, ensure_ascii=False)
            order.accessory_cost_unit = new_acc_cost
            order.accessory_sell_unit = new_acc_sell
            order.vat_status = (request.form.get('vat_status') or '').strip()[:60]
            order.cost_total = quantity * int(order.cost_unit_price or 0) + cost_extra
            order.order_status = order_status
            order.supplier_paid = request.form.get('supplier_paid') == '1'
            order.notes = (request.form.get('notes') or '').strip()[:3000]
            if request.form.get('remove_mockup') == '1' and not new_mockup:
                order.mockup_image = None
            elif new_mockup:
                order.mockup_image = new_mockup
            order.updated_at = vietnam_now()
            order.updated_by = session['admin_username']

            db.session.flush()
            recalculate_batch_costs(new_batch, include_manual=False)
            if old_batch != new_batch:
                recalculate_batch_costs(old_batch, include_manual=False)

            db.session.add(AuditLog(
                admin_user=session['admin_username'],
                action='update_order',
                target_type='order',
                target_id=order.id,
                details=f'Cập nhật đơn #{order.id} · SL {quantity} · {product_type_label(order.product_type)} · {batch_label(new_batch, short=True)}',
                ip_address=request.remote_addr,
            ))
            db.session.commit()
            g.admin_saved = {
                'order_id': order.id,
                'batch_key': new_batch,
                'batch_label': batch_label(new_batch),
                'product_type': order.product_type,
                'accessories': new_acc_ids,
                'accessory_cost_unit': new_acc_cost,
                'accessory_sell_unit': new_acc_sell,
                'sell_unit_price': int(order.sell_unit_price or 0),
                'sell_total': int(order.sell_total or 0),
                'cost_unit_price': int(order.cost_unit_price or 0),
                'cost_total': int(order.cost_total or 0),
                'profit': int(order.profit),
            }
            flash(f'Đã cập nhật đơn hàng #{order.id}.', 'success')
            return redirect(_safe_admin_return(url_for('admin.admin_customer_detail', phone=order.customer_phone)))
        except SQLAlchemyError:
            db.session.rollback()
            flash('Chưa cập nhật được đơn hàng. Vui lòng thử lại.', 'error')

    tier_calc_payload = build_tier_calc_payload([b['key'] for b in batch_options])
    return render_template(
        'admin/order_edit.html',
        page_title=f'Sửa đơn #{order.id}',
        order=order,
        product_types=product_types,
        product_type_label=product_type_label,
        lanyard_accessories=lanyard_accessories,
        lanyard_types=lanyard_types,
        order_accessory_labels=order_accessory_labels,
        order_statuses=ORDER_STATUSES,
        batch_options=batch_options,
        batch_label=batch_label,
        tier_calc_payload=tier_calc_payload,
        return_to=request.args.get('return_to') or url_for('admin.admin_customer_detail', phone=order.customer_phone),
    )


@admin_bp.route('/orders/<order_id>/quick-update', methods=['POST'])
@login_required
def admin_order_quick_update(order_id):
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    order = db.get_or_404(CustomerOrder, order_id)
    product_types = get_product_types()
    tier_categories = get_tier_categories()
    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    old_batch = order.batch_key
    old_ptype = order.product_type
    old_qty = int(order.quantity or 0)
    old_cost_unit = int(order.cost_unit_price or 0)
    old_sell_unit = int(order.sell_unit_price or 0)
    old_sell_total = int(order.sell_total or 0)
    old_acc_cost = int(order.accessory_cost_unit or 0)
    old_acc_sell = int(order.accessory_sell_unit or 0)

    try:
        if 'product_spec' in request.form:
            order.product_spec = (request.form.get('product_spec') or '').strip()[:255]

        if 'product_type' in request.form:
            pt = (request.form.get('product_type') or '').strip()
            if pt in product_types:
                order.product_type = pt

        if 'quantity' in request.form:
            new_qty = _parse_int(request.form.get('quantity'), default=old_qty, min_val=1, max_val=10_000_000)
            if new_qty != old_qty:
                order.quantity = new_qty

        # Resolve lanyard accessories when submitted OR when switching away from a lanyard product type
        acc_submitted = request.form.get('accessories_submitted') == '1' or ('accessories[]' in request.form)
        if acc_submitted or not is_lanyard_product_type(order.product_type):
            raw_accs = request.form.getlist('accessories[]') or request.form.getlist('accessories')
            new_acc_ids, new_acc_cost, new_acc_sell, _acc_names = resolve_order_accessories(raw_accs, order.product_type)
        else:
            new_acc_ids = order.accessory_ids
            new_acc_cost = old_acc_cost
            new_acc_sell = old_acc_sell
        delta_acc_cost = new_acc_cost - old_acc_cost
        delta_acc_sell = new_acc_sell - old_acc_sell
        order.accessories_json = json.dumps(new_acc_ids, ensure_ascii=False)
        order.accessory_cost_unit = new_acc_cost
        order.accessory_sell_unit = new_acc_sell

        # Per-customer selling price -> automatically recalculate order revenue (sell_total) + accessory web delta
        sell_changed = False
        if 'sell_unit_price' in request.form:
            raw_su = request.form.get('sell_unit_price', '').strip()
            if raw_su == '':
                if old_sell_unit != 0 or old_sell_total != 0:
                    sell_changed = True
                order.sell_unit_price = 0
                if 'sell_total' not in request.form:
                    order.sell_total = 0
            else:
                new_su = _parse_int(raw_su, default=old_sell_unit, min_val=0)
                if new_su != old_sell_unit:
                    order.sell_unit_price = new_su
                    order.sell_total = int(order.quantity or 0) * new_su
                    sell_changed = True
                elif delta_acc_sell != 0 and old_sell_unit > 0:
                    order.sell_unit_price = max(0, old_sell_unit + delta_acc_sell)
                    if int(order.quantity or 0) == old_qty and old_sell_total != old_qty * old_sell_unit:
                        order.sell_total = max(0, old_sell_total + int(order.quantity or 0) * delta_acc_sell)
                    else:
                        order.sell_total = int(order.quantity or 0) * order.sell_unit_price
                    sell_changed = True
                elif int(order.quantity or 0) != old_qty and (old_sell_total == old_qty * old_sell_unit or old_sell_total == 0):
                    order.sell_total = int(order.quantity or 0) * new_su
                    sell_changed = True
        else:
            if delta_acc_sell != 0 and old_sell_unit > 0:
                order.sell_unit_price = max(0, old_sell_unit + delta_acc_sell)
                order.sell_total = max(0, old_sell_total + int(order.quantity or 0) * delta_acc_sell)
                sell_changed = True
            elif int(order.quantity or 0) != old_qty and old_sell_unit > 0 and old_sell_total == old_qty * old_sell_unit:
                order.sell_total = int(order.quantity or 0) * old_sell_unit
                sell_changed = True

        if 'sell_total' in request.form:
            raw_st = request.form.get('sell_total', '').strip()
            if raw_st != '':
                new_st = _parse_int(raw_st, default=int(order.sell_total or 0), min_val=0)
                if new_st != int(order.sell_total or 0):
                    sell_changed = True
                order.sell_total = new_st
                if int(order.sell_unit_price or 0) == 0 and int(order.quantity or 0) > 0 and new_st > 0:
                    order.sell_unit_price = round(new_st / int(order.quantity))

        if 'notes' in request.form:
            order.notes = (request.form.get('notes') or '').strip()[:3000]

        if 'batch_key' in request.form:
            bk = request.form.get('batch_key', '').strip()
            if parse_batch_key(bk):
                order.batch_key = bk
                order.manual_batch_override = (bk != default_batch_key(order.order_date))

        price_manually_changed = False
        if 'cost_unit_price' in request.form:
            raw_cu = request.form.get('cost_unit_price', '').strip()
            if raw_cu == '':
                order.cost_unit_price = 0
                order.manual_cost_override = False
            else:
                new_cu = _parse_int(raw_cu, default=old_cost_unit, min_val=0)
                if new_cu != old_cost_unit or request.form.get('force_manual_cost') == '1':
                    order.cost_unit_price = new_cu
                    order.manual_cost_override = True
                    price_manually_changed = True
                elif delta_acc_cost != 0 and order.manual_cost_override:
                    order.cost_unit_price = max(0, old_cost_unit + delta_acc_cost)

        if 'vat_status' in request.form:
            order.vat_status = (request.form.get('vat_status') or '').strip()[:60]

        if 'cost_extra' in request.form:
            order.cost_extra = _parse_int(request.form.get('cost_extra'), default=0, min_val=0)

        if 'order_status' in request.form:
            st = request.form.get('order_status', '').strip()
            if st in ORDER_STATUSES:
                order.order_status = st

        if 'toggle_supplier_paid' in request.form:
            order.supplier_paid = not bool(order.supplier_paid)
        elif 'supplier_paid' in request.form:
            order.supplier_paid = request.form.get('supplier_paid') == '1'

        if request.form.get('unlock_auto_cost') == '1':
            order.manual_cost_override = False

        if (
            order.product_type != old_ptype
            and not order.manual_cost_override
            and not price_manually_changed
            and order.product_type not in tier_categories
        ):
            order.cost_unit_price = new_acc_cost

        order.cost_total = int(order.quantity or 0) * int(order.cost_unit_price or 0) + int(order.cost_extra or 0)
        order.updated_at = vietnam_now()
        order.updated_by = session['admin_username']

        db.session.flush()
        recalculate_batch_costs(order.batch_key, include_manual=False)
        if old_batch != order.batch_key:
            recalculate_batch_costs(old_batch, include_manual=False)

        ptype_short = product_type_label(order.product_type, short=True)
        record_audit(
            'quick_update_order',
            'order',
            order.id,
            f'Chỉnh nhanh đơn #{order.id} ({ptype_short} · {batch_label(order.batch_key, short=True)})',
        )
        db.session.commit()
        g.admin_saved = {
            'order_id': order.id,
            'batch_key': order.batch_key,
            'product_type': order.product_type,
            'accessories': new_acc_ids,
            'accessory_cost_unit': new_acc_cost,
            'accessory_sell_unit': new_acc_sell,
            'sell_unit_price': int(order.sell_unit_price or 0),
            'sell_total': int(order.sell_total or 0),
            'cost_unit_price': int(order.cost_unit_price or 0),
            'cost_total': int(order.cost_total or 0),
            'profit': int(order.profit),
            'supplier_paid': bool(order.supplier_paid),
        }
        profit_note = ''
        if int(order.sell_total or 0) > 0:
            sign = '+' if order.profit >= 0 else ''
            margin = round((order.profit / order.sell_total) * 100, 1)
            profit_note = f' · Doanh thu {int(order.sell_total):,} đ · Lãi {sign}{int(order.profit):,} đ ({margin}%)'
        if order.product_type != old_ptype and order.product_type not in tier_categories and int(order.cost_unit_price or 0) == 0:
            flash(f'Đã đổi đơn #{order.id} sang {ptype_short}{profit_note}. Nhóm này cần nhập đơn giá tay.', 'success')
        elif order.product_type != old_ptype:
            flash(f'Đã đổi đơn #{order.id} sang {ptype_short} ({int(order.cost_unit_price):,} đ/cái{profit_note}) và tính lại giá cụm.', 'success')
        elif sell_changed or delta_acc_cost != 0 or delta_acc_sell != 0:
            flash(f'Đã lưu đơn #{order.id} (nhập {int(order.cost_unit_price):,} đ/cái{profit_note}).', 'success')
        else:
            flash(f'Đã cập nhật đơn #{order.id}.', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể cập nhật nhanh đơn hàng.', 'error')

    return redirect(return_to)


@admin_bp.route('/orders/<order_id>/delete', methods=['POST'])
@login_required
def admin_order_delete(order_id):
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    order = db.get_or_404(CustomerOrder, order_id)
    fallback = url_for('admin.admin_customer_detail', phone=order.customer_phone)
    return_to = _safe_admin_return(fallback)
    bkey = order.batch_key
    try:
        db.session.delete(order)
        db.session.flush()
        recalculate_batch_costs(bkey, include_manual=False)
        record_audit('delete_order', 'order', order_id, f'Xóa đơn #{order_id}')
        db.session.commit()
        g.admin_saved = {'order_id': order_id, 'batch_key': bkey, 'deleted': True}
        flash(f'Đã xóa đơn hàng #{order_id} và tính lại cụm {batch_label(bkey, short=True)}.', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể xóa đơn hàng.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-batches/recalculate', methods=['POST'])
@login_required
def admin_batch_recalculate():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    batch_key = (request.form.get('batch_key') or '').strip()
    include_manual = request.form.get('include_manual') == '1'
    ym = (request.form.get('month') or '').strip()

    try:
        if batch_key == 'all':
            y, m = parse_year_month(ym)
            for b in month_batches(y, m):
                recalculate_batch_costs(b['key'], include_manual=include_manual)
            label = f'cả tháng {m:02d}/{y}'
        elif parse_batch_key(batch_key):
            recalculate_batch_costs(batch_key, include_manual=include_manual)
            label = batch_label(batch_key, short=True)
        else:
            flash('Cụm tính giá không hợp lệ.', 'error')
            return redirect(return_to)

        record_audit('recalculate_batch_costs', 'supplier_batch', batch_key, f'Tính lại giá nhập cho {label}')
        db.session.commit()
        flash(f'Đã tính lại đơn giá nhập theo tổng số lượng in của {label}.', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa tính lại được giá nhập. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-batches/autofill-sell-prices', methods=['POST'])
@login_required
def admin_batch_autofill_sell_prices():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    batch_key = (request.form.get('batch_key') or '').strip()
    ym = (request.form.get('month') or '').strip()

    try:
        if batch_key == 'all' or not batch_key:
            y, m = parse_year_month(ym)
            q = CustomerOrder.query.filter(
                CustomerOrder.batch_key.like(f'{y:04d}-{m:02d}-C%'),
                CustomerOrder.order_status != 'Đã hủy',
            )
            label = f'tháng {m:02d}/{y}'
        elif parse_batch_key(batch_key):
            q = CustomerOrder.query.filter_by(batch_key=batch_key).filter(
                CustomerOrder.order_status != 'Đã hủy'
            )
            label = batch_label(batch_key, short=True)
        else:
            flash('Cụm tính giá không hợp lệ.', 'error')
            return redirect(return_to)

        orders = q.all()
        updated = autofill_missing_sell_prices(orders)
        record_audit(
            'autofill_sell_prices',
            'supplier_batch',
            batch_key or ym,
            f'Tự điền giá bán web cho {updated} đơn trống trong {label}',
        )
        db.session.commit()
        g.admin_saved = {'updated_orders': updated}
        if updated > 0:
            flash(f'Đã tự điền giá bán theo bảng giá web (+ phụ kiện) cho {updated} đơn còn trống trong {label}.', 'success')
        else:
            flash(f'Không có đơn trống nào khớp bảng giá web trong {label} (các đơn đã có giá bán được giữ nguyên).', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa tự điền được giá bán. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-batches/apply-rate', methods=['POST'])
@login_required
def admin_batch_apply_rate():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    batch_key = (request.form.get('batch_key') or '').strip()
    product_type = (request.form.get('product_type') or 'lanyard').strip()
    unit_price = _parse_int(request.form.get('unit_price'), default=-1, min_val=-1)

    if not parse_batch_key(batch_key):
        flash('Hãy chọn 1 cụm tuần cụ thể để áp đồng giá nhập.', 'error')
        return redirect(return_to)
    if unit_price < 0:
        flash('Vui lòng nhập đơn giá nhập hợp lệ (VNĐ).', 'error')
        return redirect(return_to)
    if product_type != 'all' and product_type not in get_product_types():
        flash('Loại sản phẩm không hợp lệ.', 'error')
        return redirect(return_to)

    try:
        count = apply_manual_batch_rate(batch_key, product_type, unit_price, include_manual=True)
        record_audit(
            'apply_batch_rate',
            'supplier_batch',
            batch_key,
            f'Áp đồng giá nhập {unit_price:,} đ cho {count} đơn ({product_type}) trong {batch_key}',
        )
        db.session.commit()
        flash(f'Đã áp đơn giá nhập {unit_price:,.0f} đ cho {count} đơn trong {batch_label(batch_key, short=True)}.', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa áp dụng được đơn giá nhập.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-batches/mark-paid', methods=['POST'])
@login_required
def admin_batch_mark_paid():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    batch_key = (request.form.get('batch_key') or '').strip()
    paid_val = request.form.get('paid_state', '1') == '1'
    ym = (request.form.get('month') or '').strip()

    try:
        if batch_key == 'all':
            y, m = parse_year_month(ym)
            q = CustomerOrder.query.filter(
                CustomerOrder.batch_key.like(f'{y:04d}-{m:02d}-C%'),
                CustomerOrder.order_status != 'Đã hủy',
            )
            label = f'tháng {m:02d}/{y}'
        elif parse_batch_key(batch_key):
            q = CustomerOrder.query.filter(
                CustomerOrder.batch_key == batch_key,
                CustomerOrder.order_status != 'Đã hủy',
            )
            label = batch_label(batch_key, short=True)
        else:
            flash('Cụm kỳ không hợp lệ.', 'error')
            return redirect(return_to)

        updated = q.update({CustomerOrder.supplier_paid: paid_val, CustomerOrder.updated_at: vietnam_now()}, synchronize_session=False)
        record_audit('batch_mark_paid', 'supplier_batch', batch_key, f'Đánh dấu {"đã TT" if paid_val else "chưa TT"} NCC cho {updated} đơn')
        db.session.commit()
        flash(f'Đã cập nhật trạng thái {"Đã thanh toán NCC" if paid_val else "Chưa thanh toán NCC"} cho {updated} đơn ({label}).', 'success')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể cập nhật trạng thái thanh toán NCC.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-tiers/update', methods=['POST'])
@login_required
def admin_supplier_tiers_update():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    category = (request.form.get('category') or '').strip()
    if category not in get_tier_categories():
        flash('Nhóm sản phẩm bảng giá nhập không hợp lệ.', 'error')
        return redirect(return_to)

    mins = request.form.getlist('min_qty[]')
    maxs = request.form.getlist('max_qty[]')
    prices = request.form.getlist('unit_price[]')
    rows = []
    for mn, mx, pr in zip(mins, maxs, prices):
        qmin = _parse_int(mn, default=0, min_val=1)
        qmax = _parse_int(mx, default=9999999, min_val=qmin)
        uprice = _parse_int(pr, default=0, min_val=0)
        if qmin >= 1 and uprice >= 0:
            rows.append((qmin, max(qmin, qmax), uprice))

    if not rows:
        flash('Cần ít nhất 1 bậc số lượng hợp lệ.', 'error')
        return redirect(return_to)

    rows.sort(key=lambda r: r[0])
    apply_to_manual = request.form.get('apply_to_manual') == '1'
    try:
        SupplierCostTier.query.filter_by(category=category).delete(synchronize_session=False)
        for qmin, qmax, uprice in rows:
            db.session.add(SupplierCostTier(category=category, min_qty=qmin, max_qty=qmax, unit_price=uprice))
        if 'custom_sell_price' in request.form and category in get_custom_category_keys():
            update_custom_category_sell_price(
                category, _parse_int(request.form.get('custom_sell_price'), default=0, min_val=0)
            )
        db.session.flush()

        affected_batches = [
            row[0] for row in db.session.query(CustomerOrder.batch_key).filter(
                CustomerOrder.product_type == category,
                CustomerOrder.order_status != 'Đã hủy',
            ).distinct().all()
            if row[0]
        ]
        updated_orders = 0
        for bk in affected_batches:
            res = recalculate_batch_costs(bk, include_manual=apply_to_manual, only_category=category)
            updated_orders += res.get(category, {}).get('updated', 0)

        manual_remaining = CustomerOrder.query.filter(
            CustomerOrder.product_type == category,
            CustomerOrder.order_status != 'Đã hủy',
            CustomerOrder.manual_cost_override.is_(True),
        ).count()

        cat_label = product_type_label(category)
        record_audit(
            'update_supplier_tiers',
            'setting',
            f'supplier_tiers:{category}',
            f'Cập nhật {len(rows)} bậc giá nhập cho {cat_label} · tự tính lại {updated_orders} đơn',
        )
        db.session.commit()
        g.admin_saved = {
            'category': category,
            'tiers_count': len(rows),
            'updated_orders': updated_orders,
            'manual_remaining': manual_remaining,
        }
        if manual_remaining > 0:
            flash(
                f'Đã lưu bảng giá nhập {cat_label} ({len(rows)} bậc) và tự động tính lại {updated_orders} đơn. Còn {manual_remaining} đơn đang khóa giá tay (tích "Áp luôn đơn giá tay" nếu muốn áp lên toàn bộ).',
                'success',
            )
        else:
            flash(
                f'Đã lưu bảng giá nhập {cat_label} ({len(rows)} bậc) và tự động tính lại {updated_orders} đơn theo tổng SL từng tuần.',
                'success',
            )
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể lưu bảng giá nhập.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-types/add', methods=['POST'])
@login_required
def admin_supplier_type_add():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    name = (request.form.get('name') or '').strip()
    short_label = (request.form.get('short_label') or '').strip()
    default_price = _parse_int(request.form.get('default_price'), default=0, min_val=0)
    default_sell_price = _parse_int(request.form.get('default_sell_price'), default=0, min_val=0)
    color = (request.form.get('color') or '').strip()

    try:
        entry = create_custom_supplier_category(
            name=name,
            short_label=short_label,
            default_price=default_price,
            color=color,
            default_sell_price=default_sell_price,
        )
        record_audit(
            'add_supplier_product_type',
            'setting',
            f'supplier_type:{entry["key"]}',
            f'Thêm loại sản phẩm xưởng "{entry["label"]}" ({entry["short"]}) · nhập {default_price:,} đ · bán {default_sell_price:,} đ',
        )
        db.session.commit()
        g.admin_saved = {
            'category': entry['key'],
            'label': entry['label'],
            'short': entry['short'],
            'color': entry['color'],
            'default_price': default_price,
            'default_sell_price': default_sell_price,
        }
        if default_price > 0:
            sell_txt = f' · bán mặc định {default_sell_price:,} đ' if default_sell_price > 0 else ''
            flash(
                f'Đã thêm "{entry["label"]}" (nhập {default_price:,} đ{sell_txt}) vào bảng giá xưởng và đồng bộ vào nút phân loại khi nhập đơn.',
                'success',
            )
        else:
            flash(
                f'Đã thêm "{entry["label"]}" vào bảng giá xưởng và đồng bộ vào nút phân loại khi nhập đơn. Hãy nhập bậc giá nhập cho nhóm mới.',
                'success',
            )
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể thêm loại sản phẩm mới. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-types/delete', methods=['POST'])
@login_required
def admin_supplier_type_delete():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    category = (request.form.get('category') or '').strip()

    try:
        existing_orders = CustomerOrder.query.filter_by(product_type=category).count()
        removed = delete_custom_supplier_category(category)
        record_audit(
            'delete_supplier_product_type',
            'setting',
            f'supplier_type:{category}',
            f'Xóa loại sản phẩm xưởng "{removed["label"]}" (giữ nguyên tên trên {existing_orders} đơn cũ)',
        )
        db.session.commit()
        g.admin_saved = {
            'deleted_category': category,
            'deleted_label': removed['label'],
            'existing_orders': existing_orders,
        }
        if existing_orders > 0:
            flash(
                f'Đã ẩn loại "{removed["label"]}" khỏi bảng giá & danh sách nhập mới (vẫn giữ nguyên nhãn và giá trên {existing_orders} đơn lịch sử).',
                'success',
            )
        else:
            flash(f'Đã xóa loại sản phẩm "{removed["label"]}" khỏi bảng giá xưởng và bảng phân loại.', 'success')
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể xóa loại sản phẩm này. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-accessories/update', methods=['POST'])
@login_required
def admin_supplier_accessories_update():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    cost_map = {}
    custom_web_map = {}
    for key, val in request.form.items():
        if key.startswith('acc_cost_'):
            aid = key[len('acc_cost_'):].strip()
            if aid:
                cost_map[aid] = _parse_int(val, default=0, min_val=0)
        elif key.startswith('acc_web_'):
            aid = key[len('acc_web_'):].strip()
            if aid:
                custom_web_map[aid] = _parse_int(val, default=0, min_val=0)

    try:
        cnt = update_supplier_accessory_costs(cost_map, custom_web_map)
        recalced = recalculate_orders_using_accessories()
        record_audit(
            'update_supplier_accessories',
            'setting',
            'supplier_accessory_costs',
            f'Cập nhật giá phụ kiện xưởng ({cnt} mục) · tự tính lại {recalced} đơn có phụ kiện',
        )
        db.session.commit()
        g.admin_saved = {'updated_accessories': cnt, 'updated_orders': recalced}
        flash(
            f'Đã lưu bảng giá phụ kiện xưởng ({cnt} mục) và tự tính lại {recalced} đơn dây có phụ kiện.',
            'success',
        )
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể lưu giá phụ kiện xưởng. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-accessories/add', methods=['POST'])
@login_required
def admin_supplier_accessory_add():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    name = (request.form.get('name') or '').strip()
    supplier_price = _parse_int(request.form.get('supplier_price'), default=0, min_val=0)
    web_price = _parse_int(request.form.get('web_price'), default=0, min_val=0)

    try:
        entry = create_custom_lanyard_accessory(name=name, supplier_price=supplier_price, web_price=web_price)
        record_audit(
            'add_supplier_accessory',
            'setting',
            f'supplier_accessory:{entry["id"]}',
            f'Thêm phụ kiện dây "{entry["name"]}" (Xưởng {supplier_price:,} đ · Web {web_price:,} đ)',
        )
        db.session.commit()
        g.admin_saved = {'accessory_id': entry['id'], 'name': entry['name'], 'supplier_price': supplier_price, 'web_price': web_price}
        flash(
            f'Đã thêm phụ kiện "{entry["name"]}" (Xưởng +{supplier_price:,} đ · Web +{web_price:,} đ) vào bảng chọn khi nhập dây.',
            'success',
        )
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể thêm phụ kiện mới. Vui lòng thử lại.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-accessories/delete', methods=['POST'])
@login_required
def admin_supplier_accessory_delete():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    return_to = _safe_admin_return(url_for('admin.admin_supplier_batches'))
    acc_id = (request.form.get('accessory_id') or '').strip()
    try:
        removed = delete_custom_lanyard_accessory(acc_id)
        record_audit(
            'delete_supplier_accessory',
            'setting',
            f'supplier_accessory:{acc_id}',
            f'Xóa phụ kiện dây tùy chỉnh "{removed["name"]}"',
        )
        db.session.commit()
        g.admin_saved = {'deleted_accessory': acc_id}
        flash(f'Đã xóa phụ kiện "{removed["name"]}" khỏi danh sách chọn mới.', 'success')
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        flash('Không thể xóa phụ kiện này.', 'error')
    return redirect(return_to)


@admin_bp.route('/supplier-batches/export-excel')
@login_required
def admin_supplier_export_excel():
    year, month = parse_year_month(request.args.get('month'))
    ym_str = f'{year:04d}-{month:02d}'
    scope = (request.args.get('scope') or 'month').strip()
    raw_batch = (request.args.get('batch') or 'all').strip()
    mode = (request.args.get('mode') or 'supplier').strip()
    if mode not in ('supplier', 'full'):
        mode = 'supplier'

    year_months_summary = None
    if scope == 'year':
        raw_y = (request.args.get('year') or '').strip()
        exp_year = int(raw_y) if (raw_y.isdigit() and 2000 <= int(raw_y) <= 2100) else year
        orders = CustomerOrder.query.filter(
            CustomerOrder.batch_key.like(f'{exp_year:04d}-%')
        ).order_by(CustomerOrder.batch_key.asc(), CustomerOrder.order_date.asc(), CustomerOrder.id.asc()).all()
        period_title = f'Cả năm {exp_year}'
        fname_slug = f'Nam_{exp_year}'
        year_months_summary = yearly_archive_navigation(exp_year, 1)['months_12']
    elif raw_batch != 'all' and parse_batch_key(raw_batch):
        orders = CustomerOrder.query.filter_by(batch_key=raw_batch).order_by(
            CustomerOrder.order_date.asc(), CustomerOrder.id.asc()
        ).all()
        period_title = batch_label(raw_batch)
        fname_slug = raw_batch
    else:
        orders = CustomerOrder.query.filter(
            CustomerOrder.batch_key.like(f'{ym_str}-C%')
        ).order_by(CustomerOrder.batch_key.asc(), CustomerOrder.order_date.asc(), CustomerOrder.id.asc()).all()
        period_title = f'Tháng {month:02d}/{year}'
        fname_slug = ym_str

    origin = request.url_root.rstrip('/')
    xlsx_bytes = generate_supplier_settlement_xlsx(
        orders, period_title, origin, mode=mode, year_months_summary=year_months_summary
    )
    prefix = 'TagLuxe_DoiSoatNCC' if mode == 'supplier' else 'TagLuxe_BaoCaoNoiBo'
    filename = f'{prefix}_{fname_slug}.xlsx'
    record_audit('export_supplier_excel', 'supplier_batch', fname_slug, f'Xuất Excel ({mode}) {period_title}')

    resp = Response(
        xlsx_bytes,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-cache, no-store, must-revalidate'
    return resp
