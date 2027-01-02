"""
Unified Business Document Engine for TAGLUXE / Công ty TNHH Đầu tư & Phát triển Công nghệ Đức Anh.

Generates print-ready PDF (ReportLab + VNSerif/Times metrics) and editable Microsoft Word (.docx,
pure-Python OpenXML with zero extra dependencies) for 3 official document types:
  1. `quote`    — BẢNG BÁO GIÁ (matches `BÁO_GIÁ_-CCN.pdf` with Duc Anh corporate letterhead)
  2. `contract` — HỢP ĐỒNG KINH TẾ (matches `Hợp_đồng_review.docx` with full clauses & NDA)
  3. `handover` — BIÊN BẢN BÀN GIAO HÀNG HÓA (styled on `BÁO_GIÁ_-CCN.pdf` corporate letterhead)
"""
import io
import os
import re
import unicodedata
import zipfile
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from backend.services.quote_pdf import (
    _HEADER_BLUE,
    _LETTERHEAD_PATH,
    _ensure_fonts,
    _fmt_dot,
    _fmt_vnd_compact,
    _normalize_description_lines,
    _parse_quote_date,
    _safe_filename,
    generate_quote_pdf_bytes,
)
from backend.time_utils import vietnam_now

DOC_TYPE_META = {
    'quote': {'label': 'Bảng báo giá', 'short': 'Báo giá', 'prefix': 'BG', 'color': '#0284C7'},
    'contract': {'label': 'Hợp đồng kinh tế', 'short': 'Hợp đồng', 'prefix': 'HD', 'color': '#14533C'},
    'handover': {'label': 'Biên bản bàn giao', 'short': 'Bàn giao', 'prefix': 'BB', 'color': '#B45309'},
}

DEFAULT_BUSINESS_ISSUER = {
    'company_name': 'CÔNG TY TNHH ĐẦU TƯ VÀ PHÁT TRIỂN CÔNG NGHỆ ĐỨC ANH',
    'contract_company_name': 'CÔNG TY TNHH ĐẦU TƯ & PHÁT TRIỂN CÔNG NGHỆ ĐỨC ANH',
    'representative': 'Ông LƯƠNG PHÚ HÀO',
    'representative_title': 'Giám đốc',
    'address': 'Tầng 5 tòa nhà Saigon Bank, 16 Phố Ngụy Như Kon Tum, Phường Thanh Xuân, Hà Nội, Việt Nam',
    'tax_code': '0101547663',
    'phone': '0943 136 146',
    'bank_account_name': 'CÔNG TY TNHH ĐẦU TƯ & PHÁT TRIỂN CÔNG NGHỆ ĐỨC ANH',
    'bank_account_number': '0821100117006',
    'bank_name': 'Ngân hàng TMCP Quân Đội - Chi nhánh Thăng Long – PGD Nhân Chính',
    'city': 'TP.HCM',
    'department': 'Phòng Kinh doanh',
    'sender_name': 'Phòng Kinh doanh',
    'sender_phone': '0343 019 097',
}

DEFAULT_CONTRACT_TERMS = {
    'quality_requirement': 'Chất lượng màu bản in đạt yêu cầu như bản test',
    'delivery_lead_time': 'Bên B sẽ giao hàng sau 7 ngày kể từ khi nhận được tiền cọc (không tính chủ nhật và ngày lễ).',
    'payment_terms': 'Bên A thanh toán cho Bên B 100% giá trị hợp đồng bằng hình thức chuyển khoản.',
    'copies_text': '04 bản (có giá trị pháp lý như nhau), mỗi bên giữ 02 bản.',
    'include_nda': True,
}

DEFAULT_HANDOVER_TERMS = {
    'acceptance_status': 'Đủ số lượng, đúng mẫu mã, quy cách và chất lượng theo bản duyệt mẫu.',
    'handover_notes': 'Hai bên đã kiểm đếm trực tiếp và xác nhận hàng hóa nguyên vẹn khi giao nhận.',
    'show_prices': True,
}

NDA_PARAGRAPHS = [
    'Thông tin bảo mật: là những thông tin thuộc bí mật kinh doanh và tài sản sở hữu trí tuệ và toàn bộ các thông tin, tài liệu khác liên quan Hợp Đồng này, bất kỳ sản phẩm/thông tin hợp tác giữa hai bên được lưu hành dưới bất kỳ hình thức nào mà hai Bên biết hoặc tiếp cận được trước, trong và sau quá trình thực hiện Hợp Đồng.',
    'Hai bên có trách nhiệm và cam kết bảo mật, không được sao chép, cung cấp một phần hay toàn bộ thông tin bảo mật cho bất kỳ bên thứ ba nào biết khi chưa có sự chấp thuận bằng văn bản của bên có quyền sở hữu đối với thông tin bảo mật. Không được sử dụng thông tin bảo mật mà các bên đã cung cấp cho nhau phục vụ cho các mục đích khác ngoài nội dung Hợp Đồng này. Bên nào vi phạm nghĩa vụ bảo mật thông tin nêu ở đây phải có trách nhiệm khắc phục hậu quả một cách kịp thời và bồi thường toàn bộ thiệt hại thực tế (nếu có) cho bên còn lại.',
    'Hai bên thống nhất nghĩa vụ bảo mật thông tin được áp dụng cho tất cả nhân viên của hai bên và bất kỳ bên thứ ba liên quan, không giới hạn trong những người liên quan tham gia trực tiếp, gián tiếp nhằm mục đích thực hiện Hợp Đồng này, nhưng vì lý do nào đó có thể biết hoặc tiếp cận được thông tin bảo mật.',
    'Một bên không bị xem là vi phạm nghĩa vụ bảo mật thông tin theo quy định tại điều này nếu như thông tin bảo mật đó:',
    '+ Hiện tại hoặc sau đó được công khai mà không do lỗi của bên tiếp nhận thông tin.',
    '+ Có thể chứng minh là thuộc quyền sở hữu của bên tiếp nhận tại thời điểm tiết lộ và không trực tiếp hoặc gián tiếp lấy thông tin trước đó từ bên tiết lộ, hoặc có sẵn một cách hợp pháp từ bên thứ ba mà không có nghĩa vụ bảo mật.',
    'Hai bên cam kết bảo mật những thông tin bảo mật vô thời hạn; không được phép sao chép, cung cấp hoặc để rò rỉ thông tin mật cho bên thứ ba nếu không có sự đồng ý trước bằng văn bản của bên còn lại.',
    'Trong trường hợp thông tin bị rò rỉ hoặc bị tiết lộ cho những cá nhân, công ty, tổ chức không có liên quan đến nội dung Hợp Đồng này thì bên còn lại có quyền chấm dứt Hợp Đồng này và yêu cầu bồi thường thiệt hại.',
    'Nghĩa vụ bảo mật thông tin của Hợp Đồng này vẫn còn có giá trị pháp lý khi Hợp Đồng kết thúc hoặc chấm dứt trong thời hạn 02 (hai) năm.',
]


def _read_three_digits(num: int, full_hundreds: bool) -> str:
    digits = ['không', 'một', 'hai', 'ba', 'bốn', 'năm', 'sáu', 'bảy', 'tám', 'chín']
    h = num // 100
    t = (num % 100) // 10
    u = num % 10
    parts = []
    if h > 0 or full_hundreds:
        parts.append(f'{digits[h]} trăm')
        if t == 0 and u > 0:
            parts.append('lẻ')
    if t > 1:
        parts.append(f'{digits[t]} mươi')
        if u == 1:
            parts.append('mốt')
        elif u == 4:
            parts.append('tư')
        elif u == 5:
            parts.append('lăm')
        elif u > 0:
            parts.append(digits[u])
    elif t == 1:
        parts.append('mười')
        if u == 5:
            parts.append('lăm')
        elif u > 0:
            parts.append(digits[u])
    else:
        if u > 0:
            parts.append(digits[u])
    return ' '.join(parts)


def vnd_to_vietnamese_words(amount: int) -> str:
    """Converts an integer VND amount into formal Vietnamese legal wording."""
    val = int(round(amount or 0))
    if val == 0:
        return 'Không đồng.'
    negative = val < 0
    val = abs(val)
    scales = ['', 'nghìn', 'triệu', 'tỷ', 'nghìn tỷ', 'triệu tỷ']
    groups = []
    while val > 0:
        groups.append(val % 1000)
        val //= 1000
    parts = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        full_h = idx < len(groups) - 1
        chunk = _read_three_digits(g, full_h)
        scale = scales[idx] if idx < len(scales) else ''
        parts.append(f'{chunk} {scale}'.strip())
    sentence = ' '.join(parts).strip()
    if negative:
        sentence = 'âm ' + sentence
    if not sentence:
        return 'Không đồng.'
    sentence = sentence[0].upper() + sentence[1:]
    return f'{sentence} đồng.'


def customer_initials(name: str) -> str:
    """Extracts 2-5 uppercase initials from a company/customer name for contract numbers."""
    src = (name or '').strip().replace('Đ', 'D').replace('đ', 'd')
    norm = unicodedata.normalize('NFKD', src).encode('ascii', 'ignore').decode('ascii')
    skip = {'CONG', 'TY', 'TNHH', 'CO', 'PHAN', 'CP', 'TM', 'DV', 'SX', 'XNK', 'VA', 'MT', 'MTV', 'MOT', 'THANH', 'VIEN'}
    tokens = [w.upper() for w in re.findall(r'[A-Za-z0-9]+', norm)]
    meaningful = [w for w in tokens if w not in skip] or tokens
    if not meaningful:
        return 'KH'
    if len(meaningful) == 1:
        return meaningful[0][:4].upper()
    return ''.join(w[0] for w in meaningful[:4]).upper()


