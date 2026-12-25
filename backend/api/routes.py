import os
import time
from flask import Blueprint, request, jsonify
from backend.services.data_service import (
    add_demo_request, add_quote,
    calculate_product_price, get_pvc_pricing_matrix, get_holder_pricing_matrix,
    create_quote_with_idempotency, create_demo_with_idempotency
)
from backend.security import rate_limit, idempotency, generate_canonical_hash
from backend.validators import validate_quote_input, validate_demo_input, ALLOWED_CATEGORIES, parse_bool

api_bp = Blueprint('api', __name__, url_prefix='/api')

from backend.api import reminder_routes  # noqa: E402,F401
from backend.api import agent_routes  # noqa: E402,F401

def _extract_request_data(req):
    """
    Safely extracts dict payload from request, handling JSON or Form data.
    Returns (data: dict | None, is_valid_structure: bool)
    """
    if req.is_json:
        parsed = req.get_json(silent=True)
        if parsed is None or not isinstance(parsed, dict):
            return None, False
        return parsed, True
    elif req.form:
        return req.form.to_dict(), True
    else:
        # Check if there is an empty body or json attempt
        raw = req.get_json(silent=True)
        if raw is not None:
            if not isinstance(raw, dict):
                return None, False
            return raw, True
        return {}, True

@api_bp.route('/pricing/pvc', methods=['GET'])
def api_get_pvc_pricing():
    """Trả về toàn bộ ma trận bảng giá Thẻ Nhựa PVC theo kích thước và số lượng"""
    return jsonify({
        'success': True,
        'data': get_pvc_pricing_matrix()
    })

@api_bp.route('/pricing/holder', methods=['GET'])
def api_get_holder_pricing():
    """Trả về toàn bộ bảng giá Vỏ đựng thẻ nhựa ABS theo số lượng"""
    return jsonify({
        'success': True,
        'data': get_holder_pricing_matrix()
    })

@api_bp.route('/request-demo', methods=['POST'])
@rate_limit(limit=5, window_sec=60, error_message='Bạn gửi yêu cầu quá thường xuyên. Vui lòng đợi 1 phút trước khi gửi tiếp.')
def api_request_demo():
    has_files = any(
        bool((f.filename or '').strip())
        for f in request.files.values()
    ) if request.files else False
    data, is_valid_structure = _extract_request_data(request)
    if not is_valid_structure:
        return jsonify({
            'success': False,
            'message': 'Dữ liệu gửi lên phải là một đối tượng JSON hợp lệ (Object).'
        }), 400

    is_valid, err_msg, status_code, clean_data = validate_demo_input(data, has_files=has_files)
    if not is_valid:
        return jsonify({'success': False, 'message': err_msg}), status_code

    request_id = request.headers.get('X-Request-ID') or data.get('request_id')
    if request_id is not None and (not isinstance(request_id, str) or len(request_id) > 64):
        return jsonify({'success': False, 'message': 'Mã yêu cầu không hợp lệ. Vui lòng tải lại trang và thử lại.'}), 400
    content_hash = generate_canonical_hash(clean_data)
    idemp_key = idempotency.generate_key('demo', request_id=request_id, content_hash=content_hash)

    status_code, resp = create_demo_with_idempotency(clean_data, idemp_key, request_id, content_hash)
    if status_code in (200, 201) and resp.get('success'):
        from backend.services.telemetry import record_traffic_event
        record_traffic_event(
            'demo_submit',
            path=clean_data.get('landing_page') or '/lien-he',
            utm_source=clean_data.get('utm_source') or 'direct',
            utm_campaign=clean_data.get('utm_campaign') or '',
        )
    return jsonify(resp), status_code

@api_bp.route('/calculate-price', methods=['POST'])
def api_calculate_price():
    from backend.services.data_service import compute_upsell_hints
    data, is_valid_structure = _extract_request_data(request)
    if not is_valid_structure:
        return jsonify({
            'success': False,
            'message': 'Dữ liệu gửi lên phải là một đối tượng JSON hợp lệ (Object).'
        }), 400

    is_valid, err_msg, status_code, clean_data = validate_quote_input(data, is_submission=False)
    if not is_valid:
        return jsonify({'success': False, 'message': err_msg}), status_code

    result = calculate_product_price(
        category=clean_data['category'],
        quantity=clean_data['quantity'],
        width=clean_data['width'],
        accessories=clean_data['accessories'],
        finish=clean_data['finish'],
        effects=clean_data['effects'],
        orientation=clean_data['orientation'],
        printed_logo=clean_data['printed_logo'],
        holder_type=clean_data['holder_type'],
        include_vat=clean_data['include_vat'],
        size=clean_data['size'],
        punched_hole=clean_data['punched_hole']
    )
    result['upsell_hints'] = compute_upsell_hints(
        category=clean_data['category'],
        quantity=clean_data['quantity'],
        current_pricing=result,
        width=clean_data['width'],
        accessories=clean_data['accessories'],
        finish=clean_data['finish'],
        effects=clean_data['effects'],
        orientation=clean_data['orientation'],
        printed_logo=clean_data['printed_logo'],
        holder_type=clean_data['holder_type'],
        include_vat=clean_data['include_vat'],
        size=clean_data['size'],
        punched_hole=clean_data['punched_hole'],
    )
    return jsonify({'success': True, 'data': result})

