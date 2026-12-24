"""Zero-dependency standards-compliant OOXML (.xlsx) generator for supplier settlement & P&L exports."""
import io
import zipfile
from xml.sax.saxutils import escape as xml_escape
from backend.admin.order_services import PRODUCT_TYPES, batch_label
from backend.time_utils import vietnam_now


def _safe_text(val) -> str:
    """Neutralizes spreadsheet formula injection for untrusted text fields."""
    text = '' if val is None else str(val)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if text and text[0] in ('=', '+', '-', '@', '\t'):
        text = "'" + text
    return text


def _col_letter(idx: int) -> str:
    """1-based column index to Excel letter (1 -> A, 27 -> AA)."""
    out = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out.append(chr(65 + rem))
    return ''.join(reversed(out))


# Style indices mapped in xl/styles.xml
STYLE_NORMAL = 0
STYLE_TITLE = 1
STYLE_SUBTITLE = 2
STYLE_HEADER = 3
STYLE_NUM = 4
STYLE_CURRENCY = 5
STYLE_TOTAL_LABEL = 6
STYLE_TOTAL_NUM = 7
STYLE_TOTAL_CURRENCY = 8
STYLE_PCT = 9
STYLE_LINK = 10
# Per-cluster subtle color fills (C1 Mint, C2 Sky, C3 Amber, C4 Rose) -> (text, num, currency)
CLUSTER_STYLES = {
    '1': (11, 12, 13),
    '2': (14, 15, 16),
    '3': (17, 18, 19),
    '4': (20, 21, 22),
}


def _cluster_styles_for(batch_key: str):
    slot = (batch_key or '')[-1:] if (batch_key or '').endswith(('C1', 'C2', 'C3', 'C4')) else ''
    return CLUSTER_STYLES.get(slot, (STYLE_NORMAL, STYLE_NUM, STYLE_CURRENCY))


def _cell_xml(col_idx: int, row_idx: int, value, style: int = 0, formula: str = None):
    ref = f'{_col_letter(col_idx)}{row_idx}'
    if formula is not None:
        return f'<c r="{ref}" s="{style}"><f>{xml_escape(formula)}</f></c>'
    if value is None or value == '':
        return f'<c r="{ref}" s="{style}"/>'
    if isinstance(value, bool):
        return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t>{xml_escape("Có" if value else "Không")}</t></is></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    safe = _safe_text(value)
    return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{xml_escape(safe)}</t></is></c>'


def _build_sheet_xml(rows, col_widths, freeze_row=None, merges=None):
    cols_xml = ''.join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(col_widths, start=1)
    )
    sheet_views = ''
    if freeze_row:
        sheet_views = (
            '<sheetViews><sheetView workbookViewId="0">'
            f'<pane ySplit="{freeze_row}" topLeftCell="A{freeze_row + 1}" activePane="bottomLeft" state="frozen"/>'
            '</sheetView></sheetViews>'
        )

    rows_xml_parts = []
    for r_idx, row_spec in enumerate(rows, start=1):
        height = row_spec.get('height')
        ht_attr = f' ht="{height}" customHeight="1"' if height else ''
        cells_xml = []
        for c_idx, cell in enumerate(row_spec['cells'], start=1):
            if isinstance(cell, dict):
                cells_xml.append(
                    _cell_xml(c_idx, r_idx, cell.get('v'), style=cell.get('s', 0), formula=cell.get('f'))
                )
            else:
                cells_xml.append(_cell_xml(c_idx, r_idx, cell, style=0))
        rows_xml_parts.append(f'<row r="{r_idx}"{ht_attr}>{"".join(cells_xml)}</row>')

    merge_xml = ''
    if merges:
        merge_tags = ''.join(f'<mergeCell ref="{m}"/>' for m in merges)
        merge_xml = f'<mergeCells count="{len(merges)}">{merge_tags}</mergeCells>'

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'{sheet_views}'
        '<sheetFormatPr defaultRowHeight="22"/>'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(rows_xml_parts)}</sheetData>'
        f'{merge_xml}'
        '</worksheet>'
    )


