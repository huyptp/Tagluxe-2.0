"""
Official Vietnamese Quotation PDF Generator matching the exact Duc Anh / TAGLUXE
corporate letterhead (`báo_giá_mới.pdf`).

Can be invoked:
- Programmatically from Flask admin / Agent API (`generate_quote_pdf_bytes(...)`)
- From an existing Quote DB model (`generate_quote_pdf_from_model(quote, ...)`)
- Directly via CLI (`python -m backend.services.quote_pdf --json payload.json --out out.pdf`)
"""
import argparse
import io
import json
import os
import re
import unicodedata
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from backend.time_utils import vietnam_now

_ASSETS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'assets'))
_FONTS_DIR = os.path.join(_ASSETS_DIR, 'fonts')
_LETTERHEAD_PATH = os.path.join(_ASSETS_DIR, 'quote_letterhead_ducanh.jpg')

_FONTS_REGISTERED = False

DEFAULT_ISSUER = {
    'company_name': 'CÔNG TY TNHH ĐẦU TƯ VÀ PHÁT TRIỂN CÔNG NGHỆ ĐỨC ANH',
    'bank_account_name': 'CÔNG TY TNHH ĐẦU TƯ & PHÁT TRIỂN CÔNG NGHỆ ĐỨC ANH',
    'bank_account_number': '0821100117006',
    'bank_name': 'Ngân hàng TMCP Quân Đội - Chi nhánh Thăng Long – PGD Nhân Chính',
    'city': 'TP.HCM',
    'department': 'Phòng Kinh doanh',
    'validity_days': 60,
    'lead_time': '5 ngày kể từ ngày nhận cọc (không tính chủ nhật và ngày lễ).',
    'payment_method': 'Chuyển khoản',
}

_HEADER_BLUE = colors.HexColor('#6BA2E6')


def _today_vn() -> date:
    return vietnam_now().date()


def _ensure_fonts():
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    mapping = {
        'VNSerif': 'LiberationSerif-Regular.ttf',
        'VNSerif-Bold': 'LiberationSerif-Bold.ttf',
        'VNSerif-Italic': 'LiberationSerif-Italic.ttf',
        'VNSerif-BoldItalic': 'LiberationSerif-BoldItalic.ttf',
    }
    fallback_dir = '/usr/share/fonts/truetype/liberation'
    for name, fname in mapping.items():
        path = os.path.join(_FONTS_DIR, fname)
        if not os.path.isfile(path):
            path = os.path.join(fallback_dir, fname)
        pdfmetrics.registerFont(TTFont(name, path))
    registerFontFamily(
        'VNSerif',
        normal='VNSerif',
        bold='VNSerif-Bold',
        italic='VNSerif-Italic',
        boldItalic='VNSerif-BoldItalic',
    )
    _FONTS_REGISTERED = True


def _fmt_dot(val) -> str:
    return f'{int(round(val or 0)):,}'.replace(',', '.')


def _fmt_vnd_compact(val) -> str:
    return f'{_fmt_dot(val)}đ'


def _safe_filename(text: str, fallback: str = 'KhachHang') -> str:
    src = str(text or '').strip().replace('Đ', 'D').replace('đ', 'd')
    raw = unicodedata.normalize('NFKD', src)
    ascii_only = raw.encode('ascii', 'ignore').decode('ascii')
    cleaned = re.sub(r'[^A-Za-z0-9]+', '_', ascii_only).strip('_')
    return (cleaned[:48] or fallback)


def _normalize_description_lines(desc) -> list[str]:
    if not desc:
        return []
    if isinstance(desc, list):
        raw_lines = [str(x).strip() for x in desc if str(x).strip()]
    else:
        raw_lines = [ln.strip() for ln in str(desc).replace('\r\n', '\n').split('\n') if ln.strip()]
    out = []
    for ln in raw_lines:
        clean = re.sub(r'^[+\-•*]\s*', '', ln).strip()
        if clean:
            out.append(clean)
    return out


