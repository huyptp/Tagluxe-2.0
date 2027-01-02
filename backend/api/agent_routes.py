"""Bearer-authenticated RPC API for TAGLUXE Autonomous Revenue Agents (Antigravity Skills & Triggers)."""
import os
from flask import jsonify, request
from backend.api.routes import api_bp
from backend.security import rate_limit
from backend.services.agent_company import (
    agent_convert_quote_to_order,
    agent_create_quote,
    agent_ingest_prospects,
    agent_list_prospects,
    agent_opt_out_email,
    agent_refresh_unsent_drafts,
    agent_send_prospect_now,
    agent_update_prospect_status,
    agent_update_quote,
    authorize_agent_request,
    compute_revenue_briefing,
    get_company_config,
    preview_smart_quote,
    run_margin_ops_sprint,
    run_sales_cskh_sprint,
)


def _unauthorized():
    resp = jsonify(success=False, error='Unauthorized')
    resp.status_code = 401
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


def _forbidden_scope(scope: str):
    resp = jsonify(success=False, error=f'Insufficient scope: requires "{scope}"')
    resp.status_code = 403
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


def _json_resp(payload: dict, status_code: int = 200):
    resp = jsonify(payload)
    resp.status_code = status_code
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


def _require_scope(scope: str):
    authed, allowed, _meta = authorize_agent_request(request.headers.get('Authorization', ''), required_scope=scope)
    if not authed:
        return _unauthorized()
    if not allowed:
        return _forbidden_scope(scope)
    return None


@api_bp.route('/agent/briefing', methods=['GET'])
@rate_limit(limit=60, window_sec=60)
def api_agent_briefing():
    err = _require_scope('read')
    if err:
        return err
    return _json_resp({'success': True, 'data': compute_revenue_briefing()})


@api_bp.route('/agent/quote/calculate', methods=['POST'])
@rate_limit(limit=60, window_sec=60)
def api_agent_quote_calculate():
    err = _require_scope('read')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_resp({'success': False, 'error': 'Payload phải là JSON object.'}, 400)
    return _json_resp({'success': True, 'data': preview_smart_quote(data)})


