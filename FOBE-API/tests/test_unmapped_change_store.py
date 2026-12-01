import json
import sqlite3
import pytest
from concurrent.futures import ThreadPoolExecutor

from unmapped_change_store import UnmappedChangeStore


def test_fresh_monitor_does_not_replay_inventory_or_old_completed_events(tmp_path):
    source = tmp_path / 'source.db'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE change_events (id INTEGER PRIMARY KEY, event_type TEXT, entity_id TEXT, previous_value TEXT, new_value TEXT, detected_at TEXT, sync_started_at TEXT)')
        conn.execute('CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT)')
        conn.execute("INSERT INTO sync_runs VALUES ('old', 'SUCCESS', 'completed')")
        conn.execute("INSERT INTO change_events VALUES (1, 'ITEM_UPDATED', 'a', '{\"name\":\"old\"}', '{\"name\":\"new\"}', 't', 'old')")
    store = UnmappedChangeStore(tmp_path / 'fresh-monitor.db', source)
    bundle = {'revision': 'r1', 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': 'Existing'}]}}
    assert store.process_ifc(bundle, set()) == 0
    assert store.process_itemit_events(set()) == 0
    assert store.process_ifc(bundle, set()) == 0
    assert store.process_itemit_events(set()) == 0
    assert store.current(set(), set()) == []
    with sqlite3.connect(store.path) as conn:
        assert conn.execute('SELECT count(*) FROM lifecycle_reconciliation').fetchone()[0] == 0
        assert conn.execute("SELECT value FROM monitor_metadata WHERE key='itemit_event_cursor'").fetchone()[0] == '1'
    with sqlite3.connect(source) as conn:
        assert conn.execute('SELECT count(*) FROM change_events').fetchone()[0] == 1


def test_event_cutoff_location_and_retry(tmp_path):
    source = tmp_path / 'source.db'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE change_events (id INTEGER PRIMARY KEY, event_type TEXT, entity_id TEXT, previous_value TEXT, new_value TEXT, detected_at TEXT, sync_started_at TEXT)')
        conn.execute('CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT)')
        conn.execute("INSERT INTO sync_runs VALUES ('run', 'SUCCESS', 'completed')")
        conn.execute('INSERT INTO change_events VALUES (1, ?, ?, ?, ?, ?, ?)', ('ITEM_UPDATED', 'asset', json.dumps({'name': 'old'}), json.dumps({'name': 'new'}), 't', 'run'))
    store = UnmappedChangeStore(tmp_path / 'monitor.db', source)
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute('INSERT INTO change_events VALUES (2, ?, ?, ?, ?, ?, ?)', ('ITEM_LOCATION_CHANGED', 'asset', json.dumps('A'), json.dumps('B'), 't', 'run'))
    assert store.process_itemit_events(set()) == 1
    assert store.process_itemit_events(set()) == 0
    assert store.current(set(), set())[0]['changed_fields']['location'] == {'previous': 'A', 'latest': 'B'}
    assert len(store.history()) == 1


def test_ifc_initial_baseline_and_deleted_current(tmp_path):
    store = UnmappedChangeStore(tmp_path / 'monitor.db', tmp_path / 'source.db')
    def bundle(revision, rows): return {'revision': revision, 'models': {'black': rows}}
    original = {'ifc_global_id': 'g', 'ifc_name': 'Old'}
    changed = {'ifc_global_id': 'g', 'ifc_name': 'New'}
    assert store.process_ifc(bundle('one', [original]), set()) == 0
    assert store.process_ifc(bundle('two', [changed]), set()) == 1
    assert len(store.current(set(), set())) == 1
    assert store.process_ifc(bundle('three', []), set()) == 0
    assert store.current(set(), set()) == []
    assert len(store.history()) == 1


def test_same_guid_in_different_models_remains_distinct(tmp_path):
    store = UnmappedChangeStore(tmp_path / 'monitor.db', tmp_path / 'source.db')
    def bundle(revision, name):
        return {'revision': revision, 'models': {key: [{'ifc_global_id': 'same', 'ifc_name': name}] for key in ('black', 'white')}}
    assert store.process_ifc(bundle('one', 'old'), set()) == 0
    assert store.process_ifc(bundle('two', 'new'), set()) == 2
    assert {row['model_key'] for row in store.current(set(), set())} == {'black', 'white'}
    store.suppress_current(model_key='black', ifc_global_id='same', itemit_item_id='asset')
    assert [row['model_key'] for row in store.current(set(), set())] == ['white']
    assert len(store.history()) == 2


def test_incomplete_sync_waits_and_retry_is_atomic(tmp_path):
    source = tmp_path / 'source.db'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE change_events (id INTEGER PRIMARY KEY, event_type TEXT, entity_id TEXT, previous_value TEXT, new_value TEXT, detected_at TEXT, sync_started_at TEXT)')
        conn.execute('CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT)')
    store = UnmappedChangeStore(tmp_path / 'monitor.db', source)
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('run', 'SUCCESS', NULL)")
        conn.execute("INSERT INTO change_events VALUES (1, 'ITEM_UPDATED', 'a', '{bad', '{}', 't', 'run')")
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("UPDATE sync_runs SET process_completed_at='finished'")
    with pytest.raises(ValueError): store.process_itemit_events(set())
    assert store.history() == []
    with sqlite3.connect(source) as conn:
        conn.execute('UPDATE change_events SET previous_value=?, new_value=? WHERE id=1', (json.dumps({'serial': 'old'}), json.dumps({'serial': 'new'})))
    assert store.process_itemit_events(set()) == 1
    assert store.process_itemit_events(set()) == 0
    assert len(store.history()) == 1


def test_archive_reconciliation_is_idempotent_and_retains_history(tmp_path):
    store = UnmappedChangeStore(tmp_path / 'monitor.db', tmp_path / 'source.db')
    def bundle(revision, name): return {'revision': revision, 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': name}]}}
    store.process_ifc(bundle('one', 'old'), set())
    store.process_ifc(bundle('two', 'new'), set())
    archive = {'resolved_at': '9999-01-01T00:00:00+00:00', 'original_mapping': {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'a', 'mapping_lifecycle_id': 'life'}}
    store.reconcile_archives([archive])
    store.reconcile_archives([archive])
    assert store.current(set(), set()) == []
    assert len(store.history()) == 1
    assert store.process_ifc(bundle('three', 'changed while mapped'), set()) == 0


def test_concurrent_archive_replay_is_idempotent(tmp_path):
    store = UnmappedChangeStore(tmp_path / 'monitor.db', tmp_path / 'source.db')
    store.process_ifc({'revision': 'r1', 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': 'before'}]}}, set())
    store.process_ifc({'revision': 'r2', 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': 'after'}]}}, set())
    archive = {'resolved_at': '9999-01-01T00:00:00+00:00', 'original_mapping': {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'a', 'mapping_lifecycle_id': 'life'}}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: store.reconcile_archives([archive]), range(8)))
    assert store.current(set(), set()) == []
    assert len(store.history()) == 1


def test_legacy_archive_uses_persistent_archive_identity(tmp_path):
    store = UnmappedChangeStore(tmp_path / 'monitor.db', tmp_path / 'source.db')
    store.process_ifc({'revision': 'r1', 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': 'before'}]}}, set())
    store.process_ifc({'revision': 'r2', 'models': {'black': [{'ifc_global_id': 'g', 'ifc_name': 'after'}]}}, set())
    archive = {'history_id': 'legacy-archive', 'resolved_at': '9999-01-01T00:00:00+00:00', 'original_mapping': {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'a'}}
    store.reconcile_archives([archive])
    assert store.current(set(), set()) == []
    assert len(store.history()) == 1