def _default_item_description(category: str, specs: str = '', width: str = '', notes: str = '') -> list[str]:
    low = (category or '').lower()
    lines = []
    if 'combo' in low:
        lines.append('Chất liệu: Dây lụa satin + Bao đựng thẻ / Thẻ PVC')
        lines.append(f'Quy cách: Bản {width or "2.0"} cm, 1 móc kim loại')
        lines.append('In: 2 mặt theo thiết kế logo')
    elif 'pvc' in low or 'thẻ nhựa' in low:
        lines.append('Chất liệu: Nhựa PVC 4 lớp tiêu chuẩn ISO (0.76mm)')
        lines.append('Kích thước: 86 × 54 mm (bo góc)')
        lines.append('In: 2 mặt sắc nét, chống trầy')
    elif 'holder' in low or 'bao' in low or 'vỏ' in low:
        lines.append('Chất liệu: Nhựa ABS / Silicone bền đẹp')
        lines.append('Quy cách: Đựng thẻ chuẩn 86 × 54 mm')
    else:
        lines.append('Chất liệu: Lụa satin cao cấp' + (f' (bản {width}cm)' if width else ''))
        lines.append('Gia công: 1 móc kim loại')
        lines.append('In: 2 mặt')
    if specs and specs.strip() and specs.strip() not in ' '.join(lines):
        lines.append(f'Thông số: {specs.strip()}')
    if notes and notes.strip():
        note_clean = re.sub(r'\[Ưu đãi [^\]]+\]', '', notes).strip()
        if note_clean:
            lines.append(f'Ghi chú: {note_clean[:140]}')
    return lines


def _parse_quote_date(raw_date) -> date:
    if isinstance(raw_date, date):
        return raw_date
    if isinstance(raw_date, str) and raw_date.strip():
        s = raw_date.strip()
        for fmt_re, order in (
            (r'^(\d{4})-(\d{1,2})-(\d{1,2})$', (0, 1, 2)),
            (r'^(\d{1,2})/(\d{1,2})/(\d{4})$', (2, 1, 0)),
        ):
            m = re.match(fmt_re, s)
            if m:
                parts = [int(m.group(i + 1)) for i in range(3)]
                try:
                    return date(parts[order[0]], parts[order[1]], parts[order[2]])
                except ValueError:
                    pass
    return _today_vn()


