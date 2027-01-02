"""Owner-only Admin Control Room for the TAGLUXE AI Revenue Company."""
import os
from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from backend.models import AgentActionLog
from backend.admin.routes import admin_bp, login_required, record_audit, validate_csrf
from backend.services.agent_company import (
    AGENT_ROLES,
    AGENT_SCOPE_LABELS,
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODEL_CATALOG,
    agent_create_quote,
    agent_ingest_prospects,
    agent_refresh_unsent_drafts,
    agent_test_gemini_connection,
    agent_update_prospect_status,
    compute_revenue_briefing,
    create_scoped_agent_token,
    get_company_config,
    list_agent_tokens_safe,
    preview_smart_quote,
    resolve_agent_action,
    revoke_agent_token,
    rotate_agent_token,
    run_margin_ops_sprint,
    run_sales_cskh_sprint,
    save_company_config,
)


@admin_bp.route('/ai-company')
@login_required
def admin_ai_company():
    briefing = compute_revenue_briefing()
    cfg = briefing['config']
    pending_actions = AgentActionLog.query.filter_by(status='pending_approval').order_by(AgentActionLog.created_at.desc()).limit(25).all()
    recent_logs = AgentActionLog.query.order_by(AgentActionLog.created_at.desc()).limit(30).all()
    tokens_safe = list_agent_tokens_safe()
    new_token_once = session.pop('_new_agent_token_once', None)
    token_from_env = bool((os.environ.get('TAGLUXE_AGENT_TOKEN') or '').strip())

    return render_template(
        'admin/ai_company.html',
        page_title='Công ty AI · Doanh thu TAGLUXE',
        briefing=briefing,
        cfg=cfg,
        agent_roles=AGENT_ROLES,
        agent_scope_labels=AGENT_SCOPE_LABELS,
        gemini_models=GEMINI_MODEL_CATALOG,
        pending_actions=pending_actions,
        recent_logs=recent_logs,
        env_tokens=tokens_safe['env_tokens'],
        db_tokens=tokens_safe['db_tokens'],
        new_token_once=new_token_once,
        token_from_env=token_from_env,
        site_origin_url=request.url_root.rstrip('/'),
    )


@admin_bp.route('/ai-company/config', methods=['POST'])
@login_required
def admin_ai_company_config():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    prev_cfg = get_company_config()
    form_data = {
        'monthly_revenue_target': request.form.get('monthly_revenue_target'),
        'max_auto_order_value': request.form.get('max_auto_order_value'),
        'max_auto_discount_pct': request.form.get('max_auto_discount_pct'),
        'min_gross_margin_pct': request.form.get('min_gross_margin_pct'),
        'max_daily_outreach_emails': request.form.get('max_daily_outreach_emails'),
        'max_daily_prospects_discovered': request.form.get('max_daily_prospects_discovered'),
        'min_lead_score': request.form.get('min_lead_score'),
        'min_event_lead_days': request.form.get('min_event_lead_days'),
        'hotline_phone': request.form.get('hotline_phone'),
        'secondary_hotline': request.form.get('secondary_hotline'),
        'gemini_model': request.form.get('gemini_model', DEFAULT_GEMINI_MODEL),
        'gemini_thinking_level': request.form.get('gemini_thinking_level', 'medium'),
        'company_enabled': request.form.get('company_enabled') == '1',
        'auto_create_quotes': request.form.get('auto_create_quotes') == '1',
        'auto_update_status': request.form.get('auto_update_status') == '1',
        'auto_recalc_batches': request.form.get('auto_recalc_batches') == '1',
        'auto_send_email': request.form.get('auto_send_email') == '1',
        'auto_hunt_prospects': request.form.get('auto_hunt_prospects') == '1',
        'require_outreach_approval': request.form.get('require_outreach_approval') == '1',
    }
    cfg = save_company_config(form_data)
    if (
        cfg.get('hotline_phone') != prev_cfg.get('hotline_phone')
        or cfg.get('secondary_hotline') != prev_cfg.get('secondary_hotline')
    ):
        agent_refresh_unsent_drafts(actor=session.get('admin_username', 'admin'))
    record_audit(
        'update_ai_company_config',
        'setting',
        'agent_company_config',
        f'Cập nhật mục tiêu {cfg["monthly_revenue_target"]:,} đ · model {cfg["gemini_model"]} ({cfg["gemini_thinking_level"]}) · hạn mức {cfg["max_daily_prospects_discovered"]} khách/ngày',
    )
    flash(f'Đã lưu cấu hình Công ty AI (Mô hình: {cfg["gemini_model"]} · suy luận: {cfg["gemini_thinking_level"]}).', 'success')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/run', methods=['POST'])
