"""Admin workspace for creating, saving, converting, and exporting Quotations, Contracts, and Handover Records."""
import json
import uuid
from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError

from backend.admin.order_services import build_tier_calc_payload, order_accessory_labels, product_type_label
from backend.admin.routes import admin_bp, login_required, record_audit, validate_csrf
from backend.database import db
from backend.models import BusinessDocument, CustomerOrder, CustomerProfile, Quote
from backend.security import rate_limit
from backend.services.business_docs import (
    DEFAULT_CONTRACT_TERMS,
    DEFAULT_HANDOVER_TERMS,
    DOC_TYPE_META,
    generate_document_docx_bytes,
    generate_document_pdf_bytes,
    get_issuer_config,
    normalize_document_payload,
    suggest_doc_number,
)
from backend.services.company_lookup import lookup_vietnam_company
from backend.services.quote_pdf import _default_item_description, _parse_quote_date
from backend.services.settings_storage import read_setting, write_setting
from backend.time_utils import vietnam_now


def _saved_issuer() -> dict:
    try:
        return get_issuer_config(read_setting('business_document_issuer'))
    except Exception:
        return get_issuer_config()


def _generate_doc_id(doc_type: str) -> str:
    prefix = DOC_TYPE_META.get(doc_type, DOC_TYPE_META['quote'])['prefix']
    stamp = vietnam_now().strftime('%y%m%d')
    return f'{prefix}{stamp}-{uuid.uuid4().hex[:4].upper()}'


def _parse_document_form(form) -> dict:
    names = form.getlist('item_name[]')
    units = form.getlist('item_unit[]')
    qtys = form.getlist('item_qty[]')
    prices = form.getlist('item_unit_price[]')
    descs = form.getlist('item_desc[]')
    conds = form.getlist('item_condition[]')

    items = []
    for idx, raw_name in enumerate(names):
        name = (raw_name or '').strip()
        if not name:
            continue
        items.append({
            'name': name,
            'unit': (units[idx] if idx < len(units) else 'Cái').strip() or 'Cái',
            'quantity': qtys[idx] if idx < len(qtys) else 1,
            'unit_price': prices[idx] if idx < len(prices) else 0,
            'description': descs[idx] if idx < len(descs) else '',
            'condition': conds[idx] if idx < len(conds) else '',
        })

    raw_vat_rate = (form.get('vat_rate') or '').strip()
    if form.get('include_vat_present') == '1':
        include_vat = form.get('include_vat') == '1'
    else:
        include_vat = raw_vat_rate not in ('', '0', '0.0')

    include_nda = (form.get('include_nda') == '1') if form.get('include_nda_present') == '1' else True
    show_prices = (form.get('show_prices') == '1') if form.get('show_prices_present') == '1' else True

    raw = {
        'doc_type': form.get('doc_type', 'quote'),
        'doc_number': form.get('doc_number', ''),
        'doc_date': form.get('doc_date', ''),
        'customer_name': form.get('customer_name', ''),
        'customer_address': form.get('customer_address', ''),
        'customer_rep': form.get('customer_rep', ''),
        'customer_rep_title': form.get('customer_rep_title', ''),
        'customer_tax_code': form.get('customer_tax_code', ''),
        'customer_phone': form.get('customer_phone', ''),
        'delivery_address': form.get('delivery_address', ''),
        'receiver_name': form.get('receiver_name', ''),
        'receiver_phone': form.get('receiver_phone', ''),
        'contract_ref': form.get('contract_ref', ''),
        'lead_time': form.get('lead_time', ''),
        'validity_days': form.get('validity_days', 60),
        'payment_method': form.get('payment_method', 'Chuyển khoản'),
        'work_summary': form.get('work_summary', ''),
        'quality_requirement': form.get('quality_requirement', ''),
        'delivery_lead_time': form.get('delivery_lead_time', ''),
        'payment_terms': form.get('payment_terms', ''),
        'copies_text': form.get('copies_text', ''),
        'include_nda': include_nda,
        'show_prices': show_prices,
        'acceptance_status': form.get('acceptance_status', ''),
        'handover_notes': form.get('handover_notes', ''),
        'discount_pct': form.get('discount_pct', 0),
        'discount_amount': form.get('discount_amount', 0),
        'include_vat': include_vat,
        'vat_rate': raw_vat_rate if include_vat else 0,
        'source_quote_id': form.get('source_quote_id', ''),
        'source_order_id': form.get('source_order_id', ''),
        'parent_doc_id': form.get('parent_doc_id', ''),
        'items': items,
    }
    for k in (
        'company_name', 'contract_company_name', 'representative', 'representative_title',
        'address', 'tax_code', 'phone', 'bank_account_name', 'bank_account_number',
        'bank_name', 'city', 'department', 'sender_name', 'sender_phone',
    ):
        fk = f'issuer_{k}'
        if form.get(fk):
            raw[fk] = form.get(fk)
    return normalize_document_payload(raw, issuer_defaults=_saved_issuer())


