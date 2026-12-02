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
    assert store.current(set(), set())[0]['changed_fields']['current_location'] == {'previous': 'A', 'latest': 'B'}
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


def test_failed_partial_write_recovers_from_later_completed_observation(tmp_path):
    source = tmp_path / 'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);
          INSERT INTO sync_runs VALUES ('01','SUCCESS','02');''')
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('01','a',?)", (json.dumps({'name':'old'}),))
    store = UnmappedChangeStore(tmp_path / 'monitor.db', source)
    store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('03','SUCCESS',NULL)")
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, '04','03')", (json.dumps({'name':'old'}),json.dumps({'name':'new'})))
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('05','SUCCESS','06')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('05','a',?)", (json.dumps({'name':'new'}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(), set())[0]['changed_fields']['name'] == {'previous':'old','latest':'new'}
    assert store.process_itemit_events(set()) == 0
    assert len(store.history()) == 1


def test_ifc_first_observation_after_unmapping_is_baseline(tmp_path):
    store = UnmappedChangeStore(tmp_path/'monitor.db',tmp_path/'source.db')
    def bundle(revision, name):
        return {'revision':revision,'models':{'black':[{'ifc_global_id':'g','ifc_name':name}]}}
    store.process_ifc(bundle('one','before'),set())
    store.reconcile_archives([{'resolved_at':'2000-01-01T00:00:00+00:00','original_mapping':{'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_lifecycle_id':'life'}}])
    assert store.process_ifc(bundle('two','ambiguous'),set()) == 0
    assert store.current(set(),set()) == []
    assert len(store.history()) == 1
    assert store.process_ifc(bundle('three','after'),set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['ifc_name'] == {'previous':'ambiguous','latest':'after'}


def test_recovery_consolidates_failed_and_later_successful_events(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source)
    store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('00','SUCCESS','00')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('00','a',?)", (json.dumps({'name':'A','serial':'1'}),))
        conn.execute("INSERT INTO sync_runs VALUES ('01','SUCCESS',NULL)")
        conn.execute("INSERT INTO sync_runs VALUES ('03','SUCCESS','04')")
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, '02','01')", (json.dumps({'name':'A'}),json.dumps({'name':'B'})))
        conn.execute("INSERT INTO change_events VALUES (2,'ITEM_UPDATED','a',?,?, '04','03')", (json.dumps({'name':'B','serial':'1'}),json.dumps({'name':'C','serial':'2'})))
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'name':'C','serial':'2'}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields'] == {'name':{'previous':'A','latest':'C'},'serial':{'previous':'1','latest':'2'}}
    assert len(store.history()) == 2
    assert store.process_itemit_events(set()) == 0


def test_itemit_unmapping_uses_first_completed_observation_as_boundary(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source)
    store.process_itemit_events(set())
    store.reconcile_archives([{'resolved_at':'02','original_mapping':{'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_lifecycle_id':'life'}}])
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('03','SUCCESS','04')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'name':'ambiguous'}),))
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, '04','03')", (json.dumps({'name':'before'}),json.dumps({'name':'ambiguous'})))
    assert store.process_itemit_events(set()) == 0
    assert store.current(set(),set()) == [] and len(store.history()) == 1
    store=UnmappedChangeStore(store.path,source)
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('05','SUCCESS','06')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('05','a',?)", (json.dumps({'name':'after'}),))
        conn.execute("INSERT INTO change_events VALUES (2,'ITEM_UPDATED','a',?,?, '06','05')", (json.dumps({'name':'ambiguous'}),json.dumps({'name':'after'})))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'ambiguous','latest':'after'}


def test_multiple_failed_runs_recover_to_final_success(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('00','SUCCESS','00')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('00','a',?)", (json.dumps({'name':'A'}),))
        conn.executemany('INSERT INTO sync_runs VALUES (?,?,?)', [('01','SUCCESS',None),('02','SUCCESS',None),('03','SUCCESS','04')])
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, '01','01')", (json.dumps({'name':'A'}),json.dumps({'name':'B'})))
        conn.execute("INSERT INTO change_events VALUES (2,'ITEM_UPDATED','a',?,?, '02','02')", (json.dumps({'name':'B'}),json.dumps({'name':'C'})))
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'name':'C'}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'A','latest':'C'}
    assert store.process_itemit_events(set()) == 0


def test_incomplete_collection_observation_does_not_discard_failed_change(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    before=[{'id':'a','name':'A'}]; after=[{'id':'b','name':'B'}]
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('00','SUCCESS','00')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('00','a',?)", (json.dumps({'collection_memberships':before}),))
        conn.executemany('INSERT INTO sync_runs VALUES (?,?,?)', [('01','SUCCESS',None),('02','SUCCESS','done')])
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_COLLECTIONS_CHANGED','a',?,?, '01','01')", (json.dumps(before),json.dumps(after)))
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('02','a',?)", (json.dumps({'name':'Chair'}),))
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('03','SUCCESS','done')")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'collection_memberships':after}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['collections'] == {'previous':'A','latest':'B'}


@pytest.mark.parametrize('unknown_run', [None, 'missing-run'])
def test_unknown_run_recovers_from_completed_checkpoints(tmp_path, unknown_run):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);
          CREATE TABLE completed_itemit_checkpoints (sync_started_at TEXT,max_event_id INTEGER);
          INSERT INTO sync_runs VALUES ('before','SUCCESS','done');
          INSERT INTO completed_itemit_checkpoints VALUES ('before',0);''')
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('before','a',?)", (json.dumps({'name':'A'}),))
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, 't',?)", (json.dumps({'name':'untrusted'}),json.dumps({'name':'ignored'}),unknown_run))
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('after','SUCCESS','done')")
        conn.execute("INSERT INTO completed_itemit_checkpoints VALUES ('after',1)")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('after','a',?)", (json.dumps({'name':'C'}),))
    store=UnmappedChangeStore(store.path,source)
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'A','latest':'C'}
    assert store.process_itemit_events(set()) == 0


