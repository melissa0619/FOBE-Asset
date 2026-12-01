import pytest
from fastapi import HTTPException
from room_resolution import resolve_room, room_compatibility
from main import require_same_room

@pytest.mark.parametrize('location,room', [
 ('Black Box, D108C, BIM Centre', 'black'), ('BIM Centre, D108C, Black Box', 'black'),
 ('BIM Centre, D108G, White Box', 'white'), ('White Box, D108G, BIM Centre Room', 'white'),
 ('Research Room, D108B, BIM Centre', 'research'), ('BIM Centre, D108B, Research Room', 'research'),
 ('BIM Centre, D108, Foyer', 'foyer'), ('D108C', None), ('D108', None),
 ('Black Box, D108G', None), ('Black Box extended', None), ('', None), (None, None)])
def test_resolve_room(location, room):
    assert resolve_room(location) == room

def test_same_room_required():
    require_same_room('black', {'current_location': 'D108C, Black Box'})
    for location in ('D108G', None, 'D108C, D108G'):
        with pytest.raises(HTTPException): require_same_room('black', {'current_location': location})
    assert room_compatibility('foyer', 'Black Box, D108C') == 'mismatch'

def test_verification_rejects_unknown_and_mismatched_room(monkeypatch):
    import main as api
    from fastapi.testclient import TestClient
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    calls = []
    class Store:
        def get(self, *args): return {'itemit_item_id': 'asset'}
        def verify_sources(self, *args, **kwargs): calls.append(args)
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: None)
    for location in (None, 'D108G', 'D108C, D108G'):
        monkeypatch.setattr(api, 'source_snapshots', lambda *args: ({'ifc': {}, 'itemit': {'current_location': location}}, {'ifc': True, 'itemit': True}))
        response = TestClient(api.app).post('/mappings/verify', json={'model_key': 'black', 'ifc_global_id': 'g', 'source_revision': 'a' * 64})
        assert response.status_code == 422
    assert not calls

def test_registry_validation_and_extensibility(tmp_path):
    import json
    from room_resolution import load_registry, resolve_location, RoomRegistryError
    path = tmp_path / 'rooms.json'
    with pytest.raises(RoomRegistryError): load_registry(path)
    path.write_text('{bad', encoding='utf8')
    with pytest.raises(RoomRegistryError): load_registry(path)
    room = {'modelKey': 'meeting', 'displayName': 'Meeting Room', 'roomCode': 'D109', 'locationAliases': ['Meeting Room']}
    path.write_text(json.dumps({'rooms': [room]}), encoding='utf8')
    assert resolve_location(' meeting ROOM , d109 ', load_registry(path)) == {'status': 'resolved', 'modelKey': 'meeting'}
    for entries in ([room, room], [room, {**room, 'modelKey': 'other'}], [{**room, 'roomCode': ''}], [{**room, 'modelKey': 'building'}]):
        path.write_text(json.dumps({'rooms': entries}), encoding='utf8')
        with pytest.raises(RoomRegistryError): load_registry(path)

def test_resolution_outcomes():
    from room_resolution import resolve_location
    assert resolve_location(None)['status'] == 'missing'
    assert resolve_location('D108C')['status'] == 'unrecognized'
    assert resolve_location('D108C, Black Box, D108G')['status'] == 'ambiguous'
    assert resolve_location('D108C, Black Box, White Box')['status'] == 'ambiguous'

def test_rooms_endpoint_and_invalid_registry(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import main as api
    import room_resolution
    assert TestClient(api.app).get('/rooms').status_code == 200
    missing = tmp_path / 'missing.json'
    monkeypatch.setattr(api, 'load_registry', lambda: room_resolution.load_registry(missing))
    response = TestClient(api.app).get('/rooms')
    assert response.status_code == 503

def test_existing_verified_mismatch_is_reported_without_changing_mapping(monkeypatch, tmp_path):
    import sqlite3
    import main as api
    from fastapi.testclient import TestClient
    path = tmp_path / 'inventory.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE items (id TEXT, is_active INTEGER)')
        conn.execute('CREATE TABLE item_locations (item_id TEXT, location TEXT)')
        conn.execute("INSERT INTO items VALUES ('asset', 1)")
        conn.execute("INSERT INTO item_locations VALUES ('asset', 'White Box, D108G')")
    row = {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'asset', 'verification_status': 'VERIFIED'}
    class Store:
        def list(self): return [row]
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setattr(api, 'DATABASE_PATH', path)
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    response = TestClient(api.app).get('/mappings/pending-verification')
    assert response.status_code == 200
    assert response.json()[0]['room_issue'] == 'mismatch'
    assert row['verification_status'] == 'VERIFIED'