def suggest_doc_number(doc_type: str, customer_name: str, doc_date: date) -> str:
    initials = customer_initials(customer_name)
    if doc_type == 'contract':
        return f'{doc_date.day:02d}{doc_date.month:02d}/{doc_date.year}/HĐKT/ĐA-{initials}'
    if doc_type == 'handover':
        return f'{doc_date.day:02d}{doc_date.month:02d}/{doc_date.year}/BBBG/ĐA-{initials}'
    return f'BG-{doc_date.strftime("%Y%m%d")}-{initials}'


def get_issuer_config(saved_override: dict = None) -> dict:
    cfg = dict(DEFAULT_BUSINESS_ISSUER)
    if isinstance(saved_override, dict):
        for k in cfg:
            val = saved_override.get(k)
            if isinstance(val, str) and val.strip():
                cfg[k] = val.strip()
    return cfg


def normalize_document_payload(raw: dict, issuer_defaults: dict = None) -> dict:
    """Normalizes form/JSON document input into a clean canonical structure for saving & rendering."""
    doc_type = str(raw.get('doc_type') or 'quote').strip().lower()
    if doc_type not in DOC_TYPE_META:
        doc_type = 'quote'

    issuer = get_issuer_config(issuer_defaults)
    for k in (
        'company_name', 'contract_company_name', 'representative', 'representative_title',
        'address', 'tax_code', 'phone', 'bank_account_name', 'bank_account_number',
        'bank_name', 'city', 'department', 'sender_name', 'sender_phone',
    ):
        form_k = f'issuer_{k}'
        v = raw.get(form_k) if form_k in raw else raw.get(k)
        if isinstance(v, str) and v.strip():
            issuer[k] = v.strip()

    doc_date = _parse_quote_date(raw.get('doc_date') or raw.get('quote_date'))
    customer_name = (
        str(raw.get('customer_name') or '').strip()
        or str(raw.get('recipient') or '').strip()
        or 'QUÝ KHÁCH HÀNG'
    )
    doc_number = str(raw.get('doc_number') or '').strip() or suggest_doc_number(doc_type, customer_name, doc_date)

    raw_items = raw.get('items') or []
    items = []
    subtotal = 0
    total_qty = 0
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        name = str(it.get('name') or '').strip()
        if not name:
            continue
        unit = str(it.get('unit') or 'Cái').strip() or 'Cái'
        try:
            qty = max(1, int(float(it.get('quantity') or 1)))
        except (TypeError, ValueError):
            qty = 1
        try:
            unit_price = max(0, int(round(float(it.get('unit_price') or 0))))
        except (TypeError, ValueError):
            unit_price = 0
        raw_total = it.get('total_price')
        try:
            line_total = max(0, int(round(float(raw_total)))) if raw_total not in (None, '') else qty * unit_price
        except (TypeError, ValueError):
            line_total = qty * unit_price
        if unit_price == 0 and line_total > 0:
            unit_price = int(round(line_total / qty))
        desc_lines = _normalize_description_lines(it.get('description'))
        condition = str(it.get('condition') or '').strip() or 'Đủ SL, đạt chuẩn'
        subtotal += line_total
        total_qty += qty
        items.append({
            'name': name,
            'unit': unit,
            'quantity': qty,
            'unit_price': unit_price,
            'total_price': line_total,
            'description': desc_lines,
            'condition': condition,
        })

    if not items:
        raise ValueError('Vui lòng nhập ít nhất 1 dòng sản phẩm / hạng mục.')

    try:
        discount_pct = max(0.0, min(90.0, float(raw.get('discount_pct') or 0)))
    except (TypeError, ValueError):
        discount_pct = 0.0
    try:
        discount_amount = max(0, int(round(float(raw.get('discount_amount') or 0))))
    except (TypeError, ValueError):
        discount_amount = 0
    if discount_amount == 0 and discount_pct > 0:
        discount_amount = int(round(subtotal * (discount_pct / 100.0)))

    include_vat = bool(raw.get('include_vat', True))
    try:
        vat_rate = max(0.0, min(30.0, float(raw.get('vat_rate', 10) if raw.get('vat_rate') not in (None, '') else 10)))
    except (TypeError, ValueError):
        vat_rate = 10.0
    if not include_vat:
        vat_rate = 0.0
    vat_rate_label = f'{int(vat_rate)}' if vat_rate.is_integer() else f'{vat_rate:g}'

    taxable = max(0, subtotal - discount_amount)
    vat_amount = int(round(taxable * (vat_rate / 100.0))) if (include_vat and vat_rate > 0) else 0
    grand_total = taxable + vat_amount

    try:
        validity_days = max(1, int(raw.get('validity_days') or 60))
    except (TypeError, ValueError):
        validity_days = 60

    work_summary = str(raw.get('work_summary') or '').strip()
    if not work_summary:
        unique_names = []
        for it in items:
            if it['name'] not in unique_names:
                unique_names.append(it['name'])
        work_summary = 'In ấn & cung cấp ' + ', '.join(unique_names)

    return {
        'doc_type': doc_type,
        'doc_number': doc_number,
        'doc_date': doc_date.isoformat(),
        'customer_name': customer_name,
        'customer_address': str(raw.get('customer_address') or '').strip(),
        'customer_rep': str(raw.get('customer_rep') or '').strip(),
        'customer_rep_title': str(raw.get('customer_rep_title') or '').strip(),
        'customer_tax_code': str(raw.get('customer_tax_code') or '').strip(),
        'customer_phone': str(raw.get('customer_phone') or '').strip(),
        'delivery_address': str(raw.get('delivery_address') or raw.get('customer_address') or '').strip(),
        'receiver_name': str(raw.get('receiver_name') or raw.get('customer_rep') or '').strip(),
        'receiver_phone': str(raw.get('receiver_phone') or raw.get('customer_phone') or '').strip(),
        'contract_ref': str(raw.get('contract_ref') or '').strip(),
        'lead_time': str(raw.get('lead_time') or '5 ngày kể từ ngày nhận cọc (không tính chủ nhật và ngày lễ).').strip(),
        'validity_days': validity_days,
        'payment_method': str(raw.get('payment_method') or 'Chuyển khoản').strip(),
        'work_summary': work_summary,
        'quality_requirement': str(raw.get('quality_requirement') or DEFAULT_CONTRACT_TERMS['quality_requirement']).strip(),
        'delivery_lead_time': str(raw.get('delivery_lead_time') or DEFAULT_CONTRACT_TERMS['delivery_lead_time']).strip(),
        'payment_terms': str(raw.get('payment_terms') or DEFAULT_CONTRACT_TERMS['payment_terms']).strip(),
        'copies_text': str(raw.get('copies_text') or DEFAULT_CONTRACT_TERMS['copies_text']).strip(),
        'include_nda': bool(raw.get('include_nda', True)),
        'show_prices': bool(raw.get('show_prices', True)),
        'acceptance_status': str(raw.get('acceptance_status') or DEFAULT_HANDOVER_TERMS['acceptance_status']).strip(),
        'handover_notes': str(raw.get('handover_notes') or '').strip(),
        'items': items,
        'total_qty': total_qty,
        'subtotal': subtotal,
        'discount_pct': discount_pct,
        'discount_amount': discount_amount,
        'include_vat': include_vat and vat_rate > 0,
        'vat_rate': vat_rate,
        'vat_rate_label': vat_rate_label,
        'vat_amount': vat_amount,
        'grand_total': grand_total,
        'amount_in_words': vnd_to_vietnamese_words(grand_total),
        'issuer': issuer,
        'source_quote_id': str(raw.get('source_quote_id') or '').strip(),
        'source_order_id': str(raw.get('source_order_id') or '').strip(),
        'parent_doc_id': str(raw.get('parent_doc_id') or '').strip(),
    }


def _build_quote_spec(payload: dict) -> dict:
    issuer = payload['issuer']
    return {
        'recipient': payload['customer_name'],
        'delivery_address': payload['delivery_address'] or payload['customer_address'],
        'quote_date': payload['doc_date'],
        'quote_code': payload['doc_number'],
        'include_vat': payload['include_vat'],
        'vat_rate': payload['vat_rate'],
        'discount_pct': payload['discount_pct'],
        'discount_amount': payload['discount_amount'],
        'validity_days': payload['validity_days'],
        'lead_time': payload['lead_time'],
        'payment_method': payload['payment_method'],
        'company_name': issuer['company_name'],
        'bank_account_name': issuer['bank_account_name'],
        'bank_account_number': issuer['bank_account_number'],
        'bank_name': issuer['bank_name'],
        'city': issuer['city'],
        'department': issuer['department'],
        'items': payload['items'],
    }


