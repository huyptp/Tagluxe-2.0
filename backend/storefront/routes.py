import os
import secrets
from xml.etree import ElementTree as ET
from urllib.parse import quote
from flask import Blueprint, render_template, Response, redirect, url_for, request, abort, send_file
from backend.services.data_service import (
    get_visible_products, get_product_by_id, get_lanyard_photos,
    get_showcase_items, product_schema, get_demo_images_config, get_accessories_catalog,
    get_public_pricing_tables, is_public_pdf_eligible,
)
from backend.config import site_origin
from backend.storefront.urls import product_path, SLUG_PRODUCTS
from backend.storefront.seo_pages import (
    GUIDES,
    GUIDES_BY_SLUG,
    HOME_FAQS,
    LANDING_PAGES,
    LANDING_PAGES_BY_SLUG,
    LASTMOD_DATE,
)

storefront_bp = Blueprint('storefront', __name__)

INDEXNOW_KEY = 'tagluxe-indexnow-2026'

PAGES = {
    'products': (
        '/san-pham',
        'Sản Phẩm In Dây Đeo Thẻ, Thẻ Nhựa PVC & Vỏ Đựng Thẻ',
        'Khám phá dây đeo thẻ lụa satin, thẻ nhựa PVC 4 lớp & vỏ đựng thẻ ABS/Silicon in theo yêu cầu tại TagLuxe. Nhận từ 10 dây, có VAT 10%.',
    ),
    'calculator': (
        '/bao-gia',
        'Bảng Giá In Dây Đeo Thẻ, Thẻ Nhựa PVC & Vỏ Đựng Thẻ',
        'Tra giá xưởng tức thì cho dây đeo thẻ (từ 11.000đ), thẻ nhựa PVC (từ 6.000đ) & vỏ đựng thẻ (từ 3.000đ). Tư vấn demo 2D qua Zalo, hỗ trợ xuất VAT 10%.',
    ),
    'process': (
        '/quy-trinh',
        'Quy Trình Đặt In Dây Đeo Thẻ & Duyệt Demo 2D Miễn Phí',
        'Quy trình 4 bước đặt in dây đeo thẻ, thẻ PVC & vỏ đựng thẻ tại TagLuxe: gửi logo, lên demo 2D miễn phí, sản xuất 2–4 ngày, giao hàng toàn quốc.',
    ),
    'faq': (
        '/cau-hoi-thuong-gap',
        'Câu Hỏi Thường Gặp Khi Đặt In Dây Đeo Thẻ & Thẻ Nhân Viên',
        'Giải đáp chi tiết số lượng tối thiểu từ 10 dây, miễn phí demo 2D, thời gian sản xuất gấp 24–48h, bảng giá bậc xưởng và hóa đơn VAT 10% tại TagLuxe.',
    ),
    'contact': (
        '/lien-he',
        'Liên Hệ Xưởng In Dây Đeo Thẻ TP.HCM & Hà Nội',
        'Liên hệ xưởng in TagLuxe tại TP.HCM và Hà Nội qua Zalo (0343 019 097) hoặc gửi yêu cầu nhận demo 2D miễn phí ngay. Giao toàn quốc, có VAT.',
    ),
}


@storefront_bp.context_processor
def public_paths():
    return {
        'product_path': product_path,
        'site_origin': site_origin(),
        'seo_landings': LANDING_PAGES,
    }


@storefront_bp.before_request
def normalize_public_slash():
    if request.method in ('GET', 'HEAD') and request.path != '/' and request.path.endswith('/'):
        suffix = '?' + request.query_string.decode('ascii', errors='ignore') if request.query_string else ''
        return redirect(request.path.rstrip('/') + suffix, code=301)


@storefront_bp.route('/')
def index(page='home'):
    products = get_visible_products()
    lanyards = [p for p in products if p.get('category') == 'lanyard']
    accessories = [p for p in products if p.get('category') == 'accessory']
    pvc_product = next((p for p in accessories if 'pvc' in (p.get('name') or '').lower() or p.get('id') == 'acc-1'), None)
    holder_product = next((p for p in accessories if 'vỏ' in (p.get('name') or '').lower() or 'holder' in (p.get('name') or '').lower() or p.get('id') == 'acc-2'), None)
    lanyard_photos = get_lanyard_photos(lanyards)
    hero_images = [photo['img'] for photo in lanyard_photos[:12]]
    showcase_items = get_showcase_items(lanyards, accessories)

    demo_cfg = get_demo_images_config()
    holder_demo_cards = []
    holder_keys = [
        'holder_custom_vertical', 'holder_custom_horizontal',
        'holder_plain_vertical', 'holder_plain_horizontal',
        'holder_silicone_vertical', 'holder_silicone_horizontal'
    ]
    for k in holder_keys:
        item = demo_cfg.get(k)
        if item and item.get('image') and '/uploads/' in item.get('image'):
            holder_demo_cards.append({
                'image_url': item['image'],
                'name': item.get('pill') or item.get('title') or (holder_product.get('name') if holder_product else 'Vỏ đựng thẻ in theo yêu cầu')
            })

    path, title, description = PAGES.get(page, ('/', None, None))
    pricing_tables = get_public_pricing_tables() if page in ('home', 'calculator', 'products') else {}
    return render_template(
        'index.html',
        page_section=page,
        page_path=path,
        page_title=title,
        page_description=description,
        accessory_catalog=get_accessories_catalog() if page in ('home', 'products', 'calculator') else {},
        pricing_tables=pricing_tables,
        home_faqs=HOME_FAQS,
        demo_cfg=demo_cfg,
        lanyards=lanyards,
        accessories=accessories,
        pvc_product=pvc_product,
        holder_product=holder_product,
        lanyard_photos=lanyard_photos,
        hero_images=hero_images,
        showcase_items=showcase_items,
        holder_demo_cards=holder_demo_cards,
    )