def _default_blank_doc(doc_type: str, issuer: dict) -> dict:
    today = vietnam_now().date()
    return {
        'doc_type': doc_type if doc_type in DOC_TYPE_META else 'quote',
        'doc_number': '',
        'doc_date': today.isoformat(),
        'customer_name': '',
        'customer_address': '',
        'customer_rep': '',
        'customer_rep_title': '',
        'customer_tax_code': '',
        'customer_phone': '',
        'delivery_address': '',
        'receiver_name': '',
        'receiver_phone': '',
        'contract_ref': '',
        'lead_time': '5 ngày kể từ ngày nhận cọc (không tính chủ nhật và ngày lễ).',
        'validity_days': 60,
        'payment_method': 'Chuyển khoản',
        'work_summary': '',
        'quality_requirement': DEFAULT_CONTRACT_TERMS['quality_requirement'],
        'delivery_lead_time': DEFAULT_CONTRACT_TERMS['delivery_lead_time'],
        'payment_terms': DEFAULT_CONTRACT_TERMS['payment_terms'],
        'copies_text': DEFAULT_CONTRACT_TERMS['copies_text'],
        'include_nda': True,
        'show_prices': True,
        'acceptance_status': DEFAULT_HANDOVER_TERMS['acceptance_status'],
        'handover_notes': '',
        'discount_pct': 0,
        'discount_amount': 0,
        'include_vat': True,
        'vat_rate': 10,
        'items': [{
            'name': 'Dây đeo thẻ',
            'unit': 'Cái',
            'quantity': 100,
            'unit_price': 19000,
            'description': ['Chất liệu: Lụa satin.', 'Gia công: 1 móc kim loại.', 'In: 2 mặt.', 'Kích thước: 2x90cm.'],
            'condition': 'Đủ SL, đạt chuẩn',
        }],
        'issuer': issuer,
        'source_quote_id': '',
        'source_order_id': '',
        'parent_doc_id': '',
    }