def generate_contract_pdf_bytes(payload: dict) -> tuple[bytes, str]:
    """Generates an A4 Vietnamese Economic Contract PDF faithful to `Hợp_đồng_review.docx`."""
    _ensure_fonts()
    d = _parse_quote_date(payload['doc_date'])
    issuer = payload['issuer']

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=50,
        rightMargin=46,
        topMargin=36,
        bottomMargin=38,
        title=f"Hợp đồng kinh tế - {payload['customer_name']}",
        author=issuer['contract_company_name'],
    )

    s_motto1 = ParagraphStyle('C_Motto1', fontName='VNSerif-Bold', fontSize=11, leading=14, alignment=TA_CENTER)
    s_motto2 = ParagraphStyle('C_Motto2', fontName='VNSerif-Bold', fontSize=11, leading=14, alignment=TA_CENTER, spaceAfter=3)
    s_title = ParagraphStyle('C_Title', fontName='VNSerif-Bold', fontSize=13.5, leading=17, alignment=TA_CENTER, spaceBefore=7, spaceAfter=1)
    s_sub = ParagraphStyle('C_Sub', fontName='VNSerif-BoldItalic', fontSize=10.5, leading=14, alignment=TA_CENTER, spaceAfter=7)
    s_legal = ParagraphStyle('C_Legal', fontName='VNSerif-Italic', fontSize=10.2, leading=13.5, alignment=TA_JUSTIFY, spaceAfter=2)
    s_body = ParagraphStyle('C_Body', fontName='VNSerif', fontSize=10.5, leading=14, alignment=TA_JUSTIFY, spaceAfter=2.5)
    s_body_ind = ParagraphStyle('C_BodyInd', fontName='VNSerif', fontSize=10.5, leading=14, alignment=TA_JUSTIFY, leftIndent=14, spaceAfter=2)
    s_clause = ParagraphStyle('C_Clause', fontName='VNSerif-Bold', fontSize=10.8, leading=14.5, alignment=TA_LEFT, spaceBefore=6, spaceAfter=2.5)
    s_subclause = ParagraphStyle('C_SubClause', fontName='VNSerif-Bold', fontSize=10.5, leading=14, alignment=TA_LEFT, spaceBefore=3, spaceAfter=1.5)
    s_party_lbl = ParagraphStyle('C_PartyLbl', fontName='VNSerif-Bold', fontSize=10.5, leading=13.8, alignment=TA_LEFT)
    s_party_val = ParagraphStyle('C_PartyVal', fontName='VNSerif', fontSize=10.5, leading=13.8, alignment=TA_LEFT)
    s_th = ParagraphStyle('C_TH', fontName='VNSerif-Bold', fontSize=9.8, leading=12.5, alignment=TA_CENTER)
    s_td = ParagraphStyle('C_TD', fontName='VNSerif', fontSize=9.8, leading=13, alignment=TA_LEFT)
    s_td_c = ParagraphStyle('C_TDC', fontName='VNSerif', fontSize=9.8, leading=13, alignment=TA_CENTER)
    s_td_r = ParagraphStyle('C_TDR', fontName='VNSerif', fontSize=9.8, leading=13, alignment=TA_RIGHT)
    s_td_b = ParagraphStyle('C_TDB', fontName='VNSerif-Bold', fontSize=9.8, leading=13, alignment=TA_LEFT)
    s_td_rb = ParagraphStyle('C_TDRB', fontName='VNSerif-Bold', fontSize=9.8, leading=13, alignment=TA_RIGHT)
    s_words = ParagraphStyle('C_Words', fontName='VNSerif-BoldItalic', fontSize=10.4, leading=14, alignment=TA_LEFT, spaceBefore=4, spaceAfter=4)
    s_sig_h = ParagraphStyle('C_SigH', fontName='VNSerif-Bold', fontSize=11, leading=14, alignment=TA_CENTER)
    s_sig_s = ParagraphStyle('C_SigS', fontName='VNSerif-Italic', fontSize=9.6, leading=12.5, alignment=TA_CENTER)

    story = []
    story.append(Paragraph('CỘNG HOÀ XÃ HỘI CHỦ NGHĨA VIỆT NAM', s_motto1))
    story.append(Paragraph('Độc lập - Tự do - Hạnh phúc', s_motto2))
    story.append(HRFlowable(width='32%', thickness=0.8, color=colors.black, hAlign='CENTER', spaceBefore=0, spaceAfter=6))
    story.append(Paragraph('HỢP ĐỒNG KINH TẾ', s_title))
    story.append(Paragraph(f'SỐ: {escape(payload["doc_number"])}', s_sub))

    story.append(Paragraph(
        'Căn cứ Bộ Luật Dân sự số 91/2015/QH13 của Nước Cộng hoà Xã hội Chủ nghĩa Việt Nam ban hành ngày 24/11/2015; có hiệu lực thi hành ngày 01/01/2017;',
        s_legal,
    ))
    story.append(Paragraph(
        'Căn cứ Luật Thương mại số 36/2005/QH11 ngày 14/06/2005 của Nước Cộng hoà Xã hội Chủ nghĩa Việt Nam, được Quốc hội thông qua ngày 14/06/2005 và có hiệu lực kể từ ngày 01/01/2006;',
        s_legal,
    ))
    story.append(Paragraph('Căn cứ vào năng lực và nhu cầu của hai bên;', s_legal))
    story.append(Spacer(1, 4))
    story.append(Paragraph(
        f'Hôm nay, ngày {d.day} tháng {d.month} năm {d.year}, tại {escape(issuer["city"])}, chúng tôi gồm:',
        s_body,
    ))

    def _party_table(rows_kv):
        t_rows = [[Paragraph(escape(k), s_party_lbl), Paragraph(v, s_party_val)] for k, v in rows_kv]
        tbl = Table(t_rows, colWidths=[102, 393])
        tbl.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 2),
            ('TOPPADDING', (0, 0), (-1, -1), 1.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
        ]))
        return tbl

    party_a_rows = [('BÊN A', f': <b>{escape(payload["customer_name"].upper())}</b>')]
    if payload['customer_address']:
        party_a_rows.append(('Địa chỉ', f': {escape(payload["customer_address"])}'))
    if payload['customer_rep']:
        title_part = f'&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<b>Chức vụ:</b> {escape(payload["customer_rep_title"])}' if payload['customer_rep_title'] else ''
        party_a_rows.append(('Người đại diện', f': <b>{escape(payload["customer_rep"])}</b>{title_part}'))
    if payload['customer_tax_code']:
        party_a_rows.append(('Mã số thuế', f': {escape(payload["customer_tax_code"])}'))
    if payload['customer_phone']:
        party_a_rows.append(('Điện thoại', f': {escape(payload["customer_phone"])}'))
    story.append(_party_table(party_a_rows))

    story.append(Spacer(1, 3))
    story.append(Paragraph('<b>Và</b>', s_body))

    rep_b_title = f'&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<b>Chức vụ:</b> {escape(issuer["representative_title"])}' if issuer.get('representative_title') else ''
    party_b_rows = [
        ('BÊN B', f': <b>{escape(issuer["contract_company_name"])}</b>'),
        ('Đại diện', f': <b>{escape(issuer["representative"])}</b>{rep_b_title}'),
        ('Địa chỉ', f': {escape(issuer["address"])}'),
        ('Mã số thuế', f': {escape(issuer["tax_code"])}'),
    ]
    story.append(_party_table(party_b_rows))
    story.append(Spacer(1, 5))
    story.append(Paragraph('Sau khi bàn bạc hai bên thống nhất ký kết Hợp đồng cung cấp hàng hoá với nội dung sau:', s_body))

    # ĐIỀU 1
    story.append(Paragraph('ĐIỀU 1: NỘI DUNG HỢP ĐỒNG', s_clause))
    story.append(Paragraph(f'<i>Nội dung công việc cần thực hiện:</i> {escape(payload["work_summary"])}.', s_body))
    story.append(Paragraph('<i>Bảng kê chi tiết:</i>', s_body))

    col_w = [28, 92, 146, 48, 36, 67, 78]  # 495pt exact content width
    t_rows = [[
        Paragraph('STT', s_th),
        Paragraph('HẠNG MỤC', s_th),
        Paragraph('CHI TIẾT', s_th),
        Paragraph('SỐ LƯỢNG', s_th),
        Paragraph('ĐVT', s_th),
        Paragraph('ĐƠN GIÁ', s_th),
        Paragraph('THÀNH TIỀN', s_th),
    ]]
    t_cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#E8EFF7')),
        ('GRID', (0, 0), (-1, -1), 0.65, colors.black),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]
    for idx, it in enumerate(payload['items'], 1):
        detail_html = '<br/>'.join(escape(ln) for ln in it['description']) if it['description'] else '—'
        t_rows.append([
            Paragraph(str(idx), s_td_c),
            Paragraph(escape(it['name']), s_td_b),
            Paragraph(detail_html, s_td),
            Paragraph(_fmt_dot(it['quantity']), s_td_c),
            Paragraph(escape(it['unit']), s_td_c),
            Paragraph(_fmt_vnd_compact(it['unit_price']), s_td_r),
            Paragraph(_fmt_vnd_compact(it['total_price']), s_td_rb),
        ])

    if payload['discount_amount'] > 0:
        r_idx = len(t_rows)
        lbl = f"Chiết khấu ({payload['discount_pct']:g}%)" if payload['discount_pct'] > 0 else 'Chiết khấu'
        t_rows.append([Paragraph(escape(lbl), s_td_b), '', '', '', '', '', Paragraph(f"-{_fmt_vnd_compact(payload['discount_amount'])}", s_td_rb)])
        t_cmds.append(('SPAN', (0, r_idx), (5, r_idx)))

    if payload['include_vat'] and payload['vat_amount'] > 0:
        r_idx = len(t_rows)
        t_rows.append([Paragraph(f"VAT ({payload['vat_rate_label']}%)", s_td_b), '', '', '', '', '', Paragraph(_fmt_vnd_compact(payload['vat_amount']), s_td_rb)])
        t_cmds.append(('SPAN', (0, r_idx), (5, r_idx)))

    r_idx = len(t_rows)
    t_rows.append([Paragraph('TỔNG THANH TOÁN', s_td_b), '', '', '', '', '', Paragraph(_fmt_vnd_compact(payload['grand_total']), s_td_rb)])
    t_cmds.append(('SPAN', (0, r_idx), (5, r_idx)))
    t_cmds.append(('BACKGROUND', (0, r_idx), (-1, r_idx), colors.HexColor('#F8FAFC')))

    tbl = Table(t_rows, colWidths=col_w, repeatRows=1)
    tbl.setStyle(TableStyle(t_cmds))
    story.append(tbl)
    story.append(Paragraph(f'(Bằng chữ: {escape(payload["amount_in_words"])})', s_words))

    story.append(Paragraph('1.3. Yêu cầu đối với dịch vụ:', s_subclause))
    for ln in _normalize_description_lines(payload['quality_requirement']) or [DEFAULT_CONTRACT_TERMS['quality_requirement']]:
        story.append(Paragraph(f'- {escape(ln)}', s_body_ind))

    # ĐIỀU 2
    story.append(Paragraph('ĐIỀU 2: TRÁCH NHIỆM CỦA CÁC BÊN', s_clause))
    story.append(Paragraph('2.1. Trách nhiệm Bên A:', s_subclause))
    story.append(Paragraph('- Cung cấp đầy đủ thông tin sản phẩm, file in và duyệt mẫu trong thời gian sớm nhất để Bên B triển khai sản xuất đúng tiến độ.', s_body_ind))
    story.append(Paragraph('- Phối hợp cùng với Bên B xử lý các tình huống phát sinh trong quá trình thực hiện hợp đồng và thanh toán đúng thời hạn.', s_body_ind))
    story.append(Paragraph('2.2. Trách nhiệm Bên B:', s_subclause))
    story.append(Paragraph('- Thiết kế lên market gửi Bên A duyệt, sau đó triển khai sản xuất, gia công đúng mẫu mã, số lượng và chất lượng tại Điều 1.', s_body_ind))
    story.append(Paragraph('- Đảm bảo các công việc cần thiết để giao hàng đúng tiến độ cam kết.', s_body_ind))
    story.append(Paragraph('- Cung cấp hóa đơn tài chính hợp lệ (nếu có VAT) làm căn cứ để Bên A thanh toán.', s_body_ind))

    # ĐIỀU 3
    story.append(Paragraph('ĐIỀU 3: GIAO HÀNG VÀ PHƯƠNG THỨC THANH TOÁN', s_clause))
    deliv_loc = payload['delivery_address'] or 'Theo yêu cầu của Bên A sau khi in xong.'
    story.append(Paragraph(f'- <b>Địa điểm giao hàng:</b> {escape(deliv_loc)}', s_body_ind))
    story.append(Paragraph(f'- <b>Thời gian giao hàng:</b> {escape(payload["delivery_lead_time"])}', s_body_ind))
    story.append(Paragraph(f'- <b>Phương thức thanh toán:</b> {escape(payload["payment_terms"])}', s_body_ind))
    story.append(Paragraph('- <b>Thông tin chuyển khoản:</b>', s_body_ind))
    story.append(Paragraph(f'+ Tên tài khoản: <b>{escape(issuer["bank_account_name"])}</b>', s_body_ind))
    story.append(Paragraph(f'+ Số tài khoản: <b>{escape(issuer["bank_account_number"])}</b>', s_body_ind))
    story.append(Paragraph(f'+ Ngân hàng: <b>{escape(issuer["bank_name"])}</b>', s_body_ind))

    # ĐIỀU 4
    story.append(Paragraph('ĐIỀU 4: ĐIỀU KHOẢN CHUNG', s_clause))
    story.append(Paragraph(
        'Hai bên cam kết thực hiện nghiêm chỉnh mọi trách nhiệm và nghĩa vụ quy định trong hợp đồng này. Trong quá trình thực hiện hợp đồng, nếu có phát sinh thì hai bên cùng nhau trao đổi giải quyết trên tinh thần hợp tác.',
        s_body,
    ))
    story.append(Paragraph(
        f'Hợp đồng này có hiệu lực kể từ ngày ký và được làm thành {escape(payload["copies_text"])}',
        s_body,
    ))

    # ĐIỀU 5 (Optional NDA matching Hợp_đồng_review.docx)
    if payload.get('include_nda', True):
        story.append(Paragraph('ĐIỀU 5: BẢO MẬT THÔNG TIN', s_clause))
        for p_text in NDA_PARAGRAPHS:
            style_p = s_body_ind if p_text.startswith('+') else s_body
            story.append(Paragraph(escape(p_text), style_p))

    # Signature Block (KeepTogether prevents orphan signatures)
    rep_a_name = escape(payload['customer_rep']) if payload['customer_rep'] else ''
    rep_b_name = escape(issuer['representative']) if issuer.get('representative') else ''
    sig_tbl = Table([
        [Paragraph('ĐẠI DIỆN BÊN A', s_sig_h), Paragraph('ĐẠI DIỆN BÊN B', s_sig_h)],
        [Paragraph('(Ký, ghi rõ họ tên và đóng dấu)', s_sig_s), Paragraph('(Ký, ghi rõ họ tên và đóng dấu)', s_sig_s)],
        [Spacer(1, 58), Spacer(1, 58)],
        [Paragraph(f'<b>{rep_a_name}</b>', s_sig_h), Paragraph(f'<b>{rep_b_name}</b>', s_sig_h)],
    ], colWidths=[247.5, 247.5])
    sig_tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(Spacer(1, 14))
    story.append(KeepTogether([sig_tbl]))

    doc.build(story)
    pdf_bytes = buf.getvalue()
    filename = f'Hop_dong_{_safe_filename(payload["customer_name"])}_{d.strftime("%Y%m%d")}.pdf'
    return pdf_bytes, filename