@api_bp.route('/submit-quote', methods=['POST'])
@rate_limit(limit=10, window_sec=60, error_message='Bạn thao tác quá nhanh. Vui lòng chờ giây lát trước khi gửi báo giá tiếp theo.')
def api_submit_quote():
    data, is_valid_structure = _extract_request_data(request)
    if not is_valid_structure:
        return jsonify({
            'success': False,
            'message': 'Dữ liệu gửi lên phải là một đối tượng JSON hợp lệ (Object).'
        }), 400

    is_valid, err_msg, status_code, clean_data = validate_quote_input(data, is_submission=True)
    if not is_valid:
        return jsonify({'success': False, 'message': err_msg}), status_code

    request_id = request.headers.get('X-Request-ID') or data.get('request_id')
    if request_id is not None and (not isinstance(request_id, str) or len(request_id) > 64):
        return jsonify({'success': False, 'message': 'Mã yêu cầu không hợp lệ. Vui lòng tải lại trang và thử lại.'}), 400
    content_hash = generate_canonical_hash(clean_data)
    idemp_key = idempotency.generate_key('quote', request_id=request_id, content_hash=content_hash)

    status_code, resp = create_quote_with_idempotency(clean_data, idemp_key, request_id, content_hash)
    if status_code in (200, 201) and resp.get('success'):
        from backend.services.telemetry import record_traffic_event
        q_total = int((resp.get('quote') or {}).get('total_price') or 0)
        record_traffic_event(
            'quote_submit',
            path=clean_data.get('landing_page') or '/bao-gia',
            utm_source=clean_data.get('utm_source') or 'direct',
            utm_campaign=clean_data.get('utm_campaign') or '',
            value_vnd=q_total,
        )
    return jsonify(resp), status_code


@api_bp.route('/quote/<quote_id>/pdf', methods=['GET'])
@rate_limit(limit=25, window_sec=60)
def api_public_quote_pdf(quote_id):
    """Public cryptographically signed official PDF quote download (VAT orders >= 5,000,000 VND only)."""
    import secrets as _sec
    from flask import Response
    from backend.database import db
    from backend.models import CustomerProfile, Quote
    from backend.services.data_service import is_public_pdf_eligible
    from backend.services.quote_pdf import generate_quote_pdf_from_model
    from backend.services.telemetry import record_traffic_event

    tok = (request.args.get('t') or '').strip()
    quote = db.session.get(Quote, quote_id)
    stored_tok = (getattr(quote, 'share_token', '') or '').strip() if quote else ''
    if not quote or not stored_tok or not tok or not _sec.compare_digest(tok, stored_tok):
        return jsonify({'success': False, 'error': 'Liên kết báo giá không hợp lệ hoặc đã hết hạn.'}), 404

    if not is_public_pdf_eligible(quote.include_vat, quote.total_price):
        return jsonify({
            'success': False,
            'error': 'Xuất file PDF báo giá chỉ áp dụng cho đơn có hóa đơn VAT từ 5.000.000 đ trở lên. Vui lòng nhắn Zalo 0343 019 097 để được tư vấn nhanh.',
        }), 403

    profile = db.session.get(CustomerProfile, quote.phone) if quote.phone else None
    pdf_bytes, filename = generate_quote_pdf_from_model(quote, customer_profile=profile)
    record_traffic_event(
        'pdf_download',
        path=getattr(quote, 'landing_page', '') or '/bao-gia',
        utm_source=getattr(quote, 'utm_source', '') or 'direct',
        utm_campaign=getattr(quote, 'utm_campaign', '') or '',
        value_vnd=int(quote.total_price or 0),
    )
    disp = 'inline' if request.args.get('view') == '1' else 'attachment'
    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'{disp}; filename="{filename}"'
    resp.headers['Cache-Control'] = 'private, no-store'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


@api_bp.route('/track', methods=['POST'])
@rate_limit(limit=90, window_sec=60)
def api_track_event():
    """Lightweight first-party storefront traffic & funnel telemetry collector (returns 204)."""
    import json as _json
    from flask import Response
    from backend.services.telemetry import is_bot_user_agent, record_traffic_event

    if is_bot_user_agent(request.headers.get('User-Agent', '')):
        return Response('', status=204)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        try:
            payload = _json.loads(request.get_data(as_text=True) or '{}')
        except Exception:
            payload = {}
    if not isinstance(payload, dict):
        return Response('', status=204)

    record_traffic_event(
        event_name=payload.get('event') or payload.get('event_name') or '',
        path=payload.get('path') or '/',
        utm_source=payload.get('utm_source') or 'direct',
        utm_campaign=payload.get('utm_campaign') or '',
        value_vnd=payload.get('value_vnd') or 0,
    )
    return Response('', status=204)


@api_bp.route('/accessories', methods=['GET'])
def api_get_accessories():
    """Trả về toàn bộ danh mục phụ kiện và vỏ thẻ kèm hình ảnh từ CSDL"""
    from backend.services.data_service import get_accessories_catalog
    response = jsonify({
        'success': True,
        'data': get_accessories_catalog()
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@api_bp.route('/demo-images', methods=['GET'])
def api_get_demo_images():
    """Trả về cấu hình bộ ảnh demo báo giá động (PVC, Vỏ thẻ)"""
    from backend.services.data_service import get_demo_images_config
    return jsonify({
        'success': True,
        'data': get_demo_images_config()
    })


@api_bp.route('/campaign-banner', methods=['GET'])
def api_get_campaign_banner():
    """Trả về cấu hình banner quảng cáo chiến dịch"""
    from backend.services.data_service import get_campaign_banner_config
    return jsonify({
        'success': True,
        'data': get_campaign_banner_config()
    })