def _prefill_from_quote(quote: Quote, doc_type: str, issuer: dict) -> dict:
    profile = db.session.get(CustomerProfile, quote.phone) if quote.phone else None
    doc = _default_blank_doc(doc_type, issuer)
    company = (getattr(quote, 'company', '') or '').strip() or (profile.company.strip() if profile and profile.company else '')
    doc['customer_name'] = company or quote.customer_name or ''
    doc['customer_rep'] = quote.customer_name or '' if company else ''
    doc['customer_phone'] = quote.phone or ''
    addr = (getattr(quote, 'delivery_address', '') or '').strip() or (profile.address.strip() if profile and profile.address else '')
    doc['customer_address'] = addr
    doc['delivery_address'] = addr
    doc['receiver_name'] = quote.customer_name or ''
    doc['receiver_phone'] = quote.phone or ''
    q_dict = quote.to_dict()
    inferred_rate = int(q_dict.get('vat_rate') or 10) if quote.include_vat else 0
    doc['include_vat'] = bool(quote.include_vat)
    doc['vat_rate'] = inferred_rate
    doc['source_quote_id'] = quote.id

    qty = max(1, int(quote.quantity or 1))
    total_stored = int(quote.total_price or 0)
    unit_stored = int(quote.unit_price or 0)
    vat_stored = int(getattr(quote, 'vat_amount', 0) or 0)
    vat_factor = 1.0 + ((inferred_rate or 10) / 100.0)
    if quote.include_vat and vat_stored > 0 and total_stored > vat_stored:
        subtotal_stored = total_stored - vat_stored
        unit_price = unit_stored if (unit_stored > 0 and abs(unit_stored * qty - subtotal_stored) <= qty) else int(round(subtotal_stored / qty))
    elif quote.include_vat and unit_stored > 0 and abs(round(unit_stored * qty * vat_factor) - total_stored) <= qty:
        unit_price = unit_stored
    elif quote.include_vat and total_stored > 0:
        unit_price = int(round((total_stored / vat_factor) / qty))
    else:
        unit_price = unit_stored or int(round(total_stored / qty))

    desc = _default_item_description(quote.category or 'Dây đeo thẻ', specs=quote.specs or '', notes=quote.notes or '')
    accs = q_dict.get('accessories') or []
    if accs:
        desc = list(desc) + [f'Phụ kiện đi kèm: {", ".join(str(a) for a in accs)}']

    doc['items'] = [{
        'name': quote.category or 'Dây đeo thẻ',
        'unit': 'Bộ' if 'combo' in (quote.category or '').lower() else 'Cái',
        'quantity': qty,
        'unit_price': unit_price,
        'description': desc,
        'condition': 'Đủ SL, đạt chuẩn',
    }]
    doc['work_summary'] = f'In ấn & cung cấp {quote.category or "dây đeo thẻ"}'
    doc['doc_number'] = suggest_doc_number(doc['doc_type'], doc['customer_name'], vietnam_now().date())
    return doc


def _prefill_from_order(order: CustomerOrder, doc_type: str, issuer: dict) -> dict:
    profile = db.session.get(CustomerProfile, order.customer_phone) if order.customer_phone else None
    doc = _default_blank_doc(doc_type, issuer)
    company = (profile.company.strip() if profile and profile.company else '')
    doc['customer_name'] = company or order.customer_name or ''
    doc['customer_rep'] = order.customer_name or '' if company else ''
    doc['customer_phone'] = order.customer_phone or ''
    addr = (profile.address.strip() if profile and profile.address else '')
    doc['customer_address'] = addr
    doc['delivery_address'] = addr
    doc['receiver_name'] = order.customer_name or ''
    doc['receiver_phone'] = order.customer_phone or ''
    vat_str = (order.vat_status or '').lower()
    if '8%' in vat_str:
        doc['include_vat'], doc['vat_rate'] = True, 8
    elif '10%' in vat_str or 'vat' in vat_str or 'hđ' in vat_str:
        doc['include_vat'], doc['vat_rate'] = True, 10
    else:
        doc['include_vat'], doc['vat_rate'] = False, 0
    doc['source_order_id'] = order.id
    doc['source_quote_id'] = order.quote_id or ''

    item_name = product_type_label(order.product_type)
    desc = _default_item_description(item_name, specs=order.product_spec or '', notes=order.notes or '')
    order_accs = order_accessory_labels(order)
    if order_accs:
        desc = list(desc) + [f'Phụ kiện: {", ".join(order_accs)}.']
    doc['items'] = [{
        'name': item_name,
        'unit': 'Cái',
        'quantity': max(1, int(order.quantity or 1)),
        'unit_price': max(0, int(order.sell_unit_price or 0)),
        'description': desc,
        'condition': 'Đủ SL, đạt chuẩn',
    }]
    doc['work_summary'] = f'In ấn & cung cấp {item_name}'
    doc['doc_number'] = suggest_doc_number(doc['doc_type'], doc['customer_name'], vietnam_now().date())
    return doc