def generate_handover_pdf_bytes(payload: dict) -> tuple[bytes, str]:
    """Generates an A4 Handover / Delivery Acceptance PDF modeled directly on `BÁO_GIÁ_-CCN.pdf`."""
    _ensure_fonts()
    d = _parse_quote_date(payload['doc_date'])
    issuer = payload['issuer']
    show_prices = bool(payload.get('show_prices', True))

    buf = io.BytesIO()
    page_w, page_h = A4
    side_margin = 27.64  # Exact 540pt table width matching BÁO_GIÁ_-CCN.pdf

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=side_margin,
        rightMargin=side_margin,
        topMargin=110,
        bottomMargin=102,
        title=f"Biên bản bàn giao - {payload['customer_name']}",
        author=issuer['company_name'],
    )

    def _draw_letterhead(canvas, _doc):
        canvas.saveState()
        if os.path.isfile(_LETTERHEAD_PATH):
            canvas.drawImage(_LETTERHEAD_PATH, 0, 0, width=page_w, height=page_h, preserveAspectRatio=False, mask='auto')
        canvas.restoreState()

    s_title = ParagraphStyle('H_Title', fontName='VNSerif-Bold', fontSize=13, leading=16, alignment=TA_CENTER, spaceAfter=1)
    s_sub = ParagraphStyle('H_Sub', fontName='VNSerif-Italic', fontSize=10, leading=13, alignment=TA_CENTER, spaceAfter=5)
    s_body = ParagraphStyle('H_Body', fontName='VNSerif', fontSize=10.4, leading=13.6, alignment=TA_LEFT, leftIndent=12, rightIndent=10, spaceAfter=1.5)
    s_sec = ParagraphStyle('H_Sec', fontName='VNSerif-Bold', fontSize=10.6, leading=14, alignment=TA_LEFT, leftIndent=12, spaceBefore=4, spaceAfter=3.5)
    s_th = ParagraphStyle('H_TH', fontName='VNSerif-Bold', fontSize=10.2, leading=13, alignment=TA_LEFT)
    s_td = ParagraphStyle('H_TD', fontName='VNSerif', fontSize=10.2, leading=13.2, alignment=TA_LEFT)
    s_td_b = ParagraphStyle('H_TDB', fontName='VNSerif-Bold', fontSize=10.2, leading=13.2, alignment=TA_LEFT)
    s_td_desc = ParagraphStyle('H_TDDesc', fontName='VNSerif', fontSize=9.8, leading=12.8, alignment=TA_LEFT, leftIndent=10, firstLineIndent=-8)
    s_words = ParagraphStyle('H_Words', fontName='VNSerif-BoldItalic', fontSize=10.2, leading=13.5, alignment=TA_LEFT, leftIndent=12, spaceBefore=3.5, spaceAfter=3.5)
    s_term = ParagraphStyle('H_Term', fontName='VNSerif', fontSize=10.2, leading=13.5, alignment=TA_LEFT, leftIndent=20, rightIndent=12, spaceAfter=1.5)
    s_sig_d = ParagraphStyle('H_SigD', fontName='VNSerif-Italic', fontSize=10, leading=13, alignment=TA_CENTER)
    s_sig_h = ParagraphStyle('H_SigH', fontName='VNSerif-Bold', fontSize=10.6, leading=13.8, alignment=TA_CENTER)
    s_sig_s = ParagraphStyle('H_SigS', fontName='VNSerif-Italic', fontSize=9.5, leading=12, alignment=TA_CENTER)

    story = []
    story.append(Paragraph('BIÊN BẢN BÀN GIAO HÀNG HÓA', s_title))
    sub_parts = [f'Số: {escape(payload["doc_number"])}']
    if payload.get('contract_ref'):
        sub_parts.append(f'Căn cứ HĐ/Đơn số: {escape(payload["contract_ref"])}')
    story.append(Paragraph(' &nbsp;|&nbsp; '.join(sub_parts), s_sub))

    story.append(Paragraph(
        f'Hôm nay, ngày {d.day} tháng {d.month} năm {d.year}, tại {escape(issuer["city"])}, hai bên tiến hành bàn giao hàng hóa gồm:',
        s_body,
    ))

    # Compact two-party details
    sender_detail = escape(issuer.get('sender_name') or issuer['department'])
    if issuer.get('sender_phone'):
        sender_detail += f' · SĐT: {escape(issuer["sender_phone"])}'
    story.append(Paragraph(f'<b>Bên giao (Bên B): {escape(issuer["company_name"])}</b> — Đại diện giao: {sender_detail}', s_body))

    recv_bits = []
    if payload.get('receiver_name'):
        recv_bits.append(f'Người nhận: <b>{escape(payload["receiver_name"])}</b>')
    if payload.get('receiver_phone'):
        recv_bits.append(f'SĐT: {escape(payload["receiver_phone"])}')
    recv_tail = (' — ' + ' · '.join(recv_bits)) if recv_bits else ''
    story.append(Paragraph(f'<b>Bên nhận (Bên A): {escape(payload["customer_name"])}</b>{recv_tail}', s_body))
    if payload.get('delivery_address'):
        story.append(Paragraph(f'Địa chỉ nhận hàng: {escape(payload["delivery_address"])}', s_term))

    story.append(Paragraph('1.&nbsp;&nbsp;Nội dung hàng hóa bàn giao:', s_sec))

    style_cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), _HEADER_BLUE),
        ('GRID', (0, 0), (-1, -1), 0.75, colors.black),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('TOPPADDING', (0, 0), (-1, 0), 5),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 5),
        ('TOPPADDING', (0, 1), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 4),
    ]

    if show_prices:
        col_widths = [32, 86, 36, 52, 66, 86, 182]  # 540pt
        rows = [[
            Paragraph('STT', s_th),
            Paragraph('Nội dung', s_th),
            Paragraph('ĐVT', s_th),
            Paragraph('Số lượng', s_th),
            Paragraph('Đơn giá<br/>(vnđ)', s_th),
            Paragraph('Thành tiền<br/>(vnđ)', s_th),
            Paragraph('Mô tả / Tình trạng', s_th),
        ]]
        row_num = 1
        for it in payload['items']:
            dlines = list(it['description'])
            if it.get('condition'):
                dlines.append(f'Tình trạng: {it["condition"]}')
            desc_cell = [Paragraph(f'+&nbsp;{escape(ln)}', s_td_desc) for ln in dlines] or Paragraph('Đủ SL, đạt chuẩn', s_td)
            rows.append([
                Paragraph(f'{row_num}.', s_td_b),
                Paragraph(escape(it['name']), s_td_b),
                Paragraph(escape(it['unit']), s_td),
                Paragraph(_fmt_dot(it['quantity']), s_td),
                Paragraph(_fmt_vnd_compact(it['unit_price']), s_td),
                Paragraph(_fmt_vnd_compact(it['total_price']), s_td_b),
                desc_cell,
            ])
            row_num += 1
        if payload['discount_amount'] > 0:
            r_idx = len(rows)
            disc_lbl = f"Chiết khấu ({payload['discount_pct']:g}%)" if payload['discount_pct'] > 0 else 'Chiết khấu'
            rows.append([Paragraph(f'{row_num}.', s_td_b), Paragraph(escape(disc_lbl), s_td_b), Paragraph(f"-{_fmt_vnd_compact(payload['discount_amount'])}", s_td_b), '', '', '', ''])
            style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))
            row_num += 1
        if payload['include_vat'] and payload['vat_amount'] > 0:
            r_idx = len(rows)
            rows.append([Paragraph(f'{row_num}.', s_td_b), Paragraph(f"VAT ({payload['vat_rate_label']}%)", s_td_b), Paragraph(_fmt_vnd_compact(payload['vat_amount']), s_td_b), '', '', '', ''])
            style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))
            row_num += 1
        r_idx = len(rows)
        rows.append([Paragraph(f'{row_num}.', s_td_b), Paragraph('Tổng thanh toán', s_td_b), Paragraph(_fmt_vnd_compact(payload['grand_total']), s_td_b), '', '', '', ''])
        style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))
    else:
        col_widths = [34, 128, 42, 60, 176, 100]  # 540pt
        rows = [[
            Paragraph('STT', s_th),
            Paragraph('Nội dung hàng hóa', s_th),
            Paragraph('ĐVT', s_th),
            Paragraph('Số lượng', s_th),
            Paragraph('Mô tả quy cách', s_th),
            Paragraph('Tình trạng', s_th),
        ]]
        for idx, it in enumerate(payload['items'], 1):
            desc_cell = [Paragraph(f'+&nbsp;{escape(ln)}', s_td_desc) for ln in it['description']] or Paragraph('—', s_td)
            rows.append([
                Paragraph(f'{idx}.', s_td_b),
                Paragraph(escape(it['name']), s_td_b),
                Paragraph(escape(it['unit']), s_td),
                Paragraph(_fmt_dot(it['quantity']), s_td_b),
                desc_cell,
                Paragraph(escape(it.get('condition') or 'Đủ SL, đạt chuẩn'), s_td),
            ])
        r_idx = len(rows)
        rows.append([Paragraph('', s_td_b), Paragraph('Tổng số lượng bàn giao', s_td_b), Paragraph('', s_td), Paragraph(_fmt_dot(payload['total_qty']), s_td_b), Paragraph('Đã kiểm đếm đủ', s_td), Paragraph('', s_td)])
        style_cmds.append(('SPAN', (4, r_idx), (5, r_idx)))

    tbl = Table(rows, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)

    if show_prices and payload['grand_total'] > 0:
        story.append(Paragraph(f'(Bằng chữ: {escape(payload["amount_in_words"])})', s_words))

    story.append(Paragraph('2.&nbsp;&nbsp;Xác nhận nghiệm thu &amp; bàn giao:', s_sec))
    story.append(Paragraph(f'+&nbsp;&nbsp;Tình trạng nghiệm thu: {escape(payload["acceptance_status"])}', s_term))
    story.append(Paragraph('+&nbsp;&nbsp;Bên nhận xác nhận đã nhận đủ hàng hóa đúng số lượng, mẫu mã và chất lượng theo thỏa thuận.', s_term))
    if payload.get('handover_notes'):
        story.append(Paragraph(f'+&nbsp;&nbsp;Ghi chú: {escape(payload["handover_notes"])}', s_term))
    story.append(Paragraph(
        'Biên bản lập thành 02 bản có giá trị pháp lý như nhau, mỗi bên giữ 01 bản làm căn cứ đối chiếu và thanh toán.',
        s_term,
    ))

    recv_sig = escape(payload.get('receiver_name') or '')
    send_sig = escape(issuer.get('sender_name') or issuer['department'])
    sig_tbl = Table([
        [Paragraph('', s_sig_d), Paragraph(f'{escape(issuer["city"])}, ngày {d.day} tháng {d.month} năm {d.year}', s_sig_d)],
        [Paragraph('ĐẠI DIỆN BÊN NHẬN', s_sig_h), Paragraph('ĐẠI DIỆN BÊN GIAO', s_sig_h)],
        [Paragraph('(Ký, ghi rõ họ tên)', s_sig_s), Paragraph('(Ký, ghi rõ họ tên)', s_sig_s)],
        [Spacer(1, 36), Spacer(1, 36)],
        [Paragraph(f'<b>{recv_sig}</b>', s_sig_h), Paragraph(f'<b>{send_sig}</b>', s_sig_h)],
    ], colWidths=[270, 270])
    sig_tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, -1), 1),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(Spacer(1, 6))
    story.append(KeepTogether([sig_tbl]))

    doc.build(story, onFirstPage=_draw_letterhead, onLaterPages=_draw_letterhead)
    pdf_bytes = buf.getvalue()
    filename = f'Bien_ban_ban_giao_{_safe_filename(payload["customer_name"])}_{d.strftime("%Y%m%d")}.pdf'
    return pdf_bytes, filename