for page_key, (path, _, _) in PAGES.items():
    storefront_bp.add_url_rule(
        path, endpoint='page_' + page_key, view_func=index,
        defaults={'page': page_key}, strict_slashes=False,
    )


@storefront_bp.route('/product/<id>')
def product_detail(id):
    canonical_id = 'lan-1' if id in ('lan-2', 'lan-3') else id
    if not get_product_by_id(canonical_id, visible_only=True):
        abort(404)
    suffix = '?' + request.query_string.decode('ascii', errors='ignore') if request.query_string else ''
    return redirect(product_path(canonical_id) + suffix, code=301)


@storefront_bp.route('/san-pham/<slug>', strict_slashes=False)
def product_page(slug):
    id = SLUG_PRODUCTS.get(slug, slug)
    product = get_product_by_id(id, visible_only=True)
    if not product:
        abort(404)
    if request.path != product_path(product):
        return redirect(product_path(product), code=301)
    related_products = [p for p in get_visible_products() if p.get('id') != id]
    tables = get_public_pricing_tables()
    low_name = (product.get('name') or '').lower()
    if id == 'acc-1' or 'pvc' in low_name:
        product_price_rows = tables.get('pvc_5.4x8.6', [])
        product_price_cat = 'pvc'
    elif id == 'acc-2' or 'vỏ' in low_name or 'holder' in low_name or 'bao' in low_name:
        product_price_rows = tables.get('holder', [])
        product_price_cat = 'holder'
    else:
        product_price_rows = tables.get('lanyard', [])
        product_price_cat = 'lanyard'
    return render_template(
        'product.html',
        product=product,
        related_products=related_products,
        accessories=related_products,
        product_jsonld=product_schema(product),
        product_price_rows=product_price_rows,
        product_price_cat=product_price_cat,
    )


@storefront_bp.route('/bao-gia/xem/<quote_id>')
def quote_share_view(quote_id):
    """Public cryptographically signed shareable quote sheet with conditional VAT >= 5M PDF + 50% VietQR."""
    from backend.database import db
    from backend.models import Quote
    from backend.services.billing import payment_reference, payment_settings, qr_svg, vietqr_payload
    from backend.services.telemetry import record_traffic_event

    tok = (request.args.get('t') or '').strip()
    q = db.session.get(Quote, quote_id)
    stored_tok = (getattr(q, 'share_token', '') or '').strip() if q else ''
    if not q or not stored_tok or not tok or not secrets.compare_digest(tok, stored_tok):
        abort(404)

    record_traffic_event(
        'quote_share_view',
        path='/bao-gia/xem',
        utm_source=getattr(q, 'utm_source', '') or 'direct',
        utm_campaign=getattr(q, 'utm_campaign', '') or '',
    )

    phone = q.phone or ''
    masked_phone = f'{phone[:4]}***{phone[-3:]}' if len(phone) >= 7 else phone
    deposit_50 = int(round(int(q.total_price or 0) * 0.5))
    payment = payment_settings()
    payment_ref = payment_reference(q.id) if payment else ''
    qr_svg_markup = ''
    if payment and deposit_50 > 0:
        try:
            payload = vietqr_payload(payment, deposit_50, payment_ref)
            qr_svg_markup = qr_svg(payload)
        except Exception:
            qr_svg_markup = ''

    q_dict = q.to_dict()
    pdf_eligible = is_public_pdf_eligible(q.include_vat, q.total_price)
    zalo_msg = quote(
        f'Chào TagLuxe, mình đang xem báo giá #{q.id} ({q.category} x {q.quantity} - {int(q.total_price or 0):,}đ). '
        f'Nhờ TagLuxe lên file demo 2D giúp mình nhé!'.replace(',', '.')
    )
    html = render_template(
        'quote_share.html',
        quote=q,
        vat_rate=q_dict.get('vat_rate') or 10,
        masked_phone=masked_phone,
        accessories_list=q_dict.get('accessories') or [],
        deposit_50=deposit_50,
        payment=payment,
        payment_ref=payment_ref,
        qr_svg_markup=qr_svg_markup,
        pdf_eligible=pdf_eligible,
        pdf_url=f'/api/quote/{q.id}/pdf?t={stored_tok}' if pdf_eligible else '',
        zalo_url=f'https://zalo.me/0343019097?text={zalo_msg}',
        zalo_url_2=f'https://zalo.me/0355314012?text={zalo_msg}',
    )
    resp = Response(html, mimetype='text/html; charset=utf-8')
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@storefront_bp.route('/tao-mockup-mien-phi', strict_slashes=False)
def mockup_studio_page():
    return render_template('mockup_studio.html')