def _styles_xml():
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="2">
    <numFmt numFmtId="164" formatCode="#,##0&quot; đ&quot;"/>
    <numFmt numFmtId="165" formatCode="0.0%"/>
  </numFmts>
  <fonts count="6">
    <font><sz val="11"/><name val="Calibri"/><color rgb="FF0F1714"/></font>
    <font><b/><sz val="14"/><name val="Calibri"/><color rgb="FF0E1412"/></font>
    <font><sz val="10"/><name val="Calibri"/><color rgb="FF50635A"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/><color rgb="FF0E1412"/></font>
    <font><u/><sz val="10"/><name val="Calibri"/><color rgb="FF14533C"/></font>
  </fonts>
  <fills count="9">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF111B17"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFE6F3EC"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFECF5F0"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFEBFBF3"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFEDF6FE"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFFFF8E6"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFFFF0F2"/></patternFill></fill>
  </fills>
  <borders count="3">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFD5E0DA"/></left>
      <right style="thin"><color rgb="FFD5E0DA"/></right>
      <top style="thin"><color rgb="FFD5E0DA"/></top>
      <bottom style="thin"><color rgb="FFD5E0DA"/></bottom>
    </border>
    <border>
      <left style="thin"><color rgb="FF14533C"/></left>
      <right style="thin"><color rgb="FF14533C"/></right>
      <top style="medium"><color rgb="FF14533C"/></top>
      <bottom style="medium"><color rgb="FF14533C"/></bottom>
    </border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="23">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="1" fillId="4" borderId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" applyFont="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="3" fillId="2" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>
    <xf numFmtId="3" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="3" borderId="2" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="3" fontId="4" fillId="3" borderId="2" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="4" fillId="3" borderId="2" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="5" fillId="0" borderId="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="0" fillId="5" borderId="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="3" fontId="0" fillId="5" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="5" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="6" borderId="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="3" fontId="0" fillId="6" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="6" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="7" borderId="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="3" fontId="0" fillId="7" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="7" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="8" borderId="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="3" fontId="0" fillId="8" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="8" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
  </cellXfs>
</styleSheet>"""


def build_xlsx_bytes(sheets):
    """
    sheets: list of dicts {'name': str, 'rows': list, 'widths': list, 'freeze_row': int|None, 'merges': list|None}
    Returns raw .xlsx bytes.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_overrides = ''.join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr('[Content_Types].xml', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f'{sheet_overrides}'
            '</Types>'
        ))
        zf.writestr('_rels/.rels', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'
        ))

        wb_sheets = ''.join(
            f'<sheet name="{xml_escape(s["name"][:31])}" sheetId="{i}" r:id="rId{i}"/>'
            for i, s in enumerate(sheets, start=1)
        )
        zf.writestr('xl/workbook.xml', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{wb_sheets}</sheets>'
            '</workbook>'
        ))

        wb_rels = ''.join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        wb_rels += (
            f'<Relationship Id="rId{len(sheets) + 1}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        )
        zf.writestr('xl/_rels/workbook.xml.rels', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{wb_rels}'
            '</Relationships>'
        ))
        zf.writestr('xl/styles.xml', _styles_xml())

        for i, s in enumerate(sheets, start=1):
            xml = _build_sheet_xml(
                s['rows'],
                s['widths'],
                freeze_row=s.get('freeze_row'),
                merges=s.get('merges'),
            )
            zf.writestr(f'xl/worksheets/sheet{i}.xml', xml)

    return buf.getvalue()