@admin_bp.route('/documents')
@login_required
def admin_documents():
    issuer = _saved_issuer()
    req_tab = (request.args.get('tab') or 'quote').strip().lower()
    if req_tab not in DOC_TYPE_META:
        req_tab = 'quote'

    editing_doc_id = ''
    initial_doc = _default_blank_doc(req_tab, issuer)

    doc_id = (request.args.get('doc_id') or '').strip()
    convert_from = (request.args.get('convert_from') or '').strip()
    convert_to = (request.args.get('to') or '').strip().lower()
    from_quote = (request.args.get('from_quote') or '').strip()
    from_order = (request.args.get('from_order') or '').strip()

    if doc_id:
        existing = db.session.get(BusinessDocument, doc_id)
        if existing:
            editing_doc_id = existing.id
            initial_doc = {**initial_doc, **existing.payload}
            initial_doc['doc_type'] = existing.doc_type
            req_tab = existing.doc_type
    elif convert_from and convert_to in DOC_TYPE_META:
        src = db.session.get(BusinessDocument, convert_from)
        if src:
            today = vietnam_now().date()
            initial_doc = {**initial_doc, **src.payload}
            initial_doc['doc_type'] = convert_to
            initial_doc['doc_date'] = today.isoformat()
            initial_doc['parent_doc_id'] = src.id
            if src.doc_type == 'contract' and convert_to == 'handover':
                initial_doc['contract_ref'] = src.doc_number
            elif not initial_doc.get('contract_ref') and src.doc_number and convert_to == 'handover':
                initial_doc['contract_ref'] = src.doc_number
            initial_doc['doc_number'] = suggest_doc_number(convert_to, initial_doc.get('customer_name', ''), today)
            req_tab = convert_to
    elif from_quote:
        q_obj = db.session.get(Quote, from_quote)
        if q_obj:
            initial_doc = _prefill_from_quote(q_obj, req_tab, issuer)
    elif from_order:
        o_obj = db.session.get(CustomerOrder, from_order)
        if o_obj:
            initial_doc = _prefill_from_order(o_obj, req_tab, issuer)

    # Filter saved history
    filter_type = (request.args.get('type') or 'all').strip().lower()
    search_q = (request.args.get('q') or '').strip()
    q_hist = BusinessDocument.query
    if filter_type in DOC_TYPE_META:
        q_hist = q_hist.filter(BusinessDocument.doc_type == filter_type)
    if search_q:
        q_hist = q_hist.filter(or_(
            BusinessDocument.customer_name.icontains(search_q, autoescape=True),
            BusinessDocument.doc_number.icontains(search_q, autoescape=True),
            BusinessDocument.customer_phone.contains(search_q, autoescape=True),
            BusinessDocument.id.icontains(search_q, autoescape=True),
        ))
    saved_docs = q_hist.order_by(BusinessDocument.updated_at.desc(), BusinessDocument.created_at.desc()).limit(60).all()

    doc_counts = {
        'all': BusinessDocument.query.count(),
        'quote': BusinessDocument.query.filter_by(doc_type='quote').count(),
        'contract': BusinessDocument.query.filter_by(doc_type='contract').count(),
        'handover': BusinessDocument.query.filter_by(doc_type='handover').count(),
    }

    # Quick import pools
    customers_quick = [
        {
            'phone': c.phone,
            'name': c.customer_name or '',
            'company': c.company or '',
            'address': c.address or '',
        }
        for c in CustomerProfile.query.order_by(CustomerProfile.updated_at.desc()).limit(80).all()
    ]
    quotes_quick = [
        {
            'id': q.id,
            'label': f'#{q.id} · {q.company or q.customer_name} · {q.quantity} {q.category}',
            'customer_name': q.company or q.customer_name or '',
            'rep': q.customer_name or '' if q.company else '',
            'phone': q.phone or '',
            'address': q.delivery_address or '',
            'category': q.category or 'Dây đeo thẻ',
            'quantity': int(q.quantity or 1),
            'unit_price': int(q.unit_price or 0),
            'total_price': int(q.total_price or 0),
            'include_vat': bool(q.include_vat),
            'vat_amount': int(getattr(q, 'vat_amount', 0) or 0),
            'vat_rate': int(q.to_dict().get('vat_rate') or 10) if q.include_vat else 0,
            'specs': q.specs or '',
            'accessories': q.to_dict().get('accessories') or [],
            'notes': q.notes or '',
        }
        for q in Quote.query.order_by(Quote.created_at.desc()).limit(40).all()
    ]
    orders_quick = [
        {
            'id': o.id,
            'label': f'#{o.id} · {o.customer_name} · {o.quantity} {product_type_label(o.product_type, short=True)}',
            'customer_name': o.customer_name or '',
            'phone': o.customer_phone or '',
            'product_name': product_type_label(o.product_type),
            'spec': o.product_spec or '',
            'accessories': order_accessory_labels(o),
            'quantity': int(o.quantity or 1),
            'unit_price': int(o.sell_unit_price or 0),
            'vat_status': o.vat_status or '',
            'notes': o.notes or '',
        }
        for o in CustomerOrder.query.filter(CustomerOrder.order_status != 'Đã hủy').order_by(CustomerOrder.order_date.desc(), CustomerOrder.created_at.desc()).limit(40).all()
    ]

    tier_payload = build_tier_calc_payload()

    return render_template(
        'admin/documents.html',
        page_title='Báo giá · Hợp đồng · Bàn giao',
        active_tab=req_tab,
        editing_doc_id=editing_doc_id,
        initial_doc=initial_doc,
        issuer_defaults=issuer,
        doc_type_meta=DOC_TYPE_META,
        saved_docs=saved_docs,
        doc_counts=doc_counts,
        filter_type=filter_type,
        search_q=search_q,
        customers_quick=customers_quick,
        quotes_quick=quotes_quick,
        orders_quick=orders_quick,
        pricing_payload={
            'web_sell_tiers': tier_payload.get('web_sell_tiers', {}),
            'custom_sell_prices': tier_payload.get('custom_sell_prices', {}),
            'accessories': tier_payload.get('accessories', []),
        },
    )