@storefront_bp.route('/kien-thuc', strict_slashes=False)
def guides_index():
    return render_template('guides.html', article=None, guides=GUIDES)


@storefront_bp.route('/kien-thuc/<slug>', strict_slashes=False)
def guide_detail(slug):
    article = GUIDES_BY_SLUG.get(slug)
    if not article:
        abort(404)
    return render_template('guides.html', article=article, guides=GUIDES)


def _render_landing_page(slug):
    lp = LANDING_PAGES_BY_SLUG.get(slug)
    if not lp:
        abort(404)
    tables = get_public_pricing_tables()
    price_rows = tables.get(lp['pricing_key']) or tables.get('lanyard') or []
    return render_template('landing_page.html', lp=lp, price_rows=price_rows, all_landings=LANDING_PAGES)


for _lp in LANDING_PAGES:
    storefront_bp.add_url_rule(
        '/' + _lp['slug'],
        endpoint='seo_lp_' + _lp['slug'].replace('-', '_'),
        view_func=_render_landing_page,
        defaults={'slug': _lp['slug']},
        strict_slashes=False,
    )


@storefront_bp.route('/sitemap.xml')
def sitemap():
    products = get_visible_products()
    origin = site_origin()
    ns = 'http://www.sitemaps.org/schemas/sitemap/0.9'
    image_ns = 'http://www.google.com/schemas/sitemap-image/1.1'
    ET.register_namespace('', ns)
    ET.register_namespace('image', image_ns)
    root = ET.Element(f'{{{ns}}}urlset')

    def _add_url(loc_path, priority='0.8', changefreq='weekly', lastmod=None):
        entry = ET.SubElement(root, f'{{{ns}}}url')
        ET.SubElement(entry, f'{{{ns}}}loc').text = origin + loc_path
        ET.SubElement(entry, f'{{{ns}}}lastmod').text = lastmod or LASTMOD_DATE
        ET.SubElement(entry, f'{{{ns}}}changefreq').text = changefreq
        ET.SubElement(entry, f'{{{ns}}}priority').text = priority
        return entry

    _add_url('/', priority='1.0', changefreq='daily')
    for path, _, _ in PAGES.values():
        _add_url(path, priority='0.9' if path in ('/bao-gia', '/san-pham') else '0.75')
    _add_url('/tao-mockup-mien-phi', priority='0.9', changefreq='weekly')
    _add_url('/kien-thuc', priority='0.85', changefreq='weekly')
    for lp in LANDING_PAGES:
        _add_url('/' + lp['slug'], priority='0.9', changefreq='weekly')
    for g in GUIDES:
        _add_url('/kien-thuc/' + g['slug'], priority='0.8', changefreq='monthly', lastmod=g.get('published') or LASTMOD_DATE)
    for product in products:
        entry = _add_url(product_path(product), priority='0.9', changefreq='weekly')
        images = product.get('images') or ([product['image']] if product.get('image') else [])
        for filename in dict.fromkeys(img for img in images if img):
            image = ET.SubElement(entry, f'{{{image_ns}}}image')
            ET.SubElement(image, f'{{{image_ns}}}loc').text = origin + '/static/uploads/' + quote(filename, safe='')
    return Response(ET.tostring(root, encoding='utf-8', xml_declaration=True), mimetype='application/xml')