@login_required
def admin_ai_company_run():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    dept = (request.form.get('department') or 'sales').strip()
    actor = f'agent:{dept}'
    if dept == 'sales':
        res = run_sales_cskh_sprint(actor=actor)
        if res.get('success'):
            flash(
                f'Phòng Sale & CSKH đã chạy xong ({res.get("ai_engine", "rule")}): xử lý {res["processed_count"]} báo giá mới '
                f'({res["auto_executed"]} tự động, {res["pending_approval"]} chờ duyệt) · {res["due_followups_count"]} lịch chăm sóc.',
                'success',
            )
        else:
            flash(res.get('message', 'Không thể chạy Phòng Sale & CSKH.'), 'error')
    elif dept == 'ops':
        res = run_margin_ops_sprint(actor=actor)
        if res.get('success'):
            flash(
                f'Phòng Xưởng & Biên lãi đã đối soát tháng {res["month"]}: cập nhật {res["updated_orders"]} đơn · '
                f'{res["missing_mockups_count"]} thiếu mockup · {res["low_margin_count"]} biên lãi thấp.',
                'success',
            )
        else:
            flash(res.get('message', 'Không thể chạy Phòng Xưởng & Biên lãi.'), 'error')
    else:
        s_res = run_sales_cskh_sprint(actor='agent:ceo')
        o_res = run_margin_ops_sprint(actor='agent:ceo')
        if s_res.get('success') and o_res.get('success'):
            flash(
                f'CEO đã điều phối toàn công ty: xử lý {s_res["processed_count"]} báo giá mới & cập nhật {o_res["updated_orders"]} đơn cụm tuần.',
                'success',
            )
        else:
            flash(s_res.get('message') or o_res.get('message') or 'Công ty AI đang tạm dừng.', 'error')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/quote-preview', methods=['POST'])
@login_required
def admin_ai_company_quote_preview():
    if not validate_csrf():
        return jsonify(success=False, error='Phiên làm việc đã hết hạn.'), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict()
    return jsonify(success=True, data=preview_smart_quote(data))


@admin_bp.route('/ai-company/quote-create', methods=['POST'])
@login_required
def admin_ai_company_quote_create():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    raw_notes = (request.form.get('notes') or request.form.get('item_description') or '').strip()
    delivery_addr = (request.form.get('delivery_address') or '').strip()
    combined_notes = raw_notes
    if delivery_addr:
        combined_notes = f'{combined_notes}\nĐịa chỉ nhận: {delivery_addr}'.strip()
    data = {
        'customer_name': request.form.get('customer_name', ''),
        'phone': request.form.get('phone', ''),
        'company': request.form.get('company', ''),
        'email': request.form.get('email', ''),
        'category': request.form.get('category', 'lanyard'),
        'quantity': request.form.get('quantity', '50'),
        'width': request.form.get('width', '2.0'),
        'include_vat': request.form.get('include_vat') == '1',
        'discount_pct': request.form.get('discount_pct', '0'),
        'notes': combined_notes,
    }
    force_exec = request.form.get('force_execute') == '1'
    actor = f'agent:sales({session.get("admin_username", "admin")})'
    res = agent_create_quote(data, actor=actor, force_execute=force_exec)
    if res.get('success'):
        flash(res.get('message', 'Đã xử lý tạo báo giá tự động.'), 'success')
    else:
        flash(res.get('error', 'Không thể tạo báo giá.'), 'error')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/actions/<int:action_id>/resolve', methods=['POST'])
@login_required
def admin_ai_company_resolve(action_id):
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    decision = 'approve' if request.form.get('decision') == 'approve' else 'reject'
    res = resolve_agent_action(action_id, decision, actor=session.get('admin_username', 'admin'))
    if res.get('success'):
        flash(res.get('message', 'Đã xử lý đề xuất.'), 'success')
    else:
        flash(res.get('error', 'Không thể xử lý đề xuất.'), 'error')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/hunter/prospect', methods=['POST'])
