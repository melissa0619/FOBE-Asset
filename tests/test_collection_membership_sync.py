import sqlite3
import pytest
from handlers.collection_membership_sync import reconcile


def database():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""CREATE TABLE items (id TEXT PRIMARY KEY); CREATE TABLE collections (id TEXT PRIMARY KEY);
        INSERT INTO items VALUES ('i1'), ('i2'), ('i3'); INSERT INTO collections VALUES ('c1'), ('c2');""")
    return conn


def records():
    return [{"item_id": "i1", "status": "COMPLETE", "memberships": ["c1", "c2"]},
            {"item_id": "i2", "status": "EMPTY", "memberships": []}]


def test_dry_run_and_idempotent_apply():
    conn = database()
    assert reconcile(conn, records(), dry_run=True)["added"] == 2
    assert reconcile(conn, records(), dry_run=False)["added"] == 2
    assert reconcile(conn, records(), dry_run=False)["added"] == 0


def test_unknown_items_preserve_existing_memberships():
    conn = database()
    reconcile(conn, [{"item_id": "i3", "status": "COMPLETE", "memberships": ["c1"]}], dry_run=False)
    summary = reconcile(conn, [{"item_id": "i3", "status": "UNKNOWN", "memberships": []}], dry_run=False)
    assert summary["removed"] == 0
    assert conn.execute("SELECT source FROM item_collections").fetchone()[0] == "itemit_api"


def test_partial_memberships_only_add_observed_links_without_removing_existing_links():
    conn = database()
    reconcile(conn, [{"item_id": "i1", "status": "COMPLETE", "memberships": ["c1", "c2"]}], dry_run=False)
    summary = reconcile(conn, [{"item_id": "i1", "status": "PARTIAL", "memberships": ["c1"]}], dry_run=False)
    assert summary["added"] == 0
    assert summary["removed"] == 0
    assert summary["partial_items"] == 1
    assert conn.execute("SELECT item_id, collection_id FROM item_collections ORDER BY collection_id").fetchall() == [
        ("i1", "c1"), ("i1", "c2")
    ]


def test_new_collection_reference_is_validated():
    conn = database()
    with pytest.raises(ValueError):
        reconcile(conn, [{"item_id": "i1", "status": "COMPLETE", "memberships": ["nope"]}], dry_run=False)


def test_rollback_leaves_relationships_untouched():
    conn = database()
    reconcile(conn, [{"item_id": "i1", "status": "COMPLETE", "memberships": ["c1"]}], dry_run=False)
    conn.execute("""CREATE TRIGGER reject_audit BEFORE INSERT ON item_collection_audit
                    BEGIN SELECT RAISE(ABORT, 'no audit'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        reconcile(conn, [{"item_id": "i1", "status": "EMPTY", "memberships": []}], dry_run=False)
    assert conn.execute("SELECT item_id, collection_id FROM item_collections").fetchall() == [("i1", "c1")]

def test_completed_collection_baseline_events_and_incomplete_retrieval():
    import json
    conn = sqlite3.connect(':memory:')
    conn.executescript('''CREATE TABLE items (id TEXT PRIMARY KEY); CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT);
      CREATE TABLE change_events (id INTEGER PRIMARY KEY, event_type TEXT, item_id TEXT, previous_value TEXT, new_value TEXT, detected_at TEXT, entity_type TEXT, entity_id TEXT, sync_started_at TEXT);
      CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT);
      INSERT INTO items VALUES ('i'); INSERT INTO collections VALUES ('a','Furniture'),('b','IT');''')
    complete=lambda ids:[{'item_id':'i','status':'COMPLETE' if ids else 'EMPTY','memberships':ids}]
    reconcile(conn,complete(['a']),dry_run=False,run_started_at='run1')
    conn.execute("INSERT INTO sync_runs VALUES ('run1','SUCCESS','done')"); conn.commit()
    assert conn.execute('SELECT COUNT(*) FROM change_events').fetchone()[0] == 0
    reconcile(conn,[{'item_id':'i','status':'INCOMPLETE','memberships':[]}],dry_run=False,run_started_at='run2')
    assert conn.execute('SELECT COUNT(*) FROM change_events').fetchone()[0] == 0
    reconcile(conn,complete(['b']),dry_run=False,run_started_at='run3')
    event=conn.execute('SELECT previous_value,new_value,sync_started_at FROM change_events').fetchone()
    assert json.loads(event[0]) == [{'id':'a','name':'Furniture'}]
    assert json.loads(event[1]) == [{'id':'b','name':'IT'}] and event[2]=='run3'
    conn.execute("INSERT INTO sync_runs VALUES ('run3','SUCCESS','done')"); conn.commit()
    conn.execute("UPDATE collections SET name='Technology' WHERE id='b'"); conn.commit()
    reconcile(conn,complete(['b']),dry_run=False,run_started_at='run4')
    assert conn.execute('SELECT COUNT(*) FROM change_events').fetchone()[0] == 2


def test_failed_run_does_not_advance_collection_baseline():
    import json
    conn = sqlite3.connect(':memory:')
    conn.executescript('''CREATE TABLE items (id TEXT PRIMARY KEY); CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT);
      CREATE TABLE change_events (id INTEGER PRIMARY KEY, event_type TEXT, item_id TEXT, previous_value TEXT, new_value TEXT, detected_at TEXT, entity_type TEXT, entity_id TEXT, sync_started_at TEXT);
      CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT);
      INSERT INTO items VALUES ('i'); INSERT INTO collections VALUES ('a','Furniture'),('b','IT');''')
    def records(value):
        return [{'item_id':'i','status':'COMPLETE','memberships':[value]}]
    reconcile(conn, records('a'), dry_run=False, run_started_at='first')
    conn.execute("INSERT INTO sync_runs VALUES ('first','SUCCESS','done')"); conn.commit()
    reconcile(conn, records('b'), dry_run=False, run_started_at='failed')
    conn.execute("INSERT INTO sync_runs VALUES ('failed','FAILED','done')"); conn.commit()
    reconcile(conn, records('b'), dry_run=False, run_started_at='retry')
    event = conn.execute("SELECT previous_value,new_value FROM change_events WHERE sync_started_at='retry'").fetchone()
    assert json.loads(event[0])[0]['id'] == 'a'
    assert json.loads(event[1])[0]['id'] == 'b'


def test_completion_marker_atomically_captures_trusted_observation(tmp_path):
    import json
    from storage.database import mark_sync_process_completed
    db = tmp_path / 'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('''CREATE TABLE sync_runs (started_at TEXT, status TEXT, process_completed_at TEXT);
          CREATE TABLE items (id TEXT, raw_json TEXT, is_active INTEGER);
          CREATE TABLE item_locations (item_id TEXT, location TEXT);
          CREATE TABLE item_collection_monitor_snapshots (item_id TEXT, sync_started_at TEXT, snapshot_json TEXT);
          INSERT INTO sync_runs VALUES ('run','SUCCESS',NULL);
          INSERT INTO item_locations VALUES ('a','Black Box');''')
        conn.execute('INSERT INTO items VALUES (?,?,1)', ('a', json.dumps({'name':'Chair','archived':False})))
        conn.execute('INSERT INTO item_collection_monitor_snapshots VALUES (?,?,?)', ('a','run',json.dumps([{'id':'c','name':'Chairs'}])))
    mark_sync_process_completed('run', db)
    with sqlite3.connect(db) as conn:
        snapshot = json.loads(conn.execute('SELECT snapshot_json FROM completed_itemit_observations').fetchone()[0])
        assert snapshot['name'] == 'Chair' and snapshot['current_location'] == 'Black Box'
        assert snapshot['collection_memberships'][0]['id'] == 'c'
        assert conn.execute('SELECT process_completed_at FROM sync_runs').fetchone()[0]
        assert conn.execute('SELECT max_event_id FROM completed_itemit_checkpoints').fetchone()[0] == 0


def test_failed_completion_marker_rolls_back_schema_and_observation(tmp_path):
    import json
    import pytest
    from storage.database import mark_sync_process_completed
    db=tmp_path/'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('''CREATE TABLE sync_runs (started_at TEXT,status TEXT);
          CREATE TABLE items (id TEXT,raw_json TEXT,is_active INTEGER);
          CREATE TABLE item_locations (item_id TEXT,location TEXT);''')
        conn.execute('INSERT INTO items VALUES (?,?,1)', ('a',json.dumps({'name':'Chair'})))
    with pytest.raises(RuntimeError):
        mark_sync_process_completed('missing',db)
    with sqlite3.connect(db) as conn:
        assert 'process_completed_at' not in {row[1] for row in conn.execute('PRAGMA table_info(sync_runs)')}
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name='completed_itemit_observations'").fetchone()[0] == 0
