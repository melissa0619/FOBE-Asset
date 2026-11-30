"""Workbook formatting for the existing read-only asset report projection."""
from datetime import datetime, timezone, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

MALAYSIA = timezone(timedelta(hours=8))
REGISTER_GROUPS = [
    ('Overview', ['No.', 'Record Type'], 'EDF2F7'),
    ('IFC input', ['IFC Element Name', 'IFC Model', 'IFC Element Type', 'IFC Description', 'IFC Tag'], 'DCE8F7'),
    ('itemit input', ['itemit Asset Name', 'itemit Serial Number', 'itemit Location', 'itemit Description', 'itemit Collection', 'itemit Asset Type'], 'F9EBCE'),
    ('Mapping output', ['Mapping Display Name', 'Mapping Status', 'Review Status', 'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)', 'Last Checked At (UTC+8)', 'Detected Changes', 'IFC Source Availability', 'itemit Source Availability'], 'D9EFE3'),
    ('Technical references', ['IFC GlobalId', 'itemit UUID', 'Mapping ID'], 'E5E7EB'),
]
IFC_GROUPS = [('IFC input', ['No.', 'IFC Element Name', 'IFC Model', 'IFC Element Type', 'IFC Description', 'IFC Tag', 'Mapping Status'], 'DCE8F7'), ('Technical references', ['IFC GlobalId'], 'E5E7EB')]
ITEM_GROUPS = [('itemit input', ['No.', 'itemit Asset Name', 'itemit Serial Number', 'itemit Location', 'itemit Description', 'itemit Collection', 'itemit Asset Type', 'Mapping Status'], 'F9EBCE'), ('Technical references', ['itemit UUID'], 'E5E7EB')]
CHANGE_GROUPS = [('Change details', ['No.', 'Asset Name', 'Mapping Display Name', 'Room', 'Mapping Status', 'Review Status', 'Change Type', 'Source', 'Changed Property', 'Previous Value', 'Latest Value', 'Detected At (UTC+8)', 'Last Verified At (UTC+8)'], 'DCE8F7'), ('Technical references', ['IFC GlobalId', 'itemit UUID', 'Mapping ID'], 'E5E7EB')]
DATE_COLUMNS = {'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)', 'Last Checked At (UTC+8)', 'Detected At (UTC+8)'}
TEXT_COLUMNS = {'itemit Serial Number', 'IFC GlobalId', 'itemit UUID', 'Mapping ID'}
STATUS_COLORS = {'Confirmed': 'D9EFE3', 'Pending verification': 'FFF0C2', 'Not mapped': 'E5E7EB', 'Source deleted': 'FADBD8', 'Source unavailable': 'FFF0C2'}

def human(value):
    if value is None: return ''
    if isinstance(value, dict): return '; '.join(f'{str(k).replace("_", " ")}: {human(v)}' for k, v in value.items())
    if isinstance(value, (list, tuple)): return ', '.join(human(v) for v in value)
    return str(value)

def as_date(value):
    if not value: return None
    try:
        if isinstance(value, datetime):
            return (value.astimezone(MALAYSIA) if value.tzinfo else value).replace(tzinfo=None)
        value = str(value)
        if len(value) == 19: return datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (dt.astimezone(MALAYSIA) if dt.tzinfo else dt).replace(tzinfo=None)
    except (ValueError, TypeError): return None