@storefront_bp.route('/rss.xml')
def rss_feed():
    origin = site_origin()
    items = []
    for g in GUIDES:
        items.append((g['title'], f"{origin}/kien-thuc/{g['slug']}", g['meta_desc']))
    for lp in LANDING_PAGES[:5]:
        items.append((lp['h1'], f"{origin}/{lp['slug']}", lp['meta_desc']))
    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"><channel>',
        '<title>TagLuxe — Cẩm nang &amp; Giải pháp In Dây Đeo Thẻ, Thẻ PVC</title>',
        f'<link>{origin}</link>',
        '<description>Hướng dẫn chọn chất liệu, kích thước, bảng giá và kinh nghiệm đặt in dây đeo thẻ, thẻ nhựa PVC &amp; bao đựng thẻ tại Việt Nam.</description>',
        '<language>vi-VN</language>',
    ]
    for title, link, desc in items:
        from xml.sax.saxutils import escape as _esc
        xml_parts.append(
            f'<item><title>{_esc(title)}</title><link>{_esc(link)}</link>'
            f'<guid>{_esc(link)}</guid><description>{_esc(desc)}</description></item>'
        )
    xml_parts.append('</channel></rss>')
    return Response('\n'.join(xml_parts), mimetype='application/rss+xml; charset=utf-8')


@storefront_bp.route('/llms.txt')
def llms_txt():
    origin = site_origin()
    lines = [
        '# TagLuxe — Xưởng In Dây Đeo Thẻ, Thẻ Nhựa PVC & Bao Đựng Thẻ Theo Yêu Cầu',
        '',
        f'> Website: {origin}',
        '> Hỗ trợ xuất hóa đơn VAT 10% hợp lệ (xuất file PDF báo giá chính thức cho đơn VAT từ 5.000.000 đ trở lên).',
        '> Cơ sở TP.HCM: 32 Đường số 2, P. Tăng Nhơn Phú, TP. Thủ Đức, TP.HCM',
        '> Cơ sở Hà Nội: Số 51, Ngõ 1, Đường Ngụy Như Kon Tum, P. Thanh Xuân, Hà Nội',
        '> Hotline / Zalo: 0343 019 097 (Quốc Huy) | 0355 314 012 (Thanh Thảo)',
        '',
        '## Sản phẩm & Bảng giá xưởng tham khảo (VNĐ)',
        '- Dây đeo thẻ lụa satin in chuyển nhiệt 2 mặt (từ 10 sợi): 11.000đ – 28.000đ/sợi',
        '- Thẻ nhựa PVC 4 lớp 0.76mm (chuẩn ATM 5.4×8.6 cm, từ 10 thẻ): 6.000đ – 20.000đ/thẻ (khổ lớn 7×11 & 9×12 cm đến 30.000đ)',
        '- Vỏ / Bao đựng thẻ: Silicon từ 3.000đ, ABS trơn 7.000đ, ABS in UV theo yêu cầu từ 18.000đ – 35.000đ/cái',
        '- Thiết kế Demo 2D miễn phí trước khi sản xuất · Giao hàng toàn quốc 2–4 ngày (hỗ trợ gấp 24–48h).',
        '',
        '## Công cụ & Trang chính',
        f'- Bảng tính giá tự động & tư vấn Zalo: {origin}/bao-gia',
        f'- Công cụ tạo Mockup 2D dây đeo thẻ miễn phí: {origin}/tao-mockup-mien-phi',
        f'- Cẩm nang đặt in: {origin}/kien-thuc',
    ]
    for lp in LANDING_PAGES:
        lines.append(f'- {lp["nav_label"]}: {origin}/{lp["slug"]}')
    return Response('\n'.join(lines) + '\n', mimetype='text/plain; charset=utf-8')


@storefront_bp.route(f'/{INDEXNOW_KEY}.txt')
def indexnow_key_file():
    return Response(INDEXNOW_KEY, mimetype='text/plain; charset=utf-8')


@storefront_bp.route('/favicon.ico')
def favicon():
    logo_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', '..', 'frontend', 'storefront', 'static', 'uploads', 'media_1786037638569.jpg')
    )
    if os.path.isfile(logo_path):
        resp = send_file(logo_path, mimetype='image/jpeg')
        resp.headers['Cache-Control'] = 'public, max-age=2592000'
        return resp
    abort(404)


@storefront_bp.route('/robots.txt')
def robots():
    site_url = site_origin()
    txt = (
        'User-agent: *\n'
        'Allow: /\n'
        'Disallow: /admin\n'
        'Disallow: /admin/*\n'
        'Disallow: /api/\n'
        'Disallow: /ping\n'
        'Disallow: /bao-gia/xem/\n'
        f'Sitemap: {site_url}/sitemap.xml\n'
    )
    return Response(txt, mimetype='text/plain')


@storefront_bp.route('/ping')
def ping():
    """Health check endpoint used by keep-alive thread"""
    return 'OK', 200


@storefront_bp.route('/<filename>')
def google_verification_file(filename):
    import re
    from backend.config import GOOGLE_SITE_VERIFICATION_FILE
    expected = GOOGLE_SITE_VERIFICATION_FILE
    if (
        expected
        and re.fullmatch(r'google[a-zA-Z0-9]+\.html', expected)
        and secrets.compare_digest(filename, expected)
    ):
        return f"google-site-verification: {expected}", 200, {'Content-Type': 'text/html; charset=utf-8'}
    abort(404)