@admin_bp.route('/documents/save', methods=['POST'])
@login_required
def admin_document_save():
    if not validate_csrf():
        abort(400)
    try:
        payload = _parse_document_form(request.form)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('admin.admin_documents', tab=request.form.get('doc_type', 'quote')))

    edit_id = (request.form.get('doc_id') or '').strip()
    actor = (getattr(g, 'admin_identity', None) or {}).get('username', 'admin')
    now = vietnam_now()

    doc = db.session.get(BusinessDocument, edit_id) if edit_id else None
    is_new = doc is None
    if is_new:
        doc = BusinessDocument(id=_generate_doc_id(payload['doc_type']), created_at=now)
        db.session.add(doc)

    doc.doc_type = payload['doc_type']
    doc.doc_number = payload['doc_number']
    doc.doc_date = _parse_quote_date(payload['doc_date'])
    doc.customer_name = payload['customer_name'][:200]
    doc.customer_phone = payload['customer_phone'][:30]
    doc.tax_code = payload['customer_tax_code'][:40]
    doc.source_quote_id = payload['source_quote_id'][:32] or None
    doc.source_order_id = payload['source_order_id'][:32] or None
    doc.parent_doc_id = payload['parent_doc_id'][:32] or None
    doc.subtotal = payload['subtotal']
    doc.vat_amount = payload['vat_amount']
    doc.grand_total = payload['grand_total']
    doc.payload_json = json.dumps(payload, ensure_ascii=False)
    doc.updated_at = now
    doc.updated_by = actor

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa lưu được chứng từ vào cơ sở dữ liệu. Vui lòng thử lại.', 'error')
        return redirect(url_for('admin.admin_documents', tab=payload['doc_type']))

    type_lbl = DOC_TYPE_META[doc.doc_type]['label']
    record_audit(
        'save_business_document',
        'business_document',
        doc.id,
        f'{"Tạo" if is_new else "Cập nhật"} {type_lbl} #{doc.doc_number} cho {doc.customer_name} ({doc.grand_total:,} đ)',
    )
    g.admin_saved = {
        'doc_id': doc.id,
        'doc_type': doc.doc_type,
        'doc_number': doc.doc_number,
        'grand_total': doc.grand_total,
        'pdf_url': url_for('admin.admin_document_download', doc_id=doc.id, format='pdf'),
        'docx_url': url_for('admin.admin_document_download', doc_id=doc.id, format='docx'),
    }
    flash(f'Đã lưu {type_lbl} ({doc.doc_number}) cho {doc.customer_name}.', 'success')
    return redirect(url_for('admin.admin_documents', doc_id=doc.id))