def generate_document_pdf_bytes(payload: dict) -> tuple[bytes, str]:
    """Dispatches PDF generation for 'quote', 'contract', or 'handover'."""
    doc_type = payload.get('doc_type', 'quote')
    if doc_type == 'contract':
        return generate_contract_pdf_bytes(payload)
    if doc_type == 'handover':
        return generate_handover_pdf_bytes(payload)
    return generate_quote_pdf_bytes(_build_quote_spec(payload))


# ---------------------------------------------------------------------------
# Pure-Python OpenXML (.docx) Builder (zero external dependencies)
# ---------------------------------------------------------------------------

def _w_run(text: str, bold: bool = False, italic: bool = False, sz_half_pt: int = 24, color: str = '') -> str:
    rpr = ['<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>']
    if bold:
        rpr.append('<w:b/>')
    if italic:
        rpr.append('<w:i/>')
    if sz_half_pt:
        rpr.append(f'<w:sz w:val="{sz_half_pt}"/><w:szCs w:val="{sz_half_pt}"/>')
    if color:
        rpr.append(f'<w:color w:val="{color}"/>')
    lines = str(text or '').split('\n')
    parts = []
    for idx, ln in enumerate(lines):
        if idx > 0:
            parts.append('<w:br/>')
        parts.append(f'<w:t xml:space="preserve">{escape(ln)}</w:t>')
    return f'<w:r><w:rPr>{"".join(rpr)}</w:rPr>{"".join(parts)}</w:r>'


