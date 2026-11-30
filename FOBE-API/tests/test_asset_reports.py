import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_reports import build_reports, csv_bytes, timestamp


def test_read_only_reports_join_and_format():
    mapping = {'model_key': 'black', 'ifc_global_id': 'one', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Mapped desk', 'display_name_source': 'CUSTOM', 'verification_status': 'PENDING_VERIFICATION', 'created_at': '2026-01-01T00:00:00Z', 'detected_changes': [{'type': 'MODIFIED', 'source': 'itemit', 'field': 'serial', 'previous': '001', 'latest': '=1+1'}, {'type': 'MODIFIED', 'source': 'ifc', 'field': 'ifc_name', 'previous': 'Old', 'latest': 'New'}]}
    ifc = [{'model_key': 'black', 'ifc_global_id': 'one', 'ifc_name': 'New', 'ifc_type': 'IFCFURNISHINGELEMENT'}, {'model_key': 'building', 'ifc_global_id': 'one', 'ifc_type': 'IFCFURNISHINGELEMENT'}, {'model_key': 'black', 'ifc_global_id': 'two', 'ifc_name': 'Unmapped', 'ifc_type': 'IFCFURNISHINGELEMENT'}]
    assets = [{'id': 'asset', 'name': 'Chair, "Blue"', 'serial': '001', 'is_active': True}, {'id': 'free', 'name': '自由\nDesk', 'is_active': True}]
    unmapped = [{'source_category': 'itemit', 'source_identity': 'free', 'source_name': '自由\nDesk', 'changed_fields': {'name': {'previous': 'Old', 'latest': 'New'}}}]
    reports = build_reports([mapping], ifc, assets, unmapped)
    register = reports['complete'][1]
    assert len(register) == 3
    assert [r['Record Type'] for r in register] == ['Confirmed mapping', 'Unmapped IFC element', 'Unmapped itemit asset']
    assert register[0]['Mapping Display Name'] == 'Mapped desk'
    assert register[0]['Review Status'] == 'Pending verification'
    assert register[2]['Review Status'] == 'Informational change'
    assert len(reports['confirmed'][1]) == 1 and len(reports['changes'][1]) == 3
    data = csv_bytes(*reports['changes']); assert data.startswith(b'\xef\xbb\xbf')
    parsed = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
    assert parsed[0]['Latest Value'] == "'=1+1" and parsed[0]['Previous Value'] == '001'
    assert parsed[1]['Source'] == 'IFC'
    assert timestamp('2026-01-01T00:00:00Z') == '2026-01-01 08:00:00'


def test_legacy_and_v2_mapping_normalization_for_reports():
    from firestore_mapping_store import FirestoreMappingStore
    from mapping_schema import to_v2
    legacy = {'model_key': 'black', 'ifc_global_id': 'guid', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'BASELINE_REQUIRED'}
    class Snapshot:
        exists = True
        def __init__(self, data): self.data = data
        def to_dict(self): return self.data
    for raw in (legacy, to_v2(legacy)):
        mapping = FirestoreMappingStore._serialize(Snapshot(raw))
        row = build_reports([mapping], [], [], [])['confirmed'][1][0]
        assert row['Mapping Status'] == 'Confirmed'
        assert row['Review Status'] == 'Source unavailable'
        assert row['IFC GlobalId'] == 'guid' and row['itemit UUID'] == 'asset'


def test_http_report_reads_isolated_sqlite_and_valid_bundle_without_writes(tmp_path, monkeypatch):
    import hashlib
    import json
    import sqlite3
    from fastapi.testclient import TestClient
    import main
    from unmapped_change_store import UnmappedChangeStore
    source = 'a' * 64; models = []
    for key in ('building', 'black', 'white', 'foyer', 'research'):
        index = {'schemaVersion': '1.0', 'modelKey': key, 'sourceSha256': source, 'elementCount': 1, 'elements': [{'identity': {'modelKey': key, 'globalId': '0abcdefghijklmnopqrstu'}, 'name': 'Desk', 'ifcType': 'IFCFURNISHINGELEMENT'}]}
        raw = json.dumps(index).encode(); (tmp_path / f'{key}.index.json').write_bytes(raw)
        models.append({'key': key, 'file': f'{key}.index.json', 'sourceSha256': source, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1})
    (tmp_path / 'manifest.json').write_text(json.dumps({'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': models}), encoding='utf8')
    db = tmp_path / 'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('CREATE TABLE items (id TEXT, name TEXT, raw_json TEXT, is_active INTEGER); CREATE TABLE item_locations (item_id TEXT, location TEXT); CREATE TABLE collections (id TEXT, name TEXT); CREATE TABLE item_collections (item_id TEXT, collection_id TEXT, source TEXT);')
        conn.execute('INSERT INTO items VALUES (?, ?, ?, ?)', ('asset', 'Chair', json.dumps({'id': 'asset', 'name': 'Chair'}), 1))
    monitor = UnmappedChangeStore(tmp_path / 'monitor.db', db)
    with monitor._connect() as conn:
        monitor._record(conn, category='itemit', identity='free', name='Monitor', previous={'serial': 'A'}, latest={'serial': 'B'}, generation='sample', observed_at='2026-01-02T00:00:00Z')
    class Store:
        def list(self): return [{'model_key': 'black', 'ifc_global_id': '0abcdefghijklmnopqrstu', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'VERIFIED', 'verified_snapshots': {'ifc': {'ifc_name': 'Desk'}, 'itemit': {'name': 'Chair'}}}]
        def list_history(self): return []
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true'); monkeypatch.setenv('FOBE_PUBLISHED_IFC_INDEX_DIR', str(tmp_path))
    monkeypatch.setattr(main, 'DATABASE_PATH', db); monkeypatch.setattr(main, 'mapping_store', lambda: Store()); monkeypatch.setattr(main, 'unmapped_change_store', lambda: monitor)
    before = (db.read_bytes(), monitor.path.read_bytes())
    response = TestClient(main.app).get('/mapped-assets.csv?report=confirmed')
    assert response.status_code == 200
    assert response.content.startswith(b'\xef\xbb\xbf') and 'Confirmed_Mappings_' in response.headers['content-disposition']
    rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert len(rows) == 1 and rows[0]['itemit Asset Name'] == 'Chair'
    changed = TestClient(main.app).get('/mapped-assets.csv?report=changes')
    change_rows = list(csv.DictReader(io.StringIO(changed.content.decode('utf-8-sig'))))
    assert len(change_rows) == 1 and change_rows[0]['Review Status'] == 'Informational change'
    from openpyxl import load_workbook
    for report in ('complete', 'confirmed', 'changes'):
        csv_response = TestClient(main.app).get(f'/mapped-assets.csv?report={report}&format=csv')
        assert csv_response.status_code == 200 and csv_response.content.startswith(b'\xef\xbb\xbf')
        excel_response = TestClient(main.app).get(f'/mapped-assets.csv?report={report}&format=xlsx')
        assert excel_response.status_code == 200 and excel_response.content.startswith(b'PK\x03\x04')
        assert excel_response.headers['content-type'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        assert '.xlsx' in excel_response.headers['content-disposition']
        assert load_workbook(io.BytesIO(excel_response.content)).sheetnames[0] == 'Summary'
    assert before == (db.read_bytes(), monitor.path.read_bytes())


def test_confirmed_report_uses_verified_values_until_verification():
    mapping = {'model_key': 'black', 'ifc_global_id': 'one', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Custom', 'verification_status': 'PENDING_VERIFICATION', 'verified_snapshots': {'ifc': {'ifc_name': 'Old', 'ifc_description': 'Original'}, 'itemit': {'name': 'Old asset', 'serial': 'OLD'}}}
    ifc = [{'model_key': 'black', 'ifc_global_id': 'one', 'ifc_name': 'New', 'ifc_description': 'Changed'}]
    assets = [{'id': 'asset', 'name': 'New asset', 'serial': 'NEW', 'is_active': True}]
    row = build_reports([mapping], ifc, assets, [])['confirmed'][1][0]
    assert (row['IFC Element Name'], row['IFC Description'], row['itemit Asset Name'], row['itemit Serial Number'], row['Mapping Display Name']) == ('Old', 'Original', 'Old asset', 'OLD', 'Custom')
    mapping['verified_snapshots'] = {'ifc': ifc[0], 'itemit': assets[0]}
    row = build_reports([mapping], ifc, assets, [])['confirmed'][1][0]
    assert (row['IFC Element Name'], row['IFC Description'], row['itemit Serial Number']) == ('New', 'Changed', 'NEW')