def generate_quote_pdf_bytes(spec: dict) -> tuple[bytes, str]:
    """
    Renders an official A4 quotation PDF matching `báo_giá_mới.pdf`.

    Supported `spec` keys:
      - recipient / customer_name / company: Recipient line after "Kính gửi:"
      - delivery_address: Line after "3. Đơn vị nhận sản phẩm - Địa chỉ nhận:"
      - items: list of dicts, each with:
          {
            "name": "Dây đeo thẻ",
            "unit": "Cái",
            "quantity": 100,
            "unit_price": 21000,          # optional if total_price supplied
            "total_price": 2100000,       # optional, defaults to quantity * unit_price
            "description": ["Chất liệu: Lụa satin", "Gia công: 1 móc kim loại", "In: 2 mặt"]
          }
      - include_vat (bool, default True)
      - vat_rate (int/float, default 10)
      - discount_pct (int/float, default 0) or discount_amount (int, default 0)
      - validity_days (int, default 60)
      - lead_time (str)
      - payment_method (str, default "Chuyển khoản")
      - quote_date (str YYYY-MM-DD or DD/MM/YYYY or date object)
      - bank_account_name / bank_account_number / bank_name (optional overrides)
      - quote_code (optional, appended to filename)

    Returns `(pdf_bytes, suggested_filename)`.
    """
    _ensure_fonts()

    issuer = dict(DEFAULT_ISSUER)
    for k in ('company_name', 'bank_account_name', 'bank_account_number', 'bank_name', 'city', 'department'):
        if spec.get(k):
            issuer[k] = str(spec[k]).strip()

    recipient = (
        str(spec.get('recipient') or '').strip()
        or str(spec.get('company') or '').strip()
        or str(spec.get('customer_name') or '').strip()
        or 'QUÝ KHÁCH HÀNG'
    )
    delivery_address = str(spec.get('delivery_address') or '').strip()
    lead_time = str(spec.get('lead_time') or issuer['lead_time']).strip()
    payment_method = str(spec.get('payment_method') or issuer['payment_method']).strip()
    try:
        validity_days = max(1, int(spec.get('validity_days', issuer['validity_days']) or 60))
    except (TypeError, ValueError):
        validity_days = 60

    include_vat = bool(spec.get('include_vat', True))
    try:
        vat_rate = float(spec.get('vat_rate', 10) if spec.get('vat_rate') is not None else 10)
    except (TypeError, ValueError):
        vat_rate = 10.0
    vat_rate_label = f'{int(vat_rate)}' if vat_rate.is_integer() else f'{vat_rate:g}'

    qdate = _parse_quote_date(spec.get('quote_date'))

    raw_items = spec.get('items') or []
    if not raw_items and (spec.get('item_name') or spec.get('category')):
        raw_items = [{
            'name': spec.get('item_name') or spec.get('category') or 'Dây đeo thẻ',
            'unit': spec.get('unit') or 'Cái',
            'quantity': spec.get('quantity', 100),
            'unit_price': spec.get('unit_price', 0),
            'total_price': spec.get('total_price'),
            'description': spec.get('description') or _default_item_description(
                str(spec.get('category') or spec.get('item_name') or 'lanyard'),
                specs=str(spec.get('specs') or ''),
                width=str(spec.get('width') or ''),
                notes=str(spec.get('notes') or ''),
            ),
        }]

    if not raw_items:
        raise ValueError('Cần ít nhất 1 dòng sản phẩm để tạo file báo giá PDF.')

    normalized_items = []
    subtotal = 0
    for it in raw_items:
        name = str(it.get('name') or it.get('content') or 'Sản phẩm in ấn').strip()
        unit = str(it.get('unit') or it.get('dvt') or 'Cái').strip()
        try:
            qty = max(1, int(it.get('quantity', 1)))
        except (TypeError, ValueError):
            qty = 1
        raw_unit = it.get('unit_price')
        raw_total = it.get('total_price')
        try:
            unit_price = max(0, int(round(float(raw_unit)))) if raw_unit not in (None, '') else 0
        except (TypeError, ValueError):
            unit_price = 0
        try:
            line_total = max(0, int(round(float(raw_total)))) if raw_total not in (None, '') else qty * unit_price
        except (TypeError, ValueError):
            line_total = qty * unit_price
        if unit_price == 0 and line_total > 0 and qty > 0:
            unit_price = int(round(line_total / qty))
        subtotal += line_total
        desc_lines = _normalize_description_lines(it.get('description'))
        normalized_items.append({
            'name': name,
            'unit': unit,
            'quantity': qty,
            'unit_price': unit_price,
            'total_price': line_total,
            'desc_lines': desc_lines,
        })

    # Discount handling
    try:
        discount_pct = max(0.0, min(90.0, float(spec.get('discount_pct') or 0)))
    except (TypeError, ValueError):
        discount_pct = 0.0
    try:
        discount_amount = max(0, int(round(float(spec.get('discount_amount') or 0))))
    except (TypeError, ValueError):
        discount_amount = 0
    if discount_amount == 0 and discount_pct > 0:
        discount_amount = int(round(subtotal * (discount_pct / 100.0)))

    taxable = max(0, subtotal - discount_amount)
    vat_amount = int(round(taxable * (vat_rate / 100.0))) if (include_vat and vat_rate > 0) else 0
    grand_total = taxable + vat_amount

    # Build ReportLab PDF
    buf = io.BytesIO()
    page_w, page_h = A4  # 595.28 x 841.89 pt
    side_margin = 27.64  # Leaves exact 540pt content width for the table

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=side_margin,
        rightMargin=side_margin,
        topMargin=118,
        bottomMargin=112,
        title=f'Bảng báo giá - {recipient}',
        author=issuer['company_name'],
    )

    def _draw_letterhead(canvas, _doc):
        canvas.saveState()
        if os.path.isfile(_LETTERHEAD_PATH):
            canvas.drawImage(
                _LETTERHEAD_PATH,
                0,
                0,
                width=page_w,
                height=page_h,
                preserveAspectRatio=False,
                mask='auto',
            )
        canvas.restoreState()

    # Typography styles (Liberation Serif == Times New Roman metrics)
    s_title = ParagraphStyle(
        'QuoteTitle', fontName='VNSerif-Bold', fontSize=13.5, leading=17,
        alignment=TA_CENTER, textColor=colors.black, spaceAfter=12,
    )
    s_body = ParagraphStyle(
        'QuoteBody', fontName='VNSerif', fontSize=11.5, leading=16,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=24, rightIndent=20,
    )
    s_sec1 = ParagraphStyle(
        'QuoteSec1', fontName='VNSerif-Bold', fontSize=11.5, leading=16,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=42, spaceBefore=6, spaceAfter=6,
    )
    s_th = ParagraphStyle(
        'QuoteTH', fontName='VNSerif-Bold', fontSize=11, leading=14,
        alignment=TA_LEFT, textColor=colors.black,
    )
    s_td = ParagraphStyle(
        'QuoteTD', fontName='VNSerif', fontSize=11, leading=14.5,
        alignment=TA_LEFT, textColor=colors.black,
    )
    s_td_bold = ParagraphStyle(
        'QuoteTDBold', fontName='VNSerif-Bold', fontSize=11, leading=14.5,
        alignment=TA_LEFT, textColor=colors.black,
    )
    s_td_desc = ParagraphStyle(
        'QuoteTDDesc', fontName='VNSerif', fontSize=10.8, leading=14.5,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=14, firstLineIndent=-10,
    )
    s_validity = ParagraphStyle(
        'QuoteValidity', fontName='VNSerif-BoldItalic', fontSize=11, leading=15,
        alignment=TA_CENTER, textColor=colors.black, spaceBefore=10, spaceAfter=10,
    )
    s_term = ParagraphStyle(
        'QuoteTerm', fontName='VNSerif', fontSize=11.5, leading=16,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=42, rightIndent=18, spaceAfter=3,
    )
    s_bank_hdr = ParagraphStyle(
        'QuoteBankHdr', fontName='VNSerif', fontSize=11.5, leading=16,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=36, rightIndent=18, spaceAfter=2,
    )
    s_bank_line = ParagraphStyle(
        'QuoteBankLine', fontName='VNSerif', fontSize=11.5, leading=16,
        alignment=TA_LEFT, textColor=colors.black, leftIndent=24, firstLineIndent=28, rightIndent=18, spaceAfter=2,
    )
    s_date = ParagraphStyle(
        'QuoteDate', fontName='VNSerif-BoldItalic', fontSize=11.5, leading=15,
        alignment=TA_RIGHT, textColor=colors.black, rightIndent=42, spaceBefore=16,
    )
    s_sign = ParagraphStyle(
        'QuoteSign', fontName='VNSerif-Bold', fontSize=11.5, leading=15,
        alignment=TA_RIGHT, textColor=colors.black, rightIndent=66, spaceBefore=2,
    )

    story = []
    story.append(Paragraph('BẢNG BÁO GIÁ', s_title))
    story.append(Paragraph(f'<b>Kính gửi: {escape(recipient)}</b>', s_body))
    story.append(Spacer(1, 10))
    story.append(Paragraph(
        f'<b>{escape(issuer["company_name"])}</b><br/>xin gửi bảng giá in ấn như sau:',
        s_body,
    ))
    story.append(Paragraph('1.&nbsp;&nbsp;Thông tin sản phẩm:', s_sec1))

    # Table data
    col_widths = [34, 82, 38, 56, 66, 86, 178]  # Exact 540pt
    rows = [[
        Paragraph('STT', s_th),
        Paragraph('Nội dung', s_th),
        Paragraph('ĐVT', s_th),
        Paragraph('Số lượng', s_th),
        Paragraph('Đơn giá<br/>(vnđ)', s_th),
        Paragraph('Thành tiền<br/>(vnđ)', s_th),
        Paragraph('Mô tả', s_th),
    ]]

    style_cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), _HEADER_BLUE),
        ('GRID', (0, 0), (-1, -1), 0.75, colors.black),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('TOPPADDING', (0, 0), (-1, 0), 7),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 7),
        ('TOPPADDING', (0, 1), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
    ]

    row_num = 1
    for item in normalized_items:
        desc_cell = [Paragraph(f'+&nbsp;&nbsp;{escape(ln)}', s_td_desc) for ln in item['desc_lines']] or Paragraph('—', s_td)
        rows.append([
            Paragraph(f'{row_num}.', s_td_bold),
            Paragraph(escape(item['name']), s_td_bold),
            Paragraph(escape(item['unit']), s_td),
            Paragraph(_fmt_dot(item['quantity']), s_td),
            Paragraph(_fmt_vnd_compact(item['unit_price']), s_td),
            Paragraph(_fmt_vnd_compact(item['total_price']), s_td_bold),
            desc_cell,
        ])
        row_num += 1

    if discount_amount > 0:
        disc_label = f'Chiết khấu ({discount_pct:g}%)' if discount_pct > 0 else 'Chiết khấu ưu đãi'
        r_idx = len(rows)
        rows.append([
            Paragraph(f'{row_num}.', s_td_bold),
            Paragraph(escape(disc_label), s_td_bold),
            Paragraph(f'-{_fmt_vnd_compact(discount_amount)}', s_td_bold),
            '', '', '', '',
        ])
        style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))
        row_num += 1

    if include_vat and vat_rate > 0:
        r_idx = len(rows)
        rows.append([
            Paragraph(f'{row_num}.', s_td_bold),
            Paragraph(f'VAT ({vat_rate_label}%)', s_td_bold),
            Paragraph(_fmt_vnd_compact(vat_amount), s_td_bold),
            '', '', '', '',
        ])
        style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))
        row_num += 1

    r_idx = len(rows)
    rows.append([
        Paragraph(f'{row_num}.', s_td_bold),
        Paragraph('Tổng thanh toán', s_td_bold),
        Paragraph(_fmt_vnd_compact(grand_total), s_td_bold),
        '', '', '', '',
    ])
    style_cmds.append(('SPAN', (2, r_idx), (6, r_idx)))

    tbl = Table(rows, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)

    story.append(Paragraph(
        f'*( Đơn giá được áp dụng trong {validity_days} ngày kể từ ngày gửi báo giá )*',
        s_validity,
    ))

    story.append(Paragraph(f'<b>2.&nbsp;&nbsp;Thời gian thực hiện:</b> {escape(lead_time)}', s_term))
    addr_text = delivery_address or 'Theo thỏa thuận giao hàng với Quý khách.'
    story.append(Paragraph(f'<b>3.&nbsp;&nbsp;Đơn vị nhận sản phẩm - Địa chỉ nhận:</b> {escape(addr_text)}', s_term))
    story.append(Paragraph(f'<b>4.&nbsp;&nbsp;Phương thức thanh toán:</b> {escape(payment_method)}', s_term))
    story.append(Paragraph('Thông tin chuyển khoản:', s_bank_hdr))
    story.append(Paragraph(f'+&nbsp;&nbsp;Tên tài khoản: <b>{escape(issuer["bank_account_name"])}</b>', s_bank_line))
    story.append(Paragraph(f'+&nbsp;&nbsp;Số tài khoản: <b>{escape(issuer["bank_account_number"])}</b>', s_bank_line))
    story.append(Paragraph(f'+&nbsp;&nbsp;Ngân hàng: <b>{escape(issuer["bank_name"])}</b>', s_bank_line))

    story.append(Paragraph(
        f'{escape(issuer["city"])}, ngày {qdate.day} tháng {qdate.month} năm {qdate.year}',
        s_date,
    ))
    story.append(Paragraph(escape(issuer['department']), s_sign))

    doc.build(story, onFirstPage=_draw_letterhead, onLaterPages=_draw_letterhead)
    pdf_bytes = buf.getvalue()

    code_part = f'_{_safe_filename(spec.get("quote_code"), "")}' if spec.get('quote_code') else ''
    filename = f'Bao_gia_{_safe_filename(recipient)}{code_part}_{qdate.strftime("%Y%m%d")}.pdf'
    return pdf_bytes, filename