def _w_p(runs, align: str = 'both', before: int = 0, after: int = 80, left: int = 0, line: int = 276, bottom_border: bool = False) -> str:
    ppr = [f'<w:spacing w:before="{before}" w:after="{after}" w:line="{line}" w:lineRule="auto"/>']
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    if left:
        ppr.append(f'<w:ind w:left="{left}"/>')
    if bottom_border:
        ppr.append('<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="2" w:color="000000"/></w:pBdr>')
    inner = runs if isinstance(runs, str) else ''.join(runs)
    return f'<w:p><w:pPr>{"".join(ppr)}</w:pPr>{inner}</w:p>'


def _w_table(rows_xml: list, col_widths: list[int], bordered: bool = True, header_fill: str = '') -> str:
    total_w = sum(col_widths)
    if bordered:
        borders = (
            '<w:tblBorders>'
            '<w:top w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '<w:left w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '<w:right w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '<w:insideH w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '<w:insideV w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            '</w:tblBorders>'
        )
    else:
        borders = (
            '<w:tblBorders>'
            '<w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/>'
            '<w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/>'
            '</w:tblBorders>'
        )
    cell_mar = (
        '<w:tblCellMar>'
        '<w:top w:w="70" w:type="dxa"/><w:left w:w="90" w:type="dxa"/>'
        '<w:bottom w:w="70" w:type="dxa"/><w:right w:w="90" w:type="dxa"/>'
        '</w:tblCellMar>'
    ) if bordered else (
        '<w:tblCellMar>'
        '<w:top w:w="30" w:type="dxa"/><w:left w:w="20" w:type="dxa"/>'
        '<w:bottom w:w="30" w:type="dxa"/><w:right w:w="40" w:type="dxa"/>'
        '</w:tblCellMar>'
    )
    grid = ''.join(f'<w:gridCol w:w="{w}"/>' for w in col_widths)
    trs = []
    for r_idx, row in enumerate(rows_xml):
        tcs = []
        col_cursor = 0
        for cell in row:
            content = cell['xml']
            span = int(cell.get('span', 1))
            fill = cell.get('fill') or (header_fill if (r_idx == 0 and header_fill) else '')
            w_val = sum(col_widths[col_cursor:col_cursor + span])
            col_cursor += span
            tcpr = [f'<w:tcW w:w="{w_val}" w:type="dxa"/>', '<w:vAlign w:val="center"/>']
            if span > 1:
                tcpr.append(f'<w:gridSpan w:val="{span}"/>')
            if fill:
                tcpr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>')
            tcs.append(f'<w:tc><w:tcPr>{"".join(tcpr)}</w:tcPr>{content}</w:tc>')
        trpr = '<w:trPr><w:tblHeader/></w:trPr>' if (r_idx == 0 and bordered) else ''
        trs.append(f'<w:tr>{trpr}{"".join(tcs)}</w:tr>')
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{total_w}" w:type="dxa"/>{borders}{cell_mar}</w:tblPr>'
        f'<w:tblGrid>{grid}</w:tblGrid>{"".join(trs)}</w:tbl>'
    )


def _pack_docx(body_elements: list[str]) -> bytes:
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        + ''.join(body_elements)
        + '<w:sectPr>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1000" w:right="980" w:bottom="1000" w:left="1100" w:header="708" w:footer="708" w:gutter="0"/>'
        '</w:sectPr>'
        '</w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
        '<w:sz w:val="24"/><w:szCs w:val="24"/>'
        '</w:rPr></w:rPrDefault></w:docDefaults>'
        '</w:styles>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types.encode('utf-8'))
        zf.writestr('_rels/.rels', root_rels.encode('utf-8'))
        zf.writestr('word/_rels/document.xml.rels', doc_rels.encode('utf-8'))
        zf.writestr('word/styles.xml', styles_xml.encode('utf-8'))
        zf.writestr('word/document.xml', doc_xml.encode('utf-8'))
    return buf.getvalue()