def test_unknown_run_without_prior_checkpoint_establishes_baseline(tmp_path, caplog):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);
          CREATE TABLE completed_itemit_checkpoints (sync_started_at TEXT,max_event_id INTEGER);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a','{}','{}','t',NULL)")
        conn.execute("INSERT INTO sync_runs VALUES ('after','SUCCESS','done')")
        conn.execute("INSERT INTO completed_itemit_checkpoints VALUES ('after',1)")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('after','a',?)", (json.dumps({'name':'A'}),))
    assert store.process_itemit_events(set()) == 0
    assert store.current(set(),set()) == []
    assert 'establishing a fresh baseline' in caplog.text


def test_unknown_run_waits_while_lock_ownership_is_uncertain(tmp_path, caplog):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);
          CREATE TABLE completed_itemit_checkpoints (sync_started_at TEXT,max_event_id INTEGER);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a','{}','{}','t',NULL)")
        conn.execute("INSERT INTO sync_runs VALUES ('after','SUCCESS','done')")
        conn.execute("INSERT INTO completed_itemit_checkpoints VALUES ('after',1)")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('after','a',?)", (json.dumps({'name':'A'}),))
    lock=tmp_path/'asset_sync.lock'; lock.write_text('{}')
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT value FROM monitor_metadata WHERE key='itemit_event_cursor'").fetchone()[0] == '0'
    assert 'waiting for an active or uncertain synchronization lock' in caplog.text
    lock.unlink()
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT value FROM monitor_metadata WHERE key='itemit_event_cursor'").fetchone()[0] == '1'


def test_excluded_recovery_across_unmapping_does_not_suppress_later_changes(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    store.reconcile_archives([{'resolved_at':'02','original_mapping':{'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_lifecycle_id':'life'}}])
    with sqlite3.connect(source) as conn:
        conn.executemany('INSERT INTO sync_runs VALUES (?,?,?)',[('01','SUCCESS',None),('03','SUCCESS','04')])
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a',?,?, '01','01')", (json.dumps({'name':'old'}),json.dumps({'name':'ambiguous'})))
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'name':'baseline'}),))
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('05','SUCCESS','06')")
        conn.execute("INSERT INTO change_events VALUES (2,'ITEM_UPDATED','a',?,?, '06','05')", (json.dumps({'name':'baseline'}),json.dumps({'name':'later'})))
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('05','a',?)", (json.dumps({'name':'later'}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'baseline','latest':'later'}


def test_existing_monitor_schema_upgrades_idempotently_and_preserves_history(tmp_path):
    path=tmp_path/'monitor.db'
    with sqlite3.connect(path) as conn:
        conn.executescript('''CREATE TABLE monitor_metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL);
          INSERT INTO monitor_metadata VALUES ('ifc_composite_identity_v1','done');
          CREATE TABLE informational_history (id INTEGER PRIMARY KEY AUTOINCREMENT,source_category TEXT NOT NULL,source_identity TEXT NOT NULL,model_key TEXT,source_name TEXT,previous_json TEXT NOT NULL,latest_json TEXT NOT NULL,changed_fields_json TEXT NOT NULL,detected_at TEXT NOT NULL,generation TEXT NOT NULL,source_revision TEXT,event_id INTEGER,UNIQUE(source_category,source_identity,generation));
          CREATE TABLE informational_current (source_category TEXT NOT NULL,source_identity TEXT NOT NULL,history_id INTEGER NOT NULL,model_key TEXT,source_name TEXT,source_revision TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(source_category,source_identity));
          INSERT INTO informational_history VALUES (1,'itemit','a',NULL,'Asset','{}','{}','{"name":{"previous":"A","latest":"B"}}','t','g',NULL,NULL);
          INSERT INTO informational_current VALUES ('itemit','a',1,NULL,'Asset',NULL,'t');''')
    store=UnmappedChangeStore(path,tmp_path/'source.db')
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'A','latest':'B'}
    assert store.current(set(),set())[0]['source_identity'] == 'a'
    assert len(store.history()) == 1
    with sqlite3.connect(path) as conn:
        assert 'current_changes_json' in {row[1] for row in conn.execute('PRAGMA table_info(informational_current)')}
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name='lifecycle_observation'").fetchone()[0] == 1


def test_unknown_recovery_after_unmapping_baseline_detects_later_difference(tmp_path):
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE completed_itemit_observations (sync_started_at TEXT,item_id TEXT,snapshot_json TEXT);
          CREATE TABLE completed_itemit_checkpoints (sync_started_at TEXT,max_event_id INTEGER);''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source); store.process_itemit_events(set())
    store.reconcile_archives([{'resolved_at':'02','original_mapping':{'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_lifecycle_id':'life'}}])
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO sync_runs VALUES ('03','SUCCESS','04')")
        conn.execute("INSERT INTO completed_itemit_checkpoints VALUES ('03',0)")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('03','a',?)", (json.dumps({'name':'baseline'}),))
    store.process_itemit_events(set())
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO change_events VALUES (1,'ITEM_UPDATED','a','{}','{}','t',NULL)")
        conn.execute("INSERT INTO sync_runs VALUES ('05','SUCCESS','06')")
        conn.execute("INSERT INTO completed_itemit_checkpoints VALUES ('05',1)")
        conn.execute("INSERT INTO completed_itemit_observations VALUES ('05','a',?)", (json.dumps({'name':'later'}),))
    assert store.process_itemit_events(set()) == 1
    assert store.current(set(),set())[0]['changed_fields']['name'] == {'previous':'baseline','latest':'later'}