@login_required
def admin_ai_company_hunter_add():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    payload = {
        'source_platform': request.form.get('source_platform', 'agent_reach'),
        'source_url': request.form.get('source_url', ''),
        'company_or_org': request.form.get('company_or_org', ''),
        'contact_name': request.form.get('contact_name', ''),
        'email': request.form.get('email', ''),
        'phone': request.form.get('phone', ''),
        'icp_segment': request.form.get('icp_segment', 'su_kien'),
        'recommended_product': request.form.get('recommended_product', 'lanyard'),
        'estimated_qty': request.form.get('estimated_qty', '100'),
        'signal_summary': request.form.get('signal_summary', ''),
    }
    actor = f'admin:{session.get("admin_username", "admin")}'
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = agent_ingest_prospects([payload], actor=actor, site_origin=origin, bypass_qualification=True)
    if not res.get('success'):
        flash(res.get('error', 'Không thể thêm khách tiềm năng.'), 'error')
    elif res.get('created_count'):
        flash('Đã thêm khách tiềm năng & soạn sẵn email chào giá ngắn gọn kèm 3 ảnh sản phẩm thực tế!', 'success')
    elif res.get('skipped_duplicates_count'):
        flash('Email này đã tồn tại trong danh sách săn khách hoặc CRM khách hàng nên hệ thống tự bỏ qua để tránh gửi trùng.', 'error')
    else:
        reason = (res.get('skipped_invalid') or res.get('skipped_unqualified') or [{}])[0].get('reason', 'Thông tin email hoặc tên đơn vị chưa hợp lệ.')
        flash(reason, 'error')
    return redirect(url_for('admin.admin_ai_company') + '#leadHunterStudio')


@admin_bp.route('/ai-company/hunter/refresh-drafts', methods=['POST'])
@login_required
def admin_ai_company_hunter_refresh_drafts():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = agent_refresh_unsent_drafts(actor=session.get('admin_username', 'admin'), site_origin=origin)
    flash(
        f'Đã soạn lại {res["refreshed_count"]} bản nháp email chưa gửi với số Zalo/Hotline {res["hotline_phone"]}.',
        'success',
    )
    return redirect(url_for('admin.admin_ai_company') + '#leadHunterStudio')


@admin_bp.route('/ai-company/hunter/hunt-step', methods=['POST'])
@login_required
def admin_ai_company_hunter_hunt_step():
    from backend.services.lead_hunter import run_live_hunt_step

    if not validate_csrf():
        return jsonify(success=False, error='Phiên làm việc đã hết hạn. Vui lòng F5 tải lại trang.'), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict()
    icp = str(data.get('icp_segment') or 'all').strip()
    try:
        target_new = max(1, min(5, int(data.get('target_new', 1))))
    except (TypeError, ValueError):
        target_new = 1
    auto_send = str(data.get('auto_send', '')).lower() in ('1', 'true', 'yes')
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    actor = f'agent:hunter({session.get("admin_username", "admin")})'
    res = run_live_hunt_step(
        icp_filter=icp,
        target_new=target_new,
        max_seconds=16,
        auto_send=auto_send,
        actor=actor,
        site_origin=origin,
    )
    return jsonify(res), (200 if res.get('success') else 400)


@admin_bp.route('/ai-company/hunter/test-email', methods=['POST'])
@login_required
def admin_ai_company_hunter_test_email():
    from backend.services.agent_company import agent_send_test_email

    if not validate_csrf():
        if request.is_json:
            return jsonify(success=False, error='Phiên làm việc đã hết hạn.'), 400
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict()
    to_email = str(data.get('to_email') or os.environ.get('SMTP_USER') or 'Dhuy5585@gmail.com').strip()
    res = agent_send_test_email(to_email, actor=session.get('admin_username', 'admin'))
    if request.is_json:
        return jsonify(res), (200 if res.get('success') else 400)
    flash(res.get('message') or res.get('error', 'Không gửi được email test.'), 'success' if res.get('success') else 'error')
    return redirect(url_for('admin.admin_ai_company') + '#leadHunterStudio')


@admin_bp.route('/ai-company/hunter/prospects/<int:prospect_id>/action', methods=['POST'])
@login_required
def admin_ai_company_hunter_action(prospect_id):
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    act = (request.form.get('action') or '').strip()
    actor = session.get('admin_username', 'admin')
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = agent_update_prospect_status(prospect_id, act, actor=actor, site_origin=origin)
    if res.get('success'):
        flash(res.get('message', 'Đã cập nhật trạng thái khách tiềm năng.'), 'success')
    else:
        flash(res.get('error', 'Không thể cập nhật trạng thái.'), 'error')
    return redirect(url_for('admin.admin_ai_company') + '#leadHunterStudio')


