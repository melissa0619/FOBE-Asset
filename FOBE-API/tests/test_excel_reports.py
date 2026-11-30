import io
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_reports import build_reports
from excel_reports import workbook_bytes


@pytest.mark.parametrize('report,expected', [
    ('complete', ['Summary', 'Asset Register', 'Confirmed Mappings', 'Unmapped IFC', 'Unmapped itemit', 'Detected Changes']),
    ('confirmed', ['Summary', 'Confirmed Mappings']),
    ('changes', ['Summary', 'Detected Changes']),
])
def test_workbook_sheets_styles_and_text_safety(report, expected):
    mapping = {'model_key': 'black', 'ifc_global_id': 'guid', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': '=saved name', 'verification_status': 'PENDING_VERIFICATION', 'last_verified_at': '2026-01-01T00:00:00Z', 'detected_changes': [{'type': 'MODIFIED', 'source': 'itemit', 'field': 'serial', 'previous': '0001', 'latest': '=2+2'}]}
    elements = [{'model_key': 'black', 'ifc_global_id': 'guid', 'ifc_name': '桌子', 'ifc_description': 'Long description\nsecond line', 'ifc_type': 'IFCFURNITURE'}, {'model_key': 'white', 'ifc_global_id': 'other', 'ifc_name': 'Chair', 'ifc_type': 'IFCFURNITURE'}]
    assets = [{'id': 'item', 'name': 'Desk', 'serial': '0001', 'is_active': True}, {'id': 'free', 'name': 'Monitor', 'is_active': True}]
    mapping['verified_snapshots'] = {'ifc': elements[0], 'itemit': assets[0]}
    reports = build_reports([mapping], elements, assets, [])
    wb = load_workbook(io.BytesIO(workbook_bytes(report, reports, ifc_sync='2026-01-01T00:00:00Z', itemit_sync='2026-01-02T00:00:00Z', active_item_ids={'item', 'free'})))
    assert wb.sheetnames == expected
    assert wb['Summary']['B6'].value == 2 and wb['Summary']['B7'].value == 2
    if 'Confirmed Mappings' in wb:
        ws = wb['Confirmed Mappings']; headers = {c.value: c.column for c in ws[2]}
        assert ws.max_row == 3 and ws.freeze_panes == 'C3' and ws.auto_filter.ref.startswith('A2:')
        assert ws.cell(3, headers['itemit Serial Number']).value == '0001'
        assert ws.cell(3, headers['itemit Serial Number']).number_format == '@'
        assert ws.cell(3, headers['Mapping Display Name']).value == '=saved name'
        assert ws.cell(3, headers['Mapping Display Name']).data_type == 's'
        assert ws.cell(3, headers['Last Verified At (UTC+8)']).value.hour == 8
        assert ws.column_dimensions[ws.cell(2, headers['IFC GlobalId']).column_letter].hidden
    if 'Detected Changes' in wb:
        ws = wb['Detected Changes']; headers = {c.value: c.column for c in ws[2]}
        assert ws.cell(3, headers['Latest Value']).value == '=2+2'
        assert ws.cell(3, headers['Latest Value']).data_type == 's'
    if 'Unmapped IFC' in wb: assert wb['Unmapped IFC'].max_row == 3 and wb['Unmapped itemit'].max_row == 3


def test_empty_report_has_headers_and_no_fake_data():
    wb = load_workbook(io.BytesIO(workbook_bytes('complete', build_reports([], [], [], []))))
    assert wb['Asset Register'].max_row == 2
    assert wb['Summary']['B13'].value == 'Not available'
