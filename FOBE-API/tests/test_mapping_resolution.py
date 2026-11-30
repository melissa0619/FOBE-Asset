import pytest
from fastapi.testclient import TestClient
import main as api
from mapping_change_detection import source_revision


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setenv('FOBE_MANUAL_RESOLUTION_ENABLED', 'true')
    monkeypatch.setenv('FOBE_VERIFICATION_TOKEN', 'test-secret')
    original = {'ifc': {'ifc_name': 'Desk', 'ifc_type': 'IFCFURNISHINGELEMENT'}, 'itemit': None}
    available = {'ifc': True, 'itemit': True}
    row = {'model_key': 'black', 'ifc_global_id': 'gid', 'itemit_item_id': 'old', 'mapping_status': 'CONFIRMED', 'verification_status': 'ITEMIT_DELETED', 'display_name': '  Custom:name  ', 'display_name_source': 'CUSTOM', 'mapping_lifecycle_id': 'life'}
    class Store:
        calls = []
        def get_resolution(self, op, fingerprint): return None
        def get(self, model, guid): return row.copy()
        def resolve_mapping(self, **kwargs): self.calls.append(kwargs); return {'resolution': 'REMAP' if kwargs['replacement'] else 'UNLINK'}
    store = Store()
    monkeypatch.setattr(api, 'mapping_store', lambda: store)
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: None)
    def snapshots(model, guid, item, bundle):
        if item == 'new': return ({'ifc': original['ifc'], 'itemit': {'id': 'new', 'name': 'New asset'}}, available)
        return original.copy(), available.copy()
    monkeypatch.setattr(api, 'source_snapshots', snapshots)
    payload = {'model_key': 'black', 'ifc_global_id': 'gid', 'source_revision': source_revision({'latest': original, 'available': available}), 'expected_version': 1, 'expected_lifecycle': 'life', 'reason': 'Deleted', 'operation_id': 'operation-123'}
    return TestClient(api.app), store, payload, row


def test_resolution_requires_feature_flags(fixture, monkeypatch):
    client, store, payload, row = fixture
    monkeypatch.setenv('FOBE_MANUAL_RESOLUTION_ENABLED', 'false')
    assert client.post('/mappings/unlink', json=payload).status_code == 403
    assert not store.calls


def test_unlink_revalidates_and_requires_reason(fixture):
    client, store, payload, row = fixture; headers = {'X-Verification-Token': 'test-secret'}
    assert client.post('/mappings/unlink', json={**payload, 'reason': '  '}, headers=headers).status_code == 400
    assert client.post('/mappings/unlink', json=payload, headers=headers).json()['resolution'] == 'UNLINK'
    assert len(store.calls) == 1 and store.calls[0]['expected_lifecycle'] == 'life'


def test_remap_requires_explicit_custom_name_choice(fixture):
    client, store, payload, row = fixture; headers = {'X-Verification-Token': 'test-secret'}
    request = {**payload, 'replacement_itemit_item_id': 'new'}
    assert client.post('/mappings/remap', json=request, headers=headers).status_code == 422
    response = client.post('/mappings/remap', json={**request, 'display_name_policy': 'retain'}, headers=headers)
    assert response.status_code == 200
    assert store.calls[0]['replacement']['display_name'] == '  Custom:name  '
    assert store.calls[0]['replacement']['verified_snapshots']['itemit']['id'] == 'new'


def test_unavailable_sources_allow_unlink_but_not_remap(fixture, monkeypatch):
    client, store, payload, row = fixture; headers = {'X-Verification-Token': 'test-secret'}
    monkeypatch.setattr(api, 'source_snapshots', lambda *args: ({'ifc': None, 'itemit': None}, {'ifc': False, 'itemit': True}))
    assert client.post('/mappings/remap', json=payload, headers=headers).status_code == 503
    assert client.post('/mappings/unlink', json=payload, headers=headers).status_code == 200


def test_baseline_endpoint_revalidates_current_sources_and_passes_concurrency(fixture, monkeypatch):
    client, store, payload, row = fixture
    row.update(verification_status='BASELINE_REQUIRED', verified_snapshots=None, verification_version=3)
    latest = {'ifc': {'name': 'Desk'}, 'itemit': {'name': 'Asset'}}
    available = {'ifc': True, 'itemit': True}
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: {'revision': 'fixture'})
    monkeypatch.setattr(api, 'source_snapshots', lambda *args: (latest, available))
    calls = []
    store.verify_sources = lambda *args, **kwargs: calls.append((args, kwargs)) or {'verification_status': 'VERIFIED'}
    body = {'model_key': 'black', 'ifc_global_id': 'gid', 'source_revision': source_revision({'latest': latest, 'available': available}), 'expected_version': 3, 'expected_lifecycle': 'life'}
    assert client.post('/mappings/establish-baseline', json=body).status_code == 200
    assert calls[0][1]['initial_sources'] == latest and calls[0][1]['expected_version'] == 3
    monkeypatch.setattr(api, 'source_snapshots', lambda *args: (latest, {'ifc': False, 'itemit': True}))
    assert client.post('/mappings/establish-baseline', json=body).status_code == 503
    assert len(calls) == 1