@api_bp.route('/agent/quote/create', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_quote_create():
    err = _require_scope('sales')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_resp({'success': False, 'error': 'Payload phải là JSON object.'}, 400)
    actor = str(data.get('actor') or 'agent:sales')[:60]
    res = agent_create_quote(data, actor=actor, force_execute=False)
    code = 200 if res.get('success') else 400
    return _json_resp(res, code)


@api_bp.route('/agent/quote/<quote_id>/update', methods=['POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_quote_update(quote_id):
    err = _require_scope('sales')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_resp({'success': False, 'error': 'Payload phải là JSON object.'}, 400)
    actor = str(data.get('actor') or 'agent:sales')[:60]
    res = agent_update_quote(quote_id, data, actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/order/convert', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_order_convert():
    err = _require_scope('ops')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data.get('quote_id'):
        return _json_resp({'success': False, 'error': 'Thiếu quote_id.'}, 400)
    actor = str(data.get('actor') or 'agent:sales')[:60]
    res = agent_convert_quote_to_order(str(data['quote_id']).strip(), actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/sales/run', methods=['POST'])
@rate_limit(limit=20, window_sec=60)
def api_agent_sales_run():
    err = _require_scope('sales')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:sales')[:60]
    try:
        limit = max(1, min(25, int(data.get('max_quotes', 10))))
    except (TypeError, ValueError):
        limit = 10
    return _json_resp(run_sales_cskh_sprint(actor=actor, max_quotes=limit))


@api_bp.route('/agent/ops/reconcile', methods=['POST'])
@rate_limit(limit=20, window_sec=60)
def api_agent_ops_reconcile():
    err = _require_scope('ops')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:ops')[:60]
    return _json_resp(run_margin_ops_sprint(actor=actor))


@api_bp.route('/agent/quote/pdf', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_quote_pdf():
    from flask import Response
    from backend.services.quote_pdf import generate_quote_pdf_bytes

    err = _require_scope('read')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_resp({'success': False, 'error': 'Payload phải là JSON object.'}, 400)

    # Auto-price any item that omitted unit_price/total_price using TAGLUXE's real DB pricing
    if isinstance(data.get('items'), list):
        enriched_items = []
        for it in data['items']:
            item_copy = dict(it)
            if not item_copy.get('unit_price') and not item_copy.get('total_price') and item_copy.get('category'):
                prev = preview_smart_quote({
                    'category': item_copy.get('category'),
                    'quantity': item_copy.get('quantity', 100),
                    'width': item_copy.get('width', '2.0'),
                    'include_vat': False,
                })
                item_copy['unit_price'] = prev['pricing']['unit_price']
                item_copy['total_price'] = prev['pricing']['total_price']
                item_copy.setdefault('name', prev['pricing']['category'])
            enriched_items.append(item_copy)
        data = dict(data, items=enriched_items)

    try:
        pdf_bytes, filename = generate_quote_pdf_bytes(data)
    except ValueError as exc:
        return _json_resp({'success': False, 'error': str(exc)}, 400)

    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@api_bp.route('/agent/quote/<quote_id>/pdf', methods=['GET'])
@rate_limit(limit=30, window_sec=60)
def api_agent_quote_id_pdf(quote_id):
    from flask import Response
    from backend.database import db
    from backend.models import CustomerProfile, Quote
    from backend.services.quote_pdf import generate_quote_pdf_from_model

    err = _require_scope('read')
    if err:
        return err
    quote = db.session.get(Quote, quote_id)
    if not quote:
        return _json_resp({'success': False, 'error': 'Không tìm thấy báo giá.'}, 404)
    profile = db.session.get(CustomerProfile, quote.phone) if quote.phone else None
    overrides = {
        k: request.args.get(k, '').strip()
        for k in ('recipient', 'delivery_address', 'lead_time')
        if request.args.get(k)
    }
    pdf_bytes, filename = generate_quote_pdf_from_model(quote, customer_profile=profile, overrides=overrides)
    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@api_bp.route('/agent/hunter/prospects', methods=['GET', 'POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_hunter_prospects():
    if request.method == 'GET':
        err = _require_scope('read')
        if err:
            return err
        status = request.args.get('status', '').strip()
        try:
            limit = max(1, min(100, int(request.args.get('limit', 30))))
        except (TypeError, ValueError):
            limit = 30
        return _json_resp(agent_list_prospects(status=status, limit=limit))

    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, (dict, list)):
        return _json_resp({'success': False, 'error': 'Payload phải là JSON object hoặc mảng prospects.'}, 400)
    actor = str((data.get('actor') if isinstance(data, dict) else '') or 'agent:hunter')[:60]
    prospects = data.get('prospects', data) if isinstance(data, dict) else data
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = agent_ingest_prospects(prospects, actor=actor, site_origin=origin)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/prospects/<int:prospect_id>/sent', methods=['POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_hunter_prospect_sent(prospect_id):
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    gmail_id = str(data.get('gmail_message_id') or '').strip()
    res = agent_update_prospect_status(prospect_id, 'mark_sent', gmail_message_id=gmail_id, actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/prospects/<int:prospect_id>/replied', methods=['POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_hunter_prospect_replied(prospect_id):
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:reply-monitor')[:60]
    reply_note = str(data.get('reply_note') or data.get('snippet') or '').strip()[:300]
    res = agent_update_prospect_status(prospect_id, 'replied', gmail_message_id=reply_note, actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/prospects/<int:prospect_id>/opt-out', methods=['POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_hunter_prospect_opt_out(prospect_id):
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    res = agent_update_prospect_status(prospect_id, 'opt_out', actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/opt-out', methods=['POST'])
@rate_limit(limit=40, window_sec=60)
def api_agent_hunter_opt_out_email():
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    res = agent_opt_out_email(str(data.get('email') or ''), actor=actor)
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/prospects/<int:prospect_id>/send-now', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_hunter_prospect_send_now(prospect_id):
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    cfg = get_company_config()
    can_auto = not bool(cfg.get('require_outreach_approval', True))
    res = agent_send_prospect_now(prospect_id, actor=actor, auto_approve=(can_auto and bool(data.get('auto_approve', False))))
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/prospects/refresh-drafts', methods=['POST'])
@rate_limit(limit=15, window_sec=60)
def api_agent_hunter_refresh_drafts():
    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = agent_refresh_unsent_drafts(actor=actor, site_origin=origin)
    return _json_resp(res, 200)


@api_bp.route('/agent/hunter/hunt', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_hunter_hunt():
    from backend.services.lead_hunter import run_live_hunt_step

    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    actor = str(data.get('actor') or 'agent:hunter')[:60]
    icp = str(data.get('icp_segment') or 'all').strip()
    try:
        target_new = max(1, min(10, int(data.get('target_new', 1))))
    except (TypeError, ValueError):
        target_new = 1
    try:
        max_seconds = max(6, min(40, int(data.get('max_seconds', 18))))
    except (TypeError, ValueError):
        max_seconds = 18
    cfg = get_company_config()
    auto_send = (not bool(cfg.get('require_outreach_approval', True))) and bool(data.get('auto_send', False))
    origin = request.url_root.rstrip('/') if request.url_root.startswith('https://') else 'https://tagluxe.store'
    res = run_live_hunt_step(
        icp_filter=icp,
        target_new=target_new,
        max_seconds=max_seconds,
        auto_send=auto_send,
        actor=actor,
        site_origin=origin,
    )
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/hunter/test-email', methods=['POST'])
@rate_limit(limit=15, window_sec=60)
def api_agent_hunter_test_email():
    from backend.services.agent_company import agent_send_test_email

    err = _require_scope('outreach')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    to_email = str(data.get('to') or os.environ.get('SMTP_USER') or 'Dhuy5585@gmail.com').strip()
    res = agent_send_test_email(to_email, actor=str(data.get('actor') or 'agent:test')[:60])
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/test-gemini', methods=['POST'])
@rate_limit(limit=15, window_sec=60)
def api_agent_test_gemini():
    from backend.services.agent_company import agent_test_gemini_connection

    err = _require_scope('read')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    res = agent_test_gemini_connection(
        model_override=str(data.get('model') or '').strip(),
        thinking_override=str(data.get('thinking_level') or '').strip(),
    )
    return _json_resp(res, 200 if res.get('success') else 400)


@api_bp.route('/agent/company-lookup', methods=['POST'])
@rate_limit(limit=30, window_sec=60)
def api_agent_company_lookup():
    from backend.services.company_lookup import lookup_vietnam_company

    err = _require_scope('read')
    if err:
        return err
    data = request.get_json(silent=True) or {}
    company_name = str(data.get('customer_name') or data.get('company_name') or '').strip()[:200]
    tax_code = str(data.get('customer_tax_code') or data.get('tax_code') or '').strip()[:40]
    use_cache = bool(data.get('use_cache', True))
    include_debug = bool(data.get('debug', False))
    res = lookup_vietnam_company(
        company_name=company_name,
        tax_code=tax_code,
        allow_ai=True,
        use_cache=(False if include_debug else use_cache),
        include_debug=include_debug,
    )
    return _json_resp(res, 200)
