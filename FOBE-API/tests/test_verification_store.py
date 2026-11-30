"""Isolated Firestore transaction doubles; no network or emulator is used."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import pytest
from firebase_admin import firestore
from firestore_mapping_store import FirestoreMappingStore, MappingStoreUnavailable, StaleVerification
from mapping_change_detection import source_revision


class Snapshot:
    exists = True
    def __init__(self, data): self.data = deepcopy(data)
    def to_dict(self): return deepcopy(self.data)


class StoreClient:
    def __init__(self, data): self.data, self.lock, self.fail = deepcopy(data), Lock(), False
    def collection(self, name): return self
    def document(self, name): return self
    def get(self, ref=None): return Snapshot(self.data)
    def transaction(self): return self
    def update(self, ref, changes):
        if self.fail: raise RuntimeError('simulated write failure')
        self.data.update(deepcopy(changes))


@pytest.fixture
def store(monkeypatch):
    def transactional(fn):
        def run(transaction):
            with transaction.lock: return fn(transaction)
        return run
    monkeypatch.setattr(firestore, 'transactional', transactional)
    client = StoreClient({'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'i', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Custom', 'display_name_source': 'CUSTOM'})
    return FirestoreMappingStore(client), client


def test_baseline_pending_and_verification_survive_reads(store):
    mapping, client = store
    latest = {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}
    available = {'ifc': True, 'itemit': True}
    row = mapping.check_verification('black', 'g', latest, available, 0)
    assert row['verification_status'] == 'BASELINE_REQUIRED'
    revision = row['source_revision']
    verified = mapping.verify_sources('black', 'g', revision, revision, 'tester')
    assert verified['verified_snapshots'] == latest
    assert verified['verification_history'][0]['action'] == 'BASELINE_VERIFIED'
    changed = {'ifc': {'name': 'A'}, 'itemit': {'name': 'Changed'}}
    row = mapping.check_verification('black', 'g', changed, available, 2)
    assert row['verification_status'] == 'PENDING_VERIFICATION'
    assert mapping.get('black', 'g')['verified_snapshots'] == latest
    first_detected_at = row['detected_at']
    row = mapping.check_verification('black', 'g', changed, available, 3)
    assert row['detected_at'] == first_detected_at
    assert row['display_name'] == 'Custom' and row['itemit_item_id'] == 'i'
    assert len(row['detected_changes']) == 1
    assert row['source_revision'] == source_revision({'latest': changed, 'available': available})
    row = mapping.verify_sources('black', 'g', row['source_revision'], row['source_revision'], 'tester')
    assert row['verified_snapshots'] == changed and len(row['verification_history']) == 2


def test_concurrent_checks_and_verifications_reject_stale_operations(store):
    mapping, client = store
    latest = {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}
    available = {'ifc': True, 'itemit': True}
    def check():
        try: return mapping.check_verification('black', 'g', latest, available, 0)
        except StaleVerification: return None
    with ThreadPoolExecutor(max_workers=2) as executor: results = list(executor.map(lambda _: check(), range(2)))
    assert sum(row is not None for row in results) == 1
    revision = client.data['source_revision']
    with pytest.raises(StaleVerification): mapping.verify_sources('black', 'g', revision, 'different', 'tester')
    def verify():
        try: return mapping.verify_sources('black', 'g', revision, revision, 'tester')
        except StaleVerification: return None
    with ThreadPoolExecutor(max_workers=2) as executor: results = list(executor.map(lambda _: verify(), range(2)))
    assert sum(row is not None for row in results) == 1
    assert len(client.data['verification_history']) == 1
    with pytest.raises(StaleVerification): mapping.check_verification('black', 'g', latest, available, 1)


def test_write_failure_does_not_update_record(store):
    mapping, client = store
    original = deepcopy(client.data)
    client.fail = True
    with pytest.raises(MappingStoreUnavailable): mapping.check_verification('black', 'g', {'ifc': {}, 'itemit': {}}, {'ifc': True, 'itemit': True}, 0)
    assert client.data == original


def test_restored_source_remains_marked_until_manual_verification(store):
    mapping, client = store
    baseline = {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}
    client.data.update({'verified_snapshots': baseline, 'verification_status': 'IFC_DELETED', 'review_status': 'IFC_DELETED'})
    row = mapping.check_verification('black', 'g', baseline, {'ifc': True, 'itemit': True}, 0)
    assert row['verification_status'] == 'PENDING_VERIFICATION' and row['restored_sources'] == ['ifc']
    row = mapping.check_verification('black', 'g', baseline, {'ifc': True, 'itemit': True}, 1)
    assert row['restored_sources'] == ['ifc']
    row = mapping.verify_sources('black', 'g', row['source_revision'], row['source_revision'], 'tester')
    assert row['restored_sources'] == []