def generate_document_docx_bytes(payload: dict) -> tuple[bytes, str]:
    """Generates a clean editable Word (.docx) file for 'contract', 'quote', or 'handover'."""
    doc_type = payload.get('doc_type', 'contract')
    d = _parse_quote_date(payload['doc_date'])
    issuer = payload['issuer']
    body = []

    if doc_type == 'contract':
        body.append(_w_p(_w_run('CỘNG HOÀ XÃ HỘI CHỦ NGHĨA VIỆT NAM', bold=True, sz_half_pt=25), align='center', after=20))
        body.append(_w_p(_w_run('Độc lập - Tự do - Hạnh phúc', bold=True, sz_half_pt=25), align='center', after=40))
        body.append(_w_p(_w_run('————————————', bold=True, sz_half_pt=22), align='center', after=140))
        body.append(_w_p(_w_run('HỢP ĐỒNG KINH TẾ', bold=True, sz_half_pt=30), align='center', after=40))
        body.append(_w_p(_w_run(f'SỐ: {payload["doc_number"]}', bold=True, italic=True, sz_half_pt=24), align='center', after=140))

        body.append(_w_p(_w_run('Căn cứ Bộ Luật Dân sự số 91/2015/QH13 của Nước Cộng hoà Xã hội Chủ nghĩa Việt Nam ban hành ngày 24/11/2015; có hiệu lực thi hành ngày 01/01/2017;', italic=True, sz_half_pt=23), after=50))
        body.append(_w_p(_w_run('Căn cứ Luật Thương mại số 36/2005/QH11 ngày 14/06/2005 của Nước Cộng hoà Xã hội Chủ nghĩa Việt Nam, được Quốc hội thông qua ngày 14/06/2005 và có hiệu lực kể từ ngày 01/01/2006;', italic=True, sz_half_pt=23), after=50))
        body.append(_w_p(_w_run('Căn cứ vào năng lực và nhu cầu của hai bên;', italic=True, sz_half_pt=23), after=100))
        body.append(_w_p(_w_run(f'Hôm nay, ngày {d.day} tháng {d.month} năm {d.year}, tại {issuer["city"]}, chúng tôi gồm:', sz_half_pt=24), after=80))

        def _kv_tbl(pairs):
            rows = []
            for k, runs in pairs:
                rows.append([
                    {'xml': _w_p(_w_run(k, bold=True, sz_half_pt=24), align='left', after=20)},
                    {'xml': _w_p(runs, align='left', after=20)},
                ])
            return _w_table(rows, [2100, 7726], bordered=False)

        pa = [('BÊN A', [_w_run(': '), _w_run(payload['customer_name'].upper(), bold=True)])]
        if payload['customer_address']:
            pa.append(('Địa chỉ', [_w_run(f': {payload["customer_address"]}')]))
        if payload['customer_rep']:
            rep_runs = [_w_run(': '), _w_run(payload['customer_rep'], bold=True)]
            if payload['customer_rep_title']:
                rep_runs.extend([_w_run('          '), _w_run('Chức vụ: ', bold=True), _w_run(payload['customer_rep_title'])])
            pa.append(('Người đại diện', rep_runs))
        if payload['customer_tax_code']:
            pa.append(('Mã số thuế', [_w_run(f': {payload["customer_tax_code"]}')]))
        if payload['customer_phone']:
            pa.append(('Điện thoại', [_w_run(f': {payload["customer_phone"]}')]))
        body.append(_kv_tbl(pa))
        body.append(_w_p(_w_run('Và', bold=True), before=60, after=60))

        rep_b_runs = [_w_run(': '), _w_run(issuer['representative'], bold=True)]
        if issuer.get('representative_title'):
            rep_b_runs.extend([_w_run('          '), _w_run('Chức vụ: ', bold=True), _w_run(issuer['representative_title'])])
        pb = [
            ('BÊN B', [_w_run(': '), _w_run(issuer['contract_company_name'], bold=True)]),
            ('Đại diện', rep_b_runs),
            ('Địa chỉ', [_w_run(f': {issuer["address"]}')]),
            ('Mã số thuế', [_w_run(f': {issuer["tax_code"]}')]),
        ]
        body.append(_kv_tbl(pb))
        body.append(_w_p(_w_run('Sau khi bàn bạc hai bên thống nhất ký kết Hợp đồng cung cấp hàng hoá với nội dung sau:'), before=100, after=100))

        body.append(_w_p(_w_run('ĐIỀU 1: NỘI DUNG HỢP ĐỒNG', bold=True, sz_half_pt=25), before=80, after=60))
        body.append(_w_p([_w_run('Nội dung công việc cần thực hiện: ', italic=True), _w_run(payload['work_summary'] + '.')], after=60))
        body.append(_w_p(_w_run('Bảng kê chi tiết:', italic=True), after=60))

        tbl_rows = [[
            {'xml': _w_p(_w_run(h, bold=True, sz_half_pt=22), align='center', after=0)}
            for h in ('STT', 'HẠNG MỤC', 'CHI TIẾT', 'SỐ LƯỢNG', 'ĐVT', 'ĐƠN GIÁ', 'THÀNH TIỀN')
        ]]
        for idx, it in enumerate(payload['items'], 1):
            det = '\n'.join(it['description']) if it['description'] else '—'
            tbl_rows.append([
                {'xml': _w_p(_w_run(str(idx), sz_half_pt=22), align='center', after=0)},
                {'xml': _w_p(_w_run(it['name'], bold=True, sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run(det, sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run(_fmt_dot(it['quantity']), sz_half_pt=22), align='center', after=0)},
                {'xml': _w_p(_w_run(it['unit'], sz_half_pt=22), align='center', after=0)},
                {'xml': _w_p(_w_run(_fmt_vnd_compact(it['unit_price']), sz_half_pt=22), align='right', after=0)},
                {'xml': _w_p(_w_run(_fmt_vnd_compact(it['total_price']), bold=True, sz_half_pt=22), align='right', after=0)},
            ])
        if payload['discount_amount'] > 0:
            dlbl = f"Chiết khấu ({payload['discount_pct']:g}%)" if payload['discount_pct'] > 0 else 'Chiết khấu'
            tbl_rows.append([
                {'xml': _w_p(_w_run(dlbl, bold=True, sz_half_pt=22), align='left', after=0), 'span': 6},
                {'xml': _w_p(_w_run(f"-{_fmt_vnd_compact(payload['discount_amount'])}", bold=True, sz_half_pt=22), align='right', after=0)},
            ])
        if payload['include_vat'] and payload['vat_amount'] > 0:
            tbl_rows.append([
                {'xml': _w_p(_w_run(f"VAT ({payload['vat_rate_label']}%)", bold=True, sz_half_pt=22), align='left', after=0), 'span': 6},
                {'xml': _w_p(_w_run(_fmt_vnd_compact(payload['vat_amount']), bold=True, sz_half_pt=22), align='right', after=0)},
            ])
        tbl_rows.append([
            {'xml': _w_p(_w_run('TỔNG THANH TOÁN', bold=True, sz_half_pt=22), align='left', after=0), 'span': 6, 'fill': 'F8FAFC'},
            {'xml': _w_p(_w_run(_fmt_vnd_compact(payload['grand_total']), bold=True, sz_half_pt=22), align='right', after=0), 'fill': 'F8FAFC'},
        ])
        body.append(_w_table(tbl_rows, [600, 1750, 2900, 1000, 720, 1300, 1556], bordered=True, header_fill='E8EFF7'))
        body.append(_w_p(_w_run(f'(Bằng chữ: {payload["amount_in_words"]})', bold=True, italic=True), before=90, after=80))

        body.append(_w_p(_w_run('1.3. Yêu cầu đối với dịch vụ:', bold=True), after=40))
        for ln in _normalize_description_lines(payload['quality_requirement']) or [DEFAULT_CONTRACT_TERMS['quality_requirement']]:
            body.append(_w_p(_w_run(f'- {ln}'), left=240, after=40))

        body.append(_w_p(_w_run('ĐIỀU 2: TRÁCH NHIỆM CỦA CÁC BÊN', bold=True, sz_half_pt=25), before=120, after=60))
        body.append(_w_p(_w_run('2.1. Trách nhiệm Bên A:', bold=True), after=40))
        body.append(_w_p(_w_run('- Cung cấp đầy đủ thông tin sản phẩm, file in và duyệt mẫu trong thời gian sớm nhất để Bên B triển khai sản xuất đúng tiến độ.'), left=240, after=40))
        body.append(_w_p(_w_run('- Phối hợp cùng với Bên B xử lý các tình huống phát sinh trong quá trình thực hiện hợp đồng và thanh toán đúng thời hạn.'), left=240, after=60))
        body.append(_w_p(_w_run('2.2. Trách nhiệm Bên B:', bold=True), after=40))
        body.append(_w_p(_w_run('- Thiết kế lên market gửi Bên A duyệt, sau đó triển khai sản xuất, gia công đúng mẫu mã, số lượng và chất lượng tại Điều 1.'), left=240, after=40))
        body.append(_w_p(_w_run('- Đảm bảo các công việc cần thiết để giao hàng đúng tiến độ cam kết.'), left=240, after=40))
        body.append(_w_p(_w_run('- Cung cấp hóa đơn tài chính hợp lệ (nếu có VAT) làm căn cứ để Bên A thanh toán.'), left=240, after=60))

        body.append(_w_p(_w_run('ĐIỀU 3: GIAO HÀNG VÀ PHƯƠNG THỨC THANH TOÁN', bold=True, sz_half_pt=25), before=120, after=60))
        deliv_loc = payload['delivery_address'] or 'Theo yêu cầu của Bên A sau khi in xong.'
        body.append(_w_p([_w_run('- '), _w_run('Địa điểm giao hàng: ', bold=True), _w_run(deliv_loc)], left=240, after=40))
        body.append(_w_p([_w_run('- '), _w_run('Thời gian giao hàng: ', bold=True), _w_run(payload['delivery_lead_time'])], left=240, after=40))
        body.append(_w_p([_w_run('- '), _w_run('Phương thức thanh toán: ', bold=True), _w_run(payload['payment_terms'])], left=240, after=40))
        body.append(_w_p([_w_run('- '), _w_run('Thông tin chuyển khoản:', bold=True)], left=240, after=40))
        body.append(_w_p([_w_run('+ Tên tài khoản: '), _w_run(issuer['bank_account_name'], bold=True)], left=360, after=30))
        body.append(_w_p([_w_run('+ Số tài khoản: '), _w_run(issuer['bank_account_number'], bold=True)], left=360, after=30))
        body.append(_w_p([_w_run('+ Ngân hàng: '), _w_run(issuer['bank_name'], bold=True)], left=360, after=60))

        body.append(_w_p(_w_run('ĐIỀU 4: ĐIỀU KHOẢN CHUNG', bold=True, sz_half_pt=25), before=120, after=60))
        body.append(_w_p(_w_run('Hai bên cam kết thực hiện nghiêm chỉnh mọi trách nhiệm và nghĩa vụ quy định trong hợp đồng này. Trong quá trình thực hiện hợp đồng, nếu có phát sinh thì hai bên cùng nhau trao đổi giải quyết trên tinh thần hợp tác.'), after=60))
        body.append(_w_p(_w_run(f'Hợp đồng này có hiệu lực kể từ ngày ký và được làm thành {payload["copies_text"]}'), after=80))

        if payload.get('include_nda', True):
            body.append(_w_p(_w_run('ĐIỀU 5: BẢO MẬT THÔNG TIN', bold=True, sz_half_pt=25), before=120, after=60))
            for p_text in NDA_PARAGRAPHS:
                body.append(_w_p(_w_run(p_text), left=240 if p_text.startswith('+') else 0, after=60))

        sig_rows = [
            [
                {'xml': _w_p(_w_run('ĐẠI DIỆN BÊN A', bold=True, sz_half_pt=24), align='center', after=20)},
                {'xml': _w_p(_w_run('ĐẠI DIỆN BÊN B', bold=True, sz_half_pt=24), align='center', after=20)},
            ],
            [
                {'xml': _w_p(_w_run('(Ký, ghi rõ họ tên và đóng dấu)', italic=True, sz_half_pt=21), align='center', after=900)},
                {'xml': _w_p(_w_run('(Ký, ghi rõ họ tên và đóng dấu)', italic=True, sz_half_pt=21), align='center', after=900)},
            ],
            [
                {'xml': _w_p(_w_run(payload['customer_rep'], bold=True, sz_half_pt=24), align='center', after=0)},
                {'xml': _w_p(_w_run(issuer['representative'], bold=True, sz_half_pt=24), align='center', after=0)},
            ],
        ]
        body.append(_w_p(_w_run(''), before=120, after=40))
        body.append(_w_table(sig_rows, [4913, 4913], bordered=False))
        filename = f'Hop_dong_{_safe_filename(payload["customer_name"])}_{d.strftime("%Y%m%d")}.docx'
    else:
        # Quote or Handover in clean editable Word (.docx)
        is_handover = (doc_type == 'handover')
        show_prices = True if not is_handover else bool(payload.get('show_prices', True))
        body.append(_w_p(_w_run(issuer['company_name'], bold=True, sz_half_pt=25, color='1F4E79'), align='center', after=20))
        body.append(_w_p(_w_run(f'Địa chỉ: {issuer["address"]} · MST: {issuer["tax_code"]} · Tel: {issuer["phone"]}', sz_half_pt=20, color='475569'), align='center', after=120, bottom_border=True))
        title_txt = 'BIÊN BẢN BÀN GIAO HÀNG HÓA' if is_handover else 'BẢNG BÁO GIÁ'
        body.append(_w_p(_w_run(title_txt, bold=True, sz_half_pt=30), align='center', before=120, after=40))
        if is_handover:
            sub_txt = f'Số: {payload["doc_number"]}' + (f'  |  Căn cứ HĐ/Đơn số: {payload["contract_ref"]}' if payload.get('contract_ref') else '')
            body.append(_w_p(_w_run(sub_txt, italic=True, sz_half_pt=22), align='center', after=100))
            body.append(_w_p(_w_run(f'Hôm nay, ngày {d.day} tháng {d.month} năm {d.year}, tại {issuer["city"]}, chúng tôi gồm:'), after=60))
            body.append(_w_p([_w_run('Bên giao: ', bold=True), _w_run(issuer['company_name'], bold=True), _w_run(f' — Người giao: {issuer.get("sender_name") or issuer["department"]} ({issuer.get("sender_phone") or issuer["phone"]})')], after=40))
            recv_str = payload['customer_name'] + (f' — Người nhận: {payload["receiver_name"]}' if payload.get('receiver_name') else '') + (f' ({payload["receiver_phone"]})' if payload.get('receiver_phone') else '')
            body.append(_w_p([_w_run('Bên nhận: ', bold=True), _w_run(recv_str)], after=40))
            if payload.get('delivery_address'):
                body.append(_w_p([_w_run('Địa chỉ giao nhận: ', bold=True), _w_run(payload['delivery_address'])], after=80))
            body.append(_w_p(_w_run('1. Nội dung hàng hóa bàn giao:', bold=True), after=60))
        else:
            body.append(_w_p([_w_run('Kính gửi: ', bold=True), _w_run(payload['customer_name'], bold=True)], before=60, after=80))
            body.append(_w_p([_w_run(issuer['company_name'], bold=True), _w_run('\nxin gửi bảng giá in ấn như sau:')], after=80))
            body.append(_w_p(_w_run('1. Thông tin sản phẩm:', bold=True), after=60))

        if show_prices:
            headers = ('STT', 'Nội dung', 'ĐVT', 'Số lượng', 'Đơn giá (vnđ)', 'Thành tiền (vnđ)', 'Mô tả')
            widths = [620, 1550, 720, 1020, 1250, 1560, 3106]
            rows = [[{'xml': _w_p(_w_run(h, bold=True, sz_half_pt=22), align='left', after=0)} for h in headers]]
            rnum = 1
            for it in payload['items']:
                dlines = [f'+ {ln}' for ln in it['description']]
                if is_handover and it.get('condition'):
                    dlines.append(f'+ Tình trạng: {it["condition"]}')
                rows.append([
                    {'xml': _w_p(_w_run(f'{rnum}.', bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(it['name'], bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(it['unit'], sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(_fmt_dot(it['quantity']), sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(_fmt_vnd_compact(it['unit_price']), sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(_fmt_vnd_compact(it['total_price']), bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run('\n'.join(dlines) or '—', sz_half_pt=21), align='left', after=0)},
                ])
                rnum += 1
            if payload['discount_amount'] > 0:
                dlbl = f"Chiết khấu ({payload['discount_pct']:g}%)" if payload['discount_pct'] > 0 else 'Chiết khấu'
                rows.append([
                    {'xml': _w_p(_w_run(f'{rnum}.', bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(dlbl, bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(f"-{_fmt_vnd_compact(payload['discount_amount'])}", bold=True, sz_half_pt=22), align='left', after=0), 'span': 5},
                ])
                rnum += 1
            if payload['include_vat'] and payload['vat_amount'] > 0:
                rows.append([
                    {'xml': _w_p(_w_run(f'{rnum}.', bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(f"VAT ({payload['vat_rate_label']}%)", bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(_fmt_vnd_compact(payload['vat_amount']), bold=True, sz_half_pt=22), align='left', after=0), 'span': 5},
                ])
                rnum += 1
            rows.append([
                {'xml': _w_p(_w_run(f'{rnum}.', bold=True, sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run('Tổng thanh toán', bold=True, sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run(_fmt_vnd_compact(payload['grand_total']), bold=True, sz_half_pt=22), align='left', after=0), 'span': 5},
            ])
            body.append(_w_table(rows, widths, bordered=True, header_fill='6BA2E6'))
        else:
            headers = ('STT', 'Nội dung hàng hóa', 'ĐVT', 'Số lượng', 'Mô tả quy cách', 'Tình trạng')
            widths = [640, 2300, 780, 1100, 3206, 1800]
            rows = [[{'xml': _w_p(_w_run(h, bold=True, sz_half_pt=22), align='left', after=0)} for h in headers]]
            for idx, it in enumerate(payload['items'], 1):
                rows.append([
                    {'xml': _w_p(_w_run(f'{idx}.', bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(it['name'], bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(it['unit'], sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run(_fmt_dot(it['quantity']), bold=True, sz_half_pt=22), align='left', after=0)},
                    {'xml': _w_p(_w_run('\n'.join(f'+ {ln}' for ln in it['description']) or '—', sz_half_pt=21), align='left', after=0)},
                    {'xml': _w_p(_w_run(it.get('condition') or 'Đủ SL, đạt chuẩn', sz_half_pt=21), align='left', after=0)},
                ])
            rows.append([
                {'xml': _w_p(_w_run('', sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run('Tổng số lượng bàn giao', bold=True, sz_half_pt=22), align='left', after=0), 'span': 2},
                {'xml': _w_p(_w_run(_fmt_dot(payload['total_qty']), bold=True, sz_half_pt=22), align='left', after=0)},
                {'xml': _w_p(_w_run('Đã kiểm đếm đủ', sz_half_pt=22), align='left', after=0), 'span': 2},
            ])
            body.append(_w_table(rows, widths, bordered=True, header_fill='6BA2E6'))

        if is_handover:
            if show_prices and payload['grand_total'] > 0:
                body.append(_w_p(_w_run(f'(Bằng chữ: {payload["amount_in_words"]})', bold=True, italic=True), before=90, after=60))
            body.append(_w_p(_w_run('2. Xác nhận nghiệm thu & bàn giao:', bold=True), before=80, after=40))
            body.append(_w_p(_w_run(f'+ Tình trạng nghiệm thu: {payload["acceptance_status"]}'), left=240, after=40))
            body.append(_w_p(_w_run('+ Bên nhận xác nhận đã nhận đủ hàng hóa đúng số lượng, mẫu mã và chất lượng theo thỏa thuận.'), left=240, after=40))
            if payload.get('handover_notes'):
                body.append(_w_p(_w_run(f'+ Ghi chú: {payload["handover_notes"]}'), left=240, after=40))
            body.append(_w_p(_w_run('Biên bản này được lập thành 02 bản có giá trị pháp lý như nhau, mỗi bên giữ 01 bản.'), left=240, after=120))
            sig_rows = [
                [
                    {'xml': _w_p(_w_run('', sz_half_pt=22), align='center', after=10)},
                    {'xml': _w_p(_w_run(f'{issuer["city"]}, ngày {d.day} tháng {d.month} năm {d.year}', italic=True, sz_half_pt=22), align='center', after=10)},
                ],
                [
                    {'xml': _w_p(_w_run('ĐẠI DIỆN BÊN NHẬN', bold=True, sz_half_pt=24), align='center', after=20)},
                    {'xml': _w_p(_w_run('ĐẠI DIỆN BÊN GIAO', bold=True, sz_half_pt=24), align='center', after=20)},
                ],
                [
                    {'xml': _w_p(_w_run('(Ký, ghi rõ họ tên)', italic=True, sz_half_pt=21), align='center', after=820)},
                    {'xml': _w_p(_w_run('(Ký, ghi rõ họ tên)', italic=True, sz_half_pt=21), align='center', after=820)},
                ],
                [
                    {'xml': _w_p(_w_run(payload.get('receiver_name') or '', bold=True, sz_half_pt=24), align='center', after=0)},
                    {'xml': _w_p(_w_run(issuer.get('sender_name') or issuer['department'], bold=True, sz_half_pt=24), align='center', after=0)},
                ],
            ]
            body.append(_w_table(sig_rows, [4913, 4913], bordered=False))
            filename = f'Bien_ban_ban_giao_{_safe_filename(payload["customer_name"])}_{d.strftime("%Y%m%d")}.docx'
        else:
            body.append(_w_p(_w_run(f'*( Đơn giá được áp dụng trong {payload["validity_days"]} ngày kể từ ngày gửi báo giá )', bold=True, italic=True), align='center', before=100, after=100))
            body.append(_w_p([_w_run('2. Thời gian thực hiện: ', bold=True), _w_run(payload['lead_time'])], after=50))
            addr_text = payload['delivery_address'] or 'Theo thỏa thuận giao hàng với Quý khách.'
            body.append(_w_p([_w_run('3. Đơn vị nhận sản phẩm - Địa chỉ nhận: ', bold=True), _w_run(addr_text)], after=50))
            body.append(_w_p([_w_run('4. Phương thức thanh toán: ', bold=True), _w_run(payload['payment_method'])], after=40))
            body.append(_w_p(_w_run('Thông tin chuyển khoản:'), left=240, after=30))
            body.append(_w_p([_w_run('+ Tên tài khoản: '), _w_run(issuer['bank_account_name'], bold=True)], left=360, after=30))
            body.append(_w_p([_w_run('+ Số tài khoản: '), _w_run(issuer['bank_account_number'], bold=True)], left=360, after=30))
            body.append(_w_p([_w_run('+ Ngân hàng: '), _w_run(issuer['bank_name'], bold=True)], left=360, after=120))
            body.append(_w_p(_w_run(f'{issuer["city"]}, ngày {d.day} tháng {d.month} năm {d.year}', bold=True, italic=True), align='right', after=30))
            body.append(_w_p(_w_run(issuer['department'], bold=True), align='right', after=0))
            filename = f'Bao_gia_{_safe_filename(payload["customer_name"])}_{d.strftime("%Y%m%d")}.docx'

    return _pack_docx(body), filename