def generate_supplier_settlement_xlsx(orders, period_title: str, site_origin: str, mode: str = 'supplier'):
    """
    Generates an .xlsx workbook for supplier settlement:
      - mode='supplier': Sheet 1 (Doi_soat_NCC — hides selling prices & margins, color-coded by cluster) + Sheet 2 (Tong_hop_cum)
      - mode='full': Sheet 1 (Doi_soat_NCC) + Sheet 2 (Doanh_thu_Loi_nhuan) + Sheet 3 (Tong_hop_cum)
    """
    active_orders = [o for o in orders if o.order_status != 'Đã hủy']
    exported_at = vietnam_now().strftime('%d/%m/%Y %H:%M')
    origin = (site_origin or '').rstrip('/')

    def full_mockup(o):
        url = o.mockup_url
        if not url:
            return ''
        return url if url.startswith('http') else f'{origin}{url}'

    # --- Sheet 1: Đối soát nhà cung cấp (safe to send directly to supplier) ---
    s1_rows = [
        {'height': 30, 'cells': [{'v': f'TAGLUXE · BẢNG ĐỐI SOÁT TIỀN NHẬP NHÀ CUNG CẤP ({period_title})', 's': STYLE_TITLE}]},
        {'height': 20, 'cells': [{'v': f'Ngày xuất: {exported_at} · Tổng số đơn tính tiền: {len(active_orders)} · Mỗi cụm tuần được tô màu riêng biệt', 's': STYLE_SUBTITLE}]},
        {'height': 10, 'cells': []},
        {
            'height': 28,
            'cells': [
                {'v': h, 's': STYLE_HEADER} for h in (
                    'STT', 'Mã đơn', 'Ngày đơn', 'Cụm kỳ', 'Khách hàng',
                    'Loại sản phẩm', 'Quy cách in', 'SL in', 'Đơn giá nhập',
                    'Phụ phí xưởng', 'Thành tiền nhập', 'TT NCC', 'Link ảnh mockup', 'Ghi chú xưởng'
                )
            ]
        },
    ]
    start_row = 5
    for idx, o in enumerate(active_orders, start=1):
        r = start_row + idx - 1
        st_txt, st_num, st_cur = _cluster_styles_for(o.batch_key)
        s1_rows.append({
            'height': 24,
            'cells': [
                {'v': idx, 's': st_num},
                {'v': o.id, 's': st_txt},
                {'v': o.order_date.strftime('%d/%m/%Y') if o.order_date else '', 's': st_txt},
                {'v': batch_label(o.batch_key, short=True), 's': st_txt},
                {'v': o.customer_name, 's': st_txt},
                {'v': PRODUCT_TYPES.get(o.product_type, o.product_type), 's': st_txt},
                {'v': o.product_spec or '—', 's': st_txt},
                {'v': int(o.quantity or 0), 's': st_num},
                {'v': int(o.cost_unit_price or 0), 's': st_cur},
                {'v': int(o.cost_extra or 0), 's': st_cur},
                {'f': f'H{r}*I{r}+J{r}', 's': st_cur},
                {'v': 'Đã TT' if o.supplier_paid else 'Chưa TT', 's': st_txt},
                {'v': full_mockup(o), 's': STYLE_LINK if o.mockup_url else st_txt},
                {'v': o.notes or '', 's': st_txt},
            ],
        })

    end_row = start_row + len(active_orders) - 1
    if active_orders:
        s1_rows.append({
            'height': 28,
            'cells': [
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': 'TỔNG CỘNG PHẢI TRẢ NCC', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': f'{len(active_orders)} đơn', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'f': f'SUM(H{start_row}:H{end_row})', 's': STYLE_TOTAL_NUM},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'f': f'SUM(J{start_row}:J{end_row})', 's': STYLE_TOTAL_CURRENCY},
                {'f': f'SUM(K{start_row}:K{end_row})', 's': STYLE_TOTAL_CURRENCY},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
                {'v': '', 's': STYLE_TOTAL_LABEL},
            ],
        })

    sheets = [{
        'name': 'Doi_soat_NCC',
        'rows': s1_rows,
        'widths': [6, 16, 13, 20, 22, 18, 30, 10, 15, 15, 18, 12, 34, 28],
        'freeze_row': 4,
        'merges': ['A1:N1', 'A2:N2'],
    }]

    if mode == 'full':
        # --- Sheet 2: Doanh thu & Lợi nhuận nội bộ ---
        s2_rows = [
            {'height': 30, 'cells': [{'v': f'TAGLUXE · BÁO CÁO DOANH THU & LÃI GỘP NỘI BỘ ({period_title})', 's': STYLE_TITLE}]},
            {'height': 20, 'cells': [{'v': f'Tài liệu nội bộ chủ shop · Ngày xuất: {exported_at}', 's': STYLE_SUBTITLE}]},
            {'height': 10, 'cells': []},
            {
                'height': 28,
                'cells': [
                    {'v': h, 's': STYLE_HEADER} for h in (
                        'STT', 'Mã đơn', 'Ngày đơn', 'Cụm kỳ', 'Khách hàng', 'SĐT',
                        'Loại SP & Quy cách', 'SL in', 'Đơn giá bán', 'Doanh thu bán',
                        'Đơn giá nhập', 'Phụ phí xưởng', 'Tiền nhập NCC', 'Lãi gộp', 'Tỷ suất lãi', 'Trạng thái'
                    )
                ]
            },
        ]
        for idx, o in enumerate(active_orders, start=1):
            r = start_row + idx - 1
            st_txt, st_num, st_cur = _cluster_styles_for(o.batch_key)
            desc = PRODUCT_TYPES.get(o.product_type, o.product_type)
            if o.product_spec:
                desc = f'{desc} · {o.product_spec}'
            s2_rows.append({
                'height': 24,
                'cells': [
                    {'v': idx, 's': st_num},
                    {'v': o.id, 's': st_txt},
                    {'v': o.order_date.strftime('%d/%m/%Y') if o.order_date else '', 's': st_txt},
                    {'v': batch_label(o.batch_key, short=True), 's': st_txt},
                    {'v': o.customer_name, 's': st_txt},
                    {'v': o.customer_phone, 's': st_txt},
                    {'v': desc, 's': st_txt},
                    {'v': int(o.quantity or 0), 's': st_num},
                    {'v': int(o.sell_unit_price or 0), 's': st_cur},
                    {'v': int(o.sell_total or 0), 's': st_cur},
                    {'v': int(o.cost_unit_price or 0), 's': st_cur},
                    {'v': int(o.cost_extra or 0), 's': st_cur},
                    {'f': f'H{r}*K{r}+L{r}', 's': st_cur},
                    {'f': f'J{r}-M{r}', 's': st_cur},
                    {'f': f'IF(J{r}>0,N{r}/J{r},0)', 's': STYLE_PCT},
                    {'v': o.order_status, 's': st_txt},
                ],
            })
        if active_orders:
            tr = end_row + 1
            s2_rows.append({
                'height': 28,
                'cells': [
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'v': 'TỔNG CỘNG', 's': STYLE_TOTAL_LABEL},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'v': f'{len(active_orders)} đơn', 's': STYLE_TOTAL_LABEL},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'f': f'SUM(H{start_row}:H{end_row})', 's': STYLE_TOTAL_NUM},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'f': f'SUM(J{start_row}:J{end_row})', 's': STYLE_TOTAL_CURRENCY},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                    {'f': f'SUM(L{start_row}:L{end_row})', 's': STYLE_TOTAL_CURRENCY},
                    {'f': f'SUM(M{start_row}:M{end_row})', 's': STYLE_TOTAL_CURRENCY},
                    {'f': f'SUM(N{start_row}:N{end_row})', 's': STYLE_TOTAL_CURRENCY},
                    {'f': f'IF(J{tr}>0,N{tr}/J{tr},0)', 's': STYLE_PCT},
                    {'v': '', 's': STYLE_TOTAL_LABEL},
                ],
            })
        sheets.append({
            'name': 'Doanh_thu_Loi_nhuan',
            'rows': s2_rows,
            'widths': [6, 16, 13, 20, 22, 14, 30, 10, 14, 17, 14, 14, 17, 17, 12, 16],
            'freeze_row': 4,
            'merges': ['A1:P1', 'A2:P2'],
        })

    # --- Summary Sheet: Tổng hợp theo Cụm kỳ & Loại sản phẩm ---
    grouped = {}
    for o in active_orders:
        k = (o.batch_key, o.product_type)
        if k not in grouped:
            grouped[k] = {'count': 0, 'qty': 0, 'cost': 0, 'sell': 0}
        grouped[k]['count'] += 1
        grouped[k]['qty'] += int(o.quantity or 0)
        grouped[k]['cost'] += int(o.cost_total or 0)
        grouped[k]['sell'] += int(o.sell_total or 0)

    sum_headers = (
        ('Cụm tính giá', 'Loại sản phẩm', 'Số đơn', 'Tổng SL in', 'Tổng tiền nhập NCC')
        if mode == 'supplier'
        else ('Cụm tính giá', 'Loại sản phẩm', 'Số đơn', 'Tổng SL in', 'Tổng tiền nhập NCC', 'Doanh thu bán', 'Lãi gộp')
    )
    sum_rows = [
        {'height': 30, 'cells': [{'v': f'TỔNG HỢP THEO CỤM KỲ & LOẠI SẢN PHẨM ({period_title})', 's': STYLE_TITLE}]},
        {'height': 20, 'cells': [{'v': 'Mặc định gom theo 4 cụm mỗi tháng: 01–08 · 09–16 · 17–24 · 25–cuối tháng', 's': STYLE_SUBTITLE}]},
        {'height': 10, 'cells': []},
        {'height': 28, 'cells': [{'v': h, 's': STYLE_HEADER} for h in sum_headers]},
    ]
    sorted_keys = sorted(grouped.keys())
    for idx, (bkey, ptype) in enumerate(sorted_keys, start=1):
        g = grouped[(bkey, ptype)]
        r = start_row + idx - 1
        st_txt, st_num, st_cur = _cluster_styles_for(bkey)
        row_cells = [
            {'v': batch_label(bkey), 's': st_txt},
            {'v': PRODUCT_TYPES.get(ptype, ptype), 's': st_txt},
            {'v': g['count'], 's': st_num},
            {'v': g['qty'], 's': st_num},
            {'v': g['cost'], 's': st_cur},
        ]
        if mode != 'supplier':
            row_cells.extend([
                {'v': g['sell'], 's': st_cur},
                {'f': f'F{r}-E{r}', 's': st_cur},
            ])
        sum_rows.append({'height': 24, 'cells': row_cells})

    if sorted_keys:
        er = start_row + len(sorted_keys) - 1
        tot_cells = [
            {'v': 'TỔNG CỘNG', 's': STYLE_TOTAL_LABEL},
            {'v': '', 's': STYLE_TOTAL_LABEL},
            {'f': f'SUM(C{start_row}:C{er})', 's': STYLE_TOTAL_NUM},
            {'f': f'SUM(D{start_row}:D{er})', 's': STYLE_TOTAL_NUM},
            {'f': f'SUM(E{start_row}:E{er})', 's': STYLE_TOTAL_CURRENCY},
        ]
        if mode != 'supplier':
            tot_cells.extend([
                {'f': f'SUM(F{start_row}:F{er})', 's': STYLE_TOTAL_CURRENCY},
                {'f': f'SUM(G{start_row}:G{er})', 's': STYLE_TOTAL_CURRENCY},
            ])
        sum_rows.append({'height': 28, 'cells': tot_cells})

    last_col = 'E' if mode == 'supplier' else 'G'
    sheets.append({
        'name': 'Tong_hop_cum',
        'rows': sum_rows,
        'widths': [26, 22, 12, 14, 20] if mode == 'supplier' else [26, 22, 12, 14, 20, 20, 20],
        'freeze_row': 4,
        'merges': [f'A1:{last_col}1', f'A2:{last_col}2'],
    })

    return build_xlsx_bytes(sheets)