@admin_bp.route('/documents/export', methods=['POST'])
@login_required
def admin_document_export():
    if not validate_csrf():
        abort(400)
    try:
        payload = _parse_document_form(request.form)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('admin.admin_documents', tab=request.form.get('doc_type', 'quote')))

    export_fmt = (request.form.get('export_format') or 'pdf').strip().lower()
    disposition = 'inline' if request.form.get('disposition') == 'inline' else 'attachment'

    if export_fmt == 'docx':
        data_bytes, filename = generate_document_docx_bytes(payload)
        mimetype = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        disposition = 'attachment'
    else:
        data_bytes, filename = generate_document_pdf_bytes(payload)
        mimetype = 'application/pdf'

    type_lbl = DOC_TYPE_META[payload['doc_type']]['label']
    record_audit(
        f'export_document_{export_fmt}',
        'business_document',
        payload['doc_number'][:64] or payload['doc_type'],
        f'Xuất {export_fmt.upper()} {type_lbl}: {payload["customer_name"]} ({payload["grand_total"]:,} đ)',
    )
    resp = Response(data_bytes, mimetype=mimetype)
    resp.headers['Content-Disposition'] = f'{disposition}; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@admin_bp.route('/documents/<doc_id>/download')
@login_required
def admin_document_download(doc_id):
    doc = db.session.get(BusinessDocument, doc_id) or abort(404)
    payload = normalize_document_payload(doc.payload, issuer_defaults=_saved_issuer())
    export_fmt = (request.args.get('format') or 'pdf').strip().lower()
    if export_fmt == 'docx':
        data_bytes, filename = generate_document_docx_bytes(payload)
        mimetype = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        disp = 'attachment'
    else:
        data_bytes, filename = generate_document_pdf_bytes(payload)
        mimetype = 'application/pdf'
        disp = 'inline' if request.args.get('view') == '1' else 'attachment'

    resp = Response(data_bytes, mimetype=mimetype)
    resp.headers['Content-Disposition'] = f'{disp}; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@admin_bp.route('/documents/<doc_id>/delete', methods=['POST'])
@login_required
def admin_document_delete(doc_id):
    if not validate_csrf():
        abort(400)
    doc = db.session.get(BusinessDocument, doc_id) or abort(404)
    label = f'{DOC_TYPE_META.get(doc.doc_type, {}).get("short", doc.doc_type)} {doc.doc_number} ({doc.customer_name})'
    try:
        db.session.delete(doc)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash('Chưa xóa được chứng từ. Vui lòng thử lại.', 'error')
        return redirect(url_for('admin.admin_documents'))

    record_audit('delete_business_document', 'business_document', doc_id, f'Xóa chứng từ {label}')
    g.admin_saved = {'deleted_doc_id': doc_id}
    flash(f'Đã xóa {label}.', 'success')
    return redirect(url_for('admin.admin_documents'))


@admin_bp.route('/documents/issuer', methods=['POST'])
@login_required
def admin_document_issuer_save():
    if not validate_csrf():
        abort(400)
    cur = _saved_issuer()
    for k in list(cur.keys()):
        val = (request.form.get(k) or '').strip()
        if val:
            cur[k] = val[:260]
    try:
        write_setting('business_document_issuer', cur)
    except Exception:
        flash('Chưa lưu được thông tin công ty Bên B.', 'error')
        return redirect(url_for('admin.admin_documents'))
    record_audit('update_document_issuer', 'setting', 'business_document_issuer', 'Cập nhật thông tin mặc định Bên B trên chứng từ')
    flash('Đã lưu thông tin mặc định Công ty (Bên B) cho các chứng từ mới.', 'success')
    return redirect(url_for('admin.admin_documents'))


@admin_bp.route('/documents/ai-lookup-company', methods=['POST'])
@login_required
@rate_limit(limit=30, window_sec=60, error_message='Bạn đang tra cứu hơi nhanh, vui lòng đợi vài giây rồi thử lại.', is_json=True)
def admin_document_ai_lookup_company():
    if not validate_csrf():
        return jsonify({'success': False, 'message': 'Phiên làm việc đã hết hạn (CSRF). Vui lòng tải lại trang.'}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = request.form

    company_name = str(body.get('customer_name') or body.get('company_name') or '').strip()[:200]
    tax_code = str(body.get('customer_tax_code') or body.get('tax_code') or '').strip()[:40]

    result = lookup_vietnam_company(company_name=company_name, tax_code=tax_code, allow_ai=True)
    return jsonify(result), 200