def generate_quote_pdf_from_model(quote, customer_profile=None, overrides: dict = None) -> tuple[bytes, str]:
    """Converts a TAGLUXE `Quote` ORM object directly into an official Duc Anh PDF quotation."""
    ov = overrides or {}
    quote_company = (getattr(quote, 'company', '') or '').strip()
    profile_company = (customer_profile.company if customer_profile and customer_profile.company else '').strip()
    recipient = ov.get('recipient') or quote_company or profile_company or quote.customer_name
    qty = max(1, int(quote.quantity or 1))
    include_vat = bool(ov.get('include_vat', quote.include_vat))
    q_dict = quote.to_dict()
    inferred_rate = int(q_dict.get('vat_rate') or 10) if include_vat else 0
    vat_rate = ov.get('vat_rate')
    if vat_rate is None:
        vat_rate = inferred_rate if include_vat else 0
    total_stored = int(quote.total_price or 0)
    unit_stored = int(quote.unit_price or 0)
    vat_stored = int(getattr(quote, 'vat_amount', 0) or 0)
    vat_factor = 1.0 + ((float(vat_rate) or 10.0) / 100.0)
    if include_vat and vat_stored > 0 and total_stored > vat_stored:
        line_total = total_stored - vat_stored
        unit_price = unit_stored if (unit_stored > 0 and abs(unit_stored * qty - line_total) <= qty) else int(round(line_total / qty))
    elif include_vat and unit_stored > 0 and abs(round(unit_stored * qty * vat_factor) - total_stored) <= qty:
        line_total = unit_stored * qty
        unit_price = unit_stored
    elif include_vat and total_stored > 0:
        line_total = int(round(total_stored / vat_factor))
        unit_price = int(round(line_total / qty))
    else:
        line_total = total_stored or (unit_stored * qty)
        unit_price = unit_stored or int(round(line_total / qty))

    desc = ov.get('description') or _default_item_description(
        quote.category or 'Dây đeo thẻ',
        specs=quote.specs or '',
        notes=quote.notes or '',
    )
    if not ov.get('description'):
        accs = q_dict.get('accessories') or []
        if accs:
            desc = list(desc) + [f'Phụ kiện đi kèm: {", ".join(str(a) for a in accs)}']

    unit_label = 'Bộ' if 'combo' in (quote.category or '').lower() else 'Cái'
    delivery_addr = (
        ov.get('delivery_address')
        or (getattr(quote, 'delivery_address', '') or '').strip()
        or ((customer_profile.address or '').strip() if customer_profile else '')
    )

    spec = {
        'recipient': recipient,
        'delivery_address': delivery_addr,
        'quote_code': quote.id,
        'quote_date': ov.get('quote_date') or (quote.created_at.date() if quote.created_at else _today_vn()),
        'include_vat': include_vat,
        'vat_rate': vat_rate if include_vat else 0,
        'lead_time': ov.get('lead_time') or DEFAULT_ISSUER['lead_time'],
        'validity_days': ov.get('validity_days', 60),
        'items': [{
            'name': quote.category or 'Dây đeo thẻ',
            'unit': unit_label,
            'quantity': qty,
            'unit_price': unit_price,
            'total_price': line_total,
            'description': desc,
        }],
    }
    return generate_quote_pdf_bytes(spec)


def _cli():
    parser = argparse.ArgumentParser(description='Generate official TAGLUXE / Duc Anh quotation PDF.')
    parser.add_argument('--json', required=True, help='Path to JSON spec file or raw JSON string')
    parser.add_argument('--out', help='Output PDF path (optional; defaults to suggested filename in cwd)')
    args = parser.parse_args()

    if os.path.isfile(args.json):
        with open(args.json, 'r', encoding='utf-8') as f:
            spec = json.load(f)
    else:
        spec = json.loads(args.json)

    pdf_bytes, suggested = generate_quote_pdf_bytes(spec)
    out_path = args.out or os.path.abspath(suggested)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(pdf_bytes)
    print(json.dumps({'success': True, 'path': out_path, 'filename': os.path.basename(out_path), 'bytes': len(pdf_bytes)}, ensure_ascii=False))


if __name__ == '__main__':
    _cli()