@admin_bp.route('/ai-company/quote-pdf', methods=['POST'])
@login_required
def admin_ai_company_quote_pdf():
    from flask import Response
    from backend.services.quote_pdf import _default_item_description, generate_quote_pdf_bytes

    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')

    company = (request.form.get('company') or '').strip()
    customer_name = (request.form.get('customer_name') or '').strip()
    recipient = company or customer_name or 'QUÝ KHÁCH HÀNG'
    cat = (request.form.get('category') or 'lanyard').strip()
    width = (request.form.get('width') or '2.0').strip()
    include_vat = request.form.get('include_vat') == '1'
    notes = (request.form.get('notes') or '').strip()
    delivery_address = (request.form.get('delivery_address') or '').strip()
    raw_desc = (request.form.get('item_description') or '').strip()
    try:
        qty = max(1, int(request.form.get('quantity') or 100))
    except (TypeError, ValueError):
        qty = 100
    try:
        discount_pct = max(0, min(50, int(request.form.get('discount_pct') or 0)))
    except (TypeError, ValueError):
        discount_pct = 0
    raw_custom_unit = (request.form.get('custom_unit_price') or '').replace('.', '').replace(',', '').strip()
    custom_unit = int(raw_custom_unit) if raw_custom_unit.isdigit() and int(raw_custom_unit) > 0 else 0

    cat_names = {
        'lanyard': 'Dây đeo thẻ',
        'holder': 'Vỏ / Bao đựng thẻ',
        'pvc': 'Thẻ nhựa PVC',
    }
    if custom_unit > 0:
        item_name = cat_names.get(cat, cat)
        unit_price = custom_unit
        line_total = custom_unit * qty
    else:
        prev = preview_smart_quote({
            'customer_name': recipient,
            'category': cat,
            'quantity': qty,
            'width': width,
            'include_vat': False,
            'discount_pct': 0,
        })
        item_name = prev['pricing'].get('category') or cat_names.get(cat, 'Dây đeo thẻ')
        unit_price = int(prev['pricing'].get('unit_price') or 0)
        line_total = int(prev['pricing'].get('total_price') or (unit_price * qty))

    desc_lines = raw_desc if raw_desc else _default_item_description(cat, width=width, notes=notes)
    spec = {
        'recipient': recipient,
        'delivery_address': delivery_address,
        'include_vat': include_vat,
        'vat_rate': 10,
        'discount_pct': discount_pct,
        'items': [{
            'name': item_name,
            'unit': 'Cái',
            'quantity': qty,
            'unit_price': unit_price,
            'total_price': line_total,
            'description': desc_lines,
        }],
    }
    pdf_bytes, filename = generate_quote_pdf_bytes(spec)
    record_audit('export_ai_quote_pdf', 'quote_pdf', recipient[:64], f'Xuất PDF báo giá mẫu Đức Anh: {recipient} ({qty} {item_name})')
    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@admin_bp.route('/ai-company/rotate-token', methods=['POST'])
@login_required
def admin_ai_company_rotate_token():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')
    if (os.environ.get('TAGLUXE_AGENT_TOKEN') or '').strip():
        flash('Token đang được khóa qua biến môi trường TAGLUXE_AGENT_TOKEN trên Render.', 'error')
        return redirect(url_for('admin.admin_ai_company'))
    new_raw = rotate_agent_token()
    session['_new_agent_token_once'] = new_raw
    record_audit('rotate_agent_token', 'setting', '_agent_company_tokens_v2', 'Xoay vòng toàn bộ TAGLUXE Agent API Token DB')
    flash('Đã tạo token mới (chỉ hiện 1 lần bên dưới). Các token DB cũ đã bị thu hồi.', 'success')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/tokens', methods=['POST'])
@login_required
def admin_ai_company_create_token():
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')
    label = (request.form.get('label') or '').strip()[:80] or 'Agent Token'
    scopes = request.form.getlist('scopes') or ['read']
    try:
        raw, meta = create_scoped_agent_token(label, scopes)
        session['_new_agent_token_once'] = raw
        record_audit('create_agent_token', 'setting', meta['id'], f"Tạo API token {meta['label']} ({','.join(meta['scopes'])})")
        flash(f"Đã tạo token «{meta['label']}» (chỉ hiện 1 lần — sao chép ngay).", 'success')
    except ValueError as err:
        flash(str(err), 'error')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/tokens/<token_id>/revoke', methods=['POST'])
@login_required
def admin_ai_company_revoke_token(token_id):
    if not validate_csrf():
        abort(400, 'Phiên làm việc đã hết hạn. Vui lòng tải lại trang.')
    if revoke_agent_token(token_id):
        record_audit('revoke_agent_token', 'setting', token_id[:32], 'Thu hồi API token')
        flash('Đã thu hồi token.', 'success')
    else:
        flash('Không tìm thấy token cần thu hồi.', 'error')
    return redirect(url_for('admin.admin_ai_company'))


@admin_bp.route('/ai-company/test-gemini', methods=['POST'])
@login_required
def admin_ai_company_test_gemini():
    if not validate_csrf():
        return jsonify(success=False, error='Phiên làm việc đã hết hạn. Vui lòng tải lại trang.'), 400
    payload = request.get_json(silent=True) or {}
    model = str(payload.get('model') or request.form.get('model') or '').strip()
    thinking = str(payload.get('thinking_level') or request.form.get('thinking_level') or '').strip()
    res = agent_test_gemini_connection(model_override=model, thinking_override=thinking)
    return jsonify(res), (200 if res.get('success') else 400)