def add_table(wb, name, rows, groups):
    ws = wb.create_sheet(name); columns = [c for _, cols, _ in groups for c in cols]
    thin = Side(style='thin', color='DEE3EA'); border = Border(bottom=thin)
    start = 1
    for title, cols, color in groups:
        end = start + len(cols) - 1
        if end > start: ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=end)
        cell = ws.cell(1, start, title); cell.fill = PatternFill('solid', fgColor=color); cell.font = Font(name='Calibri', size=11, bold=True, color='24344A'); cell.alignment = Alignment(horizontal='center')
        for index in range(start, end + 1): ws.cell(1, index).fill = PatternFill('solid', fgColor=color)
        if title == 'Technical references':
            for index in range(start, end + 1): ws.column_dimensions[get_column_letter(index)].outlineLevel = 1; ws.column_dimensions[get_column_letter(index)].hidden = True
            if start > 1: ws.column_dimensions[get_column_letter(start - 1)].collapsed = True
        start = end + 1
    ws.row_dimensions[1].height = 23; ws.row_dimensions[2].height = 32
    for index, name in enumerate(columns, 1):
        cell = ws.cell(2, index, name); cell.font = Font(name='Calibri', size=10, bold=True, color='25344A'); cell.fill = PatternFill('solid', fgColor='E8EEF5'); cell.alignment = Alignment(vertical='center', wrap_text=True); cell.border = border
        width = 12 if name == 'No.' else 22 if name in TEXT_COLUMNS else 32 if 'Description' in name or name in ('Previous Value', 'Latest Value') else 20
        ws.column_dimensions[get_column_letter(index)].width = width
    styles = {}
    body_font = Font(name='Calibri', size=10, color='24344A')
    body_alignment = Alignment(vertical='top', wrap_text=True)
    for number, row in enumerate(rows, 1):
        for index, name in enumerate(columns, 1):
            value = number if name == 'No.' else row.get(name)
            cell = ws.cell(number + 2, index)
            if name in DATE_COLUMNS:
                cell.value = as_date(value)
            elif isinstance(value, (int, float)) and name not in TEXT_COLUMNS: cell.value = value
            elif value is not None:
                cell.value = human(value); cell.data_type = 's'
            color = STATUS_COLORS.get(cell.value) if name in ('Mapping Status', 'Review Status', 'Change Type') else None
            if name == 'Previous Value': color = 'FCE8E6'
            if name == 'Latest Value': color = 'E3F3E8'
            color = color or ('FFFFFF' if number % 2 else 'F5F7FA')
            number_format = 'yyyy-mm-dd hh:mm:ss' if name in DATE_COLUMNS else '@' if name in TEXT_COLUMNS else 'General'
            style_key = (color, number_format)
            if style_key not in styles:
                cell.font = body_font; cell.alignment = body_alignment; cell.border = border
                cell.fill = PatternFill('solid', fgColor=color); cell.number_format = number_format
                styles[style_key] = cell._style
            else:
                cell._style = styles[style_key]
        longest = max((len(human(row.get(name))) for name in ('IFC Description', 'itemit Description', 'Previous Value', 'Latest Value')), default=0)
        ws.row_dimensions[number + 2].height = min(120, max(30, 15 * (1 + longest // 36)))
    ws.freeze_panes = 'C3'; ws.auto_filter.ref = f'A2:{get_column_letter(len(columns))}{max(2, len(rows) + 2)}'; ws.sheet_properties.outlinePr.summaryRight = False

def workbook_bytes(report, reports, *, ifc_sync=None, itemit_sync=None, active_item_ids=None):
    register = reports['complete'][1]; confirmed = reports['confirmed'][1]; changes = reports['changes'][1]
    ifc_unmapped = [row for row in register if row['Record Type'] == 'Unmapped IFC element']
    item_unmapped = [row for row in register if row['Record Type'] == 'Unmapped itemit asset']
    ifc_mapped = [row for row in confirmed if row.get('IFC Source Availability') == 'Available']
    item_mapped = [row for row in confirmed if row.get('itemit UUID') in active_item_ids] if active_item_ids is not None else [row for row in confirmed if row.get('itemit Source Availability') == 'Available']
    total_ifc = len(ifc_unmapped) + len(ifc_mapped); total_item = len(item_unmapped) + len(item_mapped)
    wb = Workbook(); summary = wb.active; summary.title = 'Summary'; summary.column_dimensions['A'].width = 42; summary.column_dimensions['B'].width = 28
    title = {'complete': 'Complete Asset Register', 'confirmed': 'Confirmed Mappings', 'changes': 'Asset Change Report'}[report]
    summary['A1'] = title; summary['A1'].font = Font(name='Calibri', size=18, bold=True, color='204463'); summary.row_dimensions[1].height = 32
    values = [('Exported at (Malaysia time, UTC+8)', datetime.now(MALAYSIA).replace(tzinfo=None)), ('Latest itemit synchronization (UTC+8)', as_date(itemit_sync)), ('IFC index published at (UTC+8)', as_date(ifc_sync)), ('Total eligible IFC elements', total_ifc), ('Total active itemit assets', total_item), ('Confirmed mappings', len(confirmed)), ('Unmapped IFC elements', len(ifc_unmapped)), ('Unmapped itemit assets', len(item_unmapped)), ('Mappings awaiting verification', sum(r['Review Status'] == 'Pending verification' for r in confirmed)), ('Unmapped informational changes', len({(r.get('Source'), r.get('IFC GlobalId'), r.get('itemit UUID')) for r in changes if r.get('Review Status') == 'Informational change'})), ('IFC mapping completion', len(ifc_mapped) / total_ifc if total_ifc else None), ('itemit mapping completion', len(item_mapped) / total_item if total_item else None)]
    for index, (label, value) in enumerate(values, 3):
        summary.cell(index, 1, label).font = Font(name='Calibri', bold=True, color='24344A'); cell = summary.cell(index, 2, value if value is not None else 'Not available'); cell.font = Font(name='Calibri', color='24344A'); cell.fill = PatternFill('solid', fgColor='F3F7FB')
        if isinstance(value, datetime): cell.number_format = 'yyyy-mm-dd hh:mm:ss'
        elif label.endswith('completion') and value is not None: cell.number_format = '0.0%'
    if report == 'complete': add_table(wb, 'Asset Register', register, REGISTER_GROUPS)
    if report in ('complete', 'confirmed'): add_table(wb, 'Confirmed Mappings', confirmed, REGISTER_GROUPS)
    if report == 'complete': add_table(wb, 'Unmapped IFC', ifc_unmapped, IFC_GROUPS); add_table(wb, 'Unmapped itemit', item_unmapped, ITEM_GROUPS)
    if report in ('complete', 'changes'): add_table(wb, 'Detected Changes', changes, CHANGE_GROUPS)
    output = BytesIO(); wb.save(output); return output.getvalue()
