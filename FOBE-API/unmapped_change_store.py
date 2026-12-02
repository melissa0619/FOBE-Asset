"""Durable, local-only monitoring for informational unmapped changes.

Firestore remains the authority for mapping relationships and their verified
snapshots.  This store deliberately holds only source-monitoring state: the
processed SQLite itemit event cursor, trusted IFC inventory baseline, and an
append-only informational history with one current record per source identity.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import sys
root = str(Path(__file__).resolve().parents[1])
if root not in sys.path: sys.path.insert(0, root)
from storage.change_properties import IFC_PROPERTIES, ITEMIT_PROPERTIES, differences, recorded_changes
from storage.run_lock import owner_is_stale


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ifc_identity(model_key: str, global_id: str) -> str:
    return json.dumps([model_key, global_id], ensure_ascii=False, separators=(',', ':'))


class UnmappedChangeStore:
    def __init__(self, path: str | Path, sync_db: str | Path):
        self.path, self.sync_db = Path(path), Path(sync_db)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.executescript('''
          CREATE TABLE IF NOT EXISTS monitor_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS lifecycle_reconciliation (
            source_category TEXT NOT NULL, source_identity TEXT NOT NULL,
            lifecycle_id TEXT NOT NULL, resolved_at TEXT NOT NULL,
            PRIMARY KEY(source_category,source_identity));
          CREATE TABLE IF NOT EXISTS lifecycle_observation (
            source_category TEXT NOT NULL, source_identity TEXT NOT NULL,
            lifecycle_id TEXT NOT NULL, observed_generation TEXT,
            PRIMARY KEY(source_category,source_identity));
          CREATE TABLE IF NOT EXISTS ifc_inventory (
            model_key TEXT NOT NULL, ifc_global_id TEXT NOT NULL, snapshot_json TEXT NOT NULL,
            revision TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL,
            PRIMARY KEY(model_key, ifc_global_id));
          CREATE TABLE IF NOT EXISTS informational_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, source_category TEXT NOT NULL CHECK(source_category IN ('ifc','itemit')),
            source_identity TEXT NOT NULL, model_key TEXT, source_name TEXT, previous_json TEXT NOT NULL,
            latest_json TEXT NOT NULL, changed_fields_json TEXT NOT NULL, detected_at TEXT NOT NULL,
            generation TEXT NOT NULL, source_revision TEXT, event_id INTEGER,
            UNIQUE(source_category, source_identity, generation));
          CREATE TABLE IF NOT EXISTS informational_current (
            source_category TEXT NOT NULL, source_identity TEXT NOT NULL, history_id INTEGER NOT NULL,
            model_key TEXT, source_name TEXT, source_revision TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY(source_category, source_identity),
            FOREIGN KEY(history_id) REFERENCES informational_history(id));
        ''')
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if 'current_changes_json' not in {row['name'] for row in conn.execute('PRAGMA table_info(informational_current)')}:
                conn.execute('ALTER TABLE informational_current ADD COLUMN current_changes_json TEXT')
            conn.execute('''DELETE FROM informational_current WHERE EXISTS (
                SELECT 1 FROM lifecycle_reconciliation r WHERE r.source_category=informational_current.source_category
                AND r.source_identity=informational_current.source_identity AND NOT EXISTS (
                  SELECT 1 FROM lifecycle_observation o WHERE o.source_category=r.source_category AND o.source_identity=r.source_identity))''')
            conn.execute('''INSERT OR IGNORE INTO lifecycle_observation(source_category,source_identity,lifecycle_id,observed_generation)
                SELECT source_category,source_identity,lifecycle_id,NULL FROM lifecycle_reconciliation''')
        # Existing monitoring databases used GlobalId alone. Preserve history
        # and its row IDs while upgrading keys to model + GlobalId exactly once.
        with conn:
            if not conn.execute("SELECT 1 FROM monitor_metadata WHERE key='ifc_composite_identity_v1'").fetchone():
                for table in ('informational_history', 'informational_current'):
                    rows = conn.execute(f"SELECT rowid AS migration_rowid, model_key, source_identity FROM {table} WHERE source_category='ifc'").fetchall()
                    for row in rows:
                        if not row['model_key']:
                            raise ValueError('Cannot migrate IFC record without model identity')
                        conn.execute(f'UPDATE {table} SET source_identity=? WHERE rowid=?', (ifc_identity(row['model_key'], row['source_identity']), row['migration_rowid']))
                conn.execute("INSERT INTO monitor_metadata(key,value) VALUES('ifc_composite_identity_v1',?)", (now(),))
        return conn

    @staticmethod
    def _differences(previous: dict[str, Any], latest: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {key: {'previous': previous.get(key), 'latest': latest.get(key)}
                for key in sorted(set(previous) | set(latest)) if previous.get(key) != latest.get(key)}

    def _record(self, conn, *, category, identity, model_key=None, name=None, previous, latest, generation, revision=None, event_id=None, observed_at=None, history_only=False):
        changes = differences(category, previous, latest)
        if not changes:
            return False
        created = observed_at or now()
        cursor = conn.execute('''INSERT OR IGNORE INTO informational_history
          (source_category,source_identity,model_key,source_name,previous_json,latest_json,changed_fields_json,detected_at,generation,source_revision,event_id)
          VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
          (category, identity, model_key, name, json.dumps(previous, sort_keys=True), json.dumps(latest, sort_keys=True),
           json.dumps(changes, sort_keys=True), created, generation, revision, event_id))
        if not cursor.rowcount:
            return False
        if history_only:
            return False
        history_id = cursor.lastrowid
        prior = conn.execute('''SELECT c.current_changes_json, h.changed_fields_json FROM informational_current c
          JOIN informational_history h ON h.id=c.history_id WHERE c.source_category=? AND c.source_identity=?''', (category, identity)).fetchone()
        accumulated = json.loads((prior['current_changes_json'] or prior['changed_fields_json']) if prior else '{}')
        if 'location' in accumulated and 'current_location' not in accumulated:
            accumulated['current_location'] = accumulated.pop('location')
        allowed = set(IFC_PROPERTIES if category == 'ifc' else ITEMIT_PROPERTIES)
        accumulated = {key: value for key, value in accumulated.items() if key in allowed}
        for field, value in changes.items():
            original = accumulated.get(field, {}).get('previous', value['previous'])
            if original == value['latest']:
                accumulated.pop(field, None)
            else:
                accumulated[field] = {'previous': original, 'latest': value['latest']}
        if not accumulated:
            conn.execute('DELETE FROM informational_current WHERE source_category=? AND source_identity=?', (category, identity))
            return True
        conn.execute('''INSERT INTO informational_current
          (source_category,source_identity,history_id,model_key,source_name,source_revision,updated_at,current_changes_json)
          VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source_category,source_identity) DO UPDATE SET
          history_id=excluded.history_id,model_key=excluded.model_key,source_name=COALESCE(excluded.source_name,informational_current.source_name),
          source_revision=excluded.source_revision,updated_at=excluded.updated_at,current_changes_json=excluded.current_changes_json''',
          (category, identity, history_id, model_key, name, revision, created, json.dumps(accumulated, sort_keys=True)))
        return True

    def process_ifc(self, bundle: dict[str, Any] | None, mapped: set[tuple[str, str]], observed_at=None) -> int:
        """Compare only two complete, validated index inventories.

        The first successful bundle is a baseline and creates no informational
        records.  Missing identities update inventory only; they are not
        deletion events in the unmapped feed.
        """
        if not bundle or not bundle.get('revision') or not isinstance(bundle.get('models'), dict):
            return 0
        revision = str(bundle['revision']); current = {}
        for model_key, rows in bundle['models'].items():
            for row in rows:
                guid = row.get('ifc_global_id')
                if isinstance(guid, str) and guid:
                    current[(model_key, guid)] = row
        with closing(self._connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            initialized = conn.execute("SELECT value FROM monitor_metadata WHERE key='ifc_initialized'").fetchone()
            stored_rows = {(row['model_key'], row['ifc_global_id']): row for row in conn.execute('SELECT model_key, ifc_global_id, snapshot_json, updated_at FROM ifc_inventory WHERE active=1')}
            stored = {key: json.loads(row['snapshot_json']) for key, row in stored_rows.items()}
            count = 0
            if initialized:
                for key, latest in current.items():
                    before = stored.get(key)
                    pending = conn.execute("SELECT observed_generation FROM lifecycle_observation WHERE source_category='ifc' AND source_identity=?", (ifc_identity(*key),)).fetchone()
                    if pending and pending['observed_generation'] is None and key not in mapped:
                        if before is not None:
                            self._record(conn, category='ifc', identity=ifc_identity(*key), model_key=key[0], name=latest.get('ifc_name'), previous=before, latest=latest, generation=revision, revision=revision, observed_at=observed_at, history_only=True)
                        conn.execute("UPDATE lifecycle_observation SET observed_generation=? WHERE source_category='ifc' AND source_identity=?", (revision, ifc_identity(*key)))
                        continue
                    cutoff = conn.execute("SELECT resolved_at FROM lifecycle_reconciliation WHERE source_category='ifc' AND source_identity=?", (ifc_identity(*key),)).fetchone()
                    if cutoff and before is not None and stored_rows[key]['updated_at'] <= cutoff['resolved_at']:
                        continue
                    if before is not None and key not in mapped:
                        count += int(self._record(conn, category='ifc', identity=ifc_identity(*key), model_key=key[0],
                            name=latest.get('ifc_name') or latest.get('name'), previous=before, latest=latest,
                            generation=revision, revision=revision, observed_at=observed_at))
            for key in stored.keys() - current.keys():
                conn.execute('UPDATE ifc_inventory SET active=0, updated_at=? WHERE model_key=? AND ifc_global_id=?', (now(), *key))
                conn.execute("DELETE FROM informational_current WHERE source_category='ifc' AND model_key=? AND source_identity=?", (key[0], ifc_identity(*key)))
            for (model_key, guid), row in current.items():
                conn.execute('''INSERT INTO ifc_inventory(model_key,ifc_global_id,snapshot_json,revision,active,updated_at)
                  VALUES(?,?,?,?,1,?) ON CONFLICT(model_key,ifc_global_id) DO UPDATE SET
                  snapshot_json=excluded.snapshot_json,revision=excluded.revision,active=1,updated_at=excluded.updated_at''',
                  (model_key, guid, json.dumps(row, sort_keys=True), revision, now()))
            if not initialized:
                conn.execute("INSERT INTO monitor_metadata(key,value) VALUES('ifc_initialized',?)", (now(),))
            return count

    def process_itemit_events(self, mapped_item_ids: set[str]) -> int:
        """Consume committed synchronizer events in ID order exactly once."""
        if not self.sync_db.exists():
            return 0
        with closing(self._connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            cursor_row = conn.execute("SELECT value FROM monitor_metadata WHERE key='itemit_event_cursor'").fetchone()
            cursor = int(cursor_row['value']) if cursor_row else 0
            try:
                source = sqlite3.connect(self.sync_db); source.row_factory = sqlite3.Row
                source.execute('BEGIN')
                columns = {row['name'] for row in source.execute('PRAGMA table_info(change_events)')}
                if 'sync_started_at' not in columns:
                    raise ValueError('Itemit event history has no synchronization boundary; run a successful synchronization first')
                run_columns = {row['name'] for row in source.execute('PRAGMA table_info(sync_runs)')}
                if 'process_completed_at' not in run_columns:
                    raise ValueError('Completed synchronization markers are unavailable')
                events = source.execute("""SELECT e.id,e.event_type,e.entity_id,e.previous_value,e.new_value,e.detected_at,e.sync_started_at,
                    EXISTS(SELECT 1 FROM sync_runs r WHERE r.started_at=e.sync_started_at AND r.status='SUCCESS' AND r.process_completed_at IS NOT NULL) AS completed,
                    EXISTS(SELECT 1 FROM sync_runs r WHERE r.started_at=e.sync_started_at) AS run_known
                    FROM change_events e WHERE e.id>? ORDER BY e.id""", (cursor,)).fetchall()
                names = {row['id']: row['name'] for row in source.execute('SELECT id, name FROM items')} if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone() else {}
                has_observations = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completed_itemit_observations'").fetchone()
                has_checkpoints = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completed_itemit_checkpoints'").fetchone()
                checkpoint_field = '(SELECT max_event_id FROM completed_itemit_checkpoints c WHERE c.sync_started_at=o.sync_started_at)' if has_checkpoints else 'NULL'
                observations = source.execute(f'''SELECT o.sync_started_at,o.item_id,o.snapshot_json,r.process_completed_at, {checkpoint_field} AS max_event_id
                    FROM completed_itemit_observations o JOIN sync_runs r ON r.started_at=o.sync_started_at
                    WHERE r.status='SUCCESS' AND r.process_completed_at IS NOT NULL ORDER BY o.sync_started_at''').fetchall() if has_observations else []
                completed_runs = [row['started_at'] for row in source.execute("SELECT started_at FROM sync_runs WHERE status='SUCCESS' AND process_completed_at IS NOT NULL")]
            except sqlite3.Error:
                raise
            finally:
                try: source.close()
                except UnboundLocalError: pass
            # The monitor begins from the first point at which it is enabled.
            # Older synchronizer history has no reliable mapping-membership-at-
            # event-time information and must not be presented as new work.
            if cursor_row is None:
                maximum = 0
                for event in events:
                    if not event['completed']: break
                    maximum = event['id']
                conn.execute("INSERT INTO monitor_metadata(key,value) VALUES('itemit_event_cursor',?)", (str(maximum),))
                return 0
            count = 0; maximum = cursor
            # A later completed run under the same synchronization lock proves
            # that an earlier uncompleted run is no longer running. Recovery
            # compares complete observations; failed event payloads are untrusted.
            recovery = {}
            for event in events:
                if event['completed']:
                    continue
                later_checkpoint = any(o['max_event_id'] is not None and o['max_event_id'] >= event['id'] for o in observations)
                unknown = not event['run_known'] or (later_checkpoint and not any(o['item_id'] == event['entity_id'] and o['sync_started_at'] > (event['sync_started_at'] or '') for o in observations))
                if unknown:
                    lock = self.sync_db.parent / 'asset_sync.lock'
                    try:
                        if lock.exists() and not owner_is_stale(lock.read_text(encoding='utf-8')):
                            logging.warning('ItemIT monitoring is waiting for an active or uncertain synchronization lock')
                            continue
                    except OSError:
                        logging.warning('ItemIT monitoring cannot inspect the synchronization lock')
                        continue
                    candidates = [o for o in observations if o['item_id'] == event['entity_id'] and o['max_event_id'] is not None and o['max_event_id'] >= event['id']]
                else:
                    candidates = [o for o in observations if o['item_id'] == event['entity_id'] and o['sync_started_at'] > event['sync_started_at']]
                if event['event_type'] == 'ITEM_COLLECTIONS_CHANGED':
                    candidates = [o for o in candidates if 'collection_memberships' in json.loads(o['snapshot_json']) or not json.loads(o['snapshot_json']).get('is_active', True)]
                if not candidates:
                    logging.warning('ItemIT monitoring is waiting for a completed trustworthy observation after event %s', event['id'])
                    continue
                if unknown:
                    previous_observations = [o for o in observations if o['item_id'] == event['entity_id'] and o['max_event_id'] is not None and o['max_event_id'] < event['id']]
                    previous = json.loads(previous_observations[-1]['snapshot_json']) if previous_observations else {}
                    if not previous_observations:
                        logging.warning('No trustworthy ItemIT baseline for event %s; establishing a fresh baseline', event['id'])
                    recovery.setdefault(event['entity_id'], {'previous': previous, 'observation': candidates[-1], 'first_id': event['id'], 'unknown': True,
                        'previous_run': previous_observations[-1]['sync_started_at'] if previous_observations else None})
                    continue
                previous_observations = [o for o in observations if o['item_id'] == event['entity_id'] and o['process_completed_at'] <= event['sync_started_at']]
                previous = json.loads(previous_observations[-1]['snapshot_json']) if previous_observations else {}
                if 'collection_memberships' not in previous:
                    prior_collections = [json.loads(o['snapshot_json'])['collection_memberships'] for o in previous_observations if 'collection_memberships' in json.loads(o['snapshot_json'])]
                    if prior_collections:
                        previous['collection_memberships'] = prior_collections[-1]
                if not previous_observations:
                    logging.warning('No trustworthy ItemIT baseline for event %s; establishing a fresh baseline', event['id'])
                recovery.setdefault(event['entity_id'], {'previous': previous, 'observation': candidates[-1], 'first_id': event['id']})
            for event in events:
                if not event['sync_started_at'] or not event['completed']:
                    if event['run_known'] and event['event_type'] not in ('ITEM_UPDATED','ITEM_LOCATION_CHANGED','ITEM_COLLECTIONS_CHANGED','ITEM_REMOVED','ITEM_RESTORED','ITEM_ADDED') and any(run > event['sync_started_at'] for run in completed_runs):
                        maximum = event['id']
                        continue
                    if not event['run_known'] and event['event_type'] not in ('ITEM_UPDATED','ITEM_LOCATION_CHANGED','ITEM_COLLECTIONS_CHANGED','ITEM_REMOVED','ITEM_RESTORED','ITEM_ADDED') and any(o['max_event_id'] is not None and o['max_event_id'] >= event['id'] for o in observations):
                        lock = self.sync_db.parent / 'asset_sync.lock'
                        try:
                            if not lock.exists() or owner_is_stale(lock.read_text(encoding='utf-8')):
                                maximum = event['id']
                                continue
                        except OSError:
                            pass
                    entry = recovery.get(event['entity_id'])
                    if not entry or (not entry.get('unknown') and event['sync_started_at'] and event['sync_started_at'] > entry['observation']['sync_started_at']):
                        logging.warning('ItemIT monitoring is waiting for trustworthy recovery data at event %s', event['id'])
                        break
                    if entry.get('unknown') and event['id'] > entry['observation']['max_event_id']:
                        logging.warning('ItemIT monitoring is waiting for a later checkpoint at event %s', event['id'])
                        break
                    observed = json.loads(entry['observation']['snapshot_json'])
                    if event['event_type'] == 'ITEM_COLLECTIONS_CHANGED' and observed.get('is_active', True) and 'collection_memberships' not in observed:
                        logging.warning('ItemIT monitoring is waiting for complete collection data at event %s', event['id'])
                        break
                    if event['id'] == entry['first_id'] and event['entity_id'] not in mapped_item_ids:
                        observation = entry['observation']
                        lifecycle = conn.execute("SELECT observed_generation FROM lifecycle_observation WHERE source_category='itemit' AND source_identity=?", (event['entity_id'],)).fetchone()
                        latest = json.loads(observation['snapshot_json'])
                        if not latest.get('is_active', True):
                            conn.execute("DELETE FROM informational_current WHERE source_category='itemit' AND source_identity=?", (event['entity_id'],))
                        # A recovery interval spanning an unmapping baseline
                        # cannot safely use pre-baseline event pre-images.
                        after_boundary = lifecycle and lifecycle['observed_generation'] is not None and (
                            (entry.get('unknown') and entry.get('previous_run') and entry['previous_run'] >= lifecycle['observed_generation']) or
                            (not entry.get('unknown') and event['sync_started_at'] and event['sync_started_at'] > lifecycle['observed_generation']))
                        if latest.get('is_active', True) and (not lifecycle or after_boundary):
                            count += int(self._record(conn, category='itemit', identity=event['entity_id'], name=names.get(event['entity_id']), previous=entry['previous'], latest=latest, generation=f"recovery-{observation['sync_started_at']}", observed_at=observation['process_completed_at']))
                    maximum = event['id']
                    continue
                maximum = event['id']; item_id = event['entity_id']
                if event['event_type'] not in ('ITEM_UPDATED', 'ITEM_LOCATION_CHANGED', 'ITEM_COLLECTIONS_CHANGED', 'ITEM_REMOVED', 'ITEM_RESTORED', 'ITEM_ADDED'):
                    continue
                if event['event_type'] == 'ITEM_REMOVED':
                    conn.execute("DELETE FROM informational_current WHERE source_category='itemit' AND source_identity=?", (item_id,))
                    continue
                if event['event_type'] in ('ITEM_RESTORED', 'ITEM_ADDED'):
                    continue
                # A historic event does not prove mapping membership at the
                # time it occurred; current membership is the safe eligibility
                # rule for the current informational feed.
                if item_id in mapped_item_ids:
                    continue
                cutoff = conn.execute("SELECT resolved_at FROM lifecycle_reconciliation WHERE source_category='itemit' AND source_identity=?", (item_id,)).fetchone()
                if cutoff and event['detected_at'] <= cutoff['resolved_at']:
                    continue
                lifecycle = conn.execute("SELECT observed_generation FROM lifecycle_observation WHERE source_category='itemit' AND source_identity=?", (item_id,)).fetchone()
                if lifecycle and lifecycle['observed_generation'] is None:
                    boundary = next((o for o in observations if o['item_id']==item_id and o['sync_started_at'] > cutoff['resolved_at']), None)
                    if boundary is None:
                        continue
                    conn.execute("UPDATE lifecycle_observation SET observed_generation=? WHERE source_category='itemit' AND source_identity=?", (boundary['sync_started_at'], item_id))
                    lifecycle = {'observed_generation': boundary['sync_started_at']}
                try:
                    previous = json.loads(event['previous_value']) if event['previous_value'] else {}
                    latest = json.loads(event['new_value']) if event['new_value'] else {}
                except (TypeError, ValueError) as error:
                    raise ValueError(f"Invalid itemit event {event['id']}") from error
                if event['event_type'] == 'ITEM_LOCATION_CHANGED':
                    previous, latest = {'location': previous}, {'location': latest}
                elif event['event_type'] == 'ITEM_COLLECTIONS_CHANGED':
                    previous, latest = {'collection_memberships': previous}, {'collection_memberships': latest}
                if not isinstance(previous, dict) or not isinstance(latest, dict):
                    continue
                name = latest.get('name') or previous.get('name') or names.get(item_id)
                recovered = recovery.get(item_id)
                count += int(self._record(conn, category='itemit', identity=item_id, name=name,
                    previous=previous, latest=latest, generation=f'event-{event["id"]}', event_id=event['id'], observed_at=event['detected_at'],
                    history_only=bool((lifecycle and event['sync_started_at'] <= lifecycle['observed_generation']) or (recovered and event['id'] >= recovered['first_id'] and event['sync_started_at'] <= recovered['observation']['sync_started_at']))))
            for item_id, in conn.execute("SELECT source_identity FROM lifecycle_observation WHERE source_category='itemit' AND observed_generation IS NULL").fetchall():
                if item_id in mapped_item_ids:
                    continue
                cutoff = conn.execute("SELECT resolved_at FROM lifecycle_reconciliation WHERE source_category='itemit' AND source_identity=?", (item_id,)).fetchone()
                boundary = next((o for o in observations if o['item_id']==item_id and o['sync_started_at'] > cutoff['resolved_at']), None)
                if boundary:
                    conn.execute("UPDATE lifecycle_observation SET observed_generation=? WHERE source_category='itemit' AND source_identity=?", (boundary['sync_started_at'], item_id))
            if maximum != cursor:
                conn.execute("INSERT INTO monitor_metadata(key,value) VALUES('itemit_event_cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(maximum),))
            return count

    def current(self, mapped: set[tuple[str, str]], mapped_item_ids: set[str]) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute('''SELECT h.*, c.model_key AS current_model_key, c.source_name AS current_source_name, c.current_changes_json
              FROM informational_current c JOIN informational_history h ON h.id=c.history_id ORDER BY c.updated_at DESC''').fetchall()
        result = []
        for row in rows:
            category, identity, model_key = row['source_category'], row['source_identity'], row['current_model_key']
            if category == 'ifc':
                identity = json.loads(identity)[1]
                if (model_key, identity) in mapped: continue
            if category == 'itemit' and identity in mapped_item_ids: continue
            changes = recorded_changes(category, json.loads(row['current_changes_json'] or row['changed_fields_json']))
            if not changes: continue
            result.append({'kind': 'UNMAPPED_MODIFICATION', 'source_category': category, 'source_identity': identity,
              'model_key': model_key, 'source_name': row['current_source_name'], 'previous': json.loads(row['previous_json']),
              'latest': json.loads(row['latest_json']), 'changed_fields': changes,
              'detected_at': row['detected_at'], 'generation': row['generation'], 'source_revision': row['source_revision']})
        return result

    def suppress_current(self, *, model_key: str, ifc_global_id: str, itemit_item_id: str) -> None:
        """Hide pre-mapping informational records without deleting history."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM informational_current WHERE source_category='ifc' AND source_identity=? AND model_key=?", (ifc_identity(model_key, ifc_global_id), model_key))
            conn.execute("DELETE FROM informational_current WHERE source_category='itemit' AND source_identity=?", (itemit_item_id,))

    def reconcile_archives(self, archives) -> None:
        """Apply committed Firestore archive events idempotently; preserve history."""
        with closing(self._connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            for archive in archives:
                mapping = archive.get('original_mapping') or {}
                model, guid, item = mapping.get('model_key'), mapping.get('ifc_global_id'), mapping.get('itemit_item_id')
                from firestore_mapping_store import mapping_lifecycle_id
                lifecycle = mapping_lifecycle_id(mapping) or archive.get('history_id')
                resolved = archive.get('resolved_at')
                if not all((model, guid, item, lifecycle, resolved)):
                    continue
                resolved = str(resolved)
                for category, identity in (('ifc', ifc_identity(model, guid)), ('itemit', item)):
                    old = conn.execute('SELECT resolved_at FROM lifecycle_reconciliation WHERE source_category=? AND source_identity=?', (category, identity)).fetchone()
                    if not old or old['resolved_at'] < resolved:
                        conn.execute('''INSERT INTO lifecycle_reconciliation(source_category,source_identity,lifecycle_id,resolved_at)
                          VALUES(?,?,?,?) ON CONFLICT(source_category,source_identity) DO UPDATE SET lifecycle_id=excluded.lifecycle_id,resolved_at=excluded.resolved_at''', (category, identity, lifecycle, resolved))
                        conn.execute('''INSERT INTO lifecycle_observation(source_category,source_identity,lifecycle_id,observed_generation)
                          VALUES(?,?,?,NULL) ON CONFLICT(source_category,source_identity) DO UPDATE SET lifecycle_id=excluded.lifecycle_id,observed_generation=NULL''', (category, identity, lifecycle))
                        # A current card may have been generated from a stale
                        # view of mapping membership during a concurrent refresh.
                        conn.execute('DELETE FROM informational_current WHERE source_category=? AND source_identity=?', (category, identity))
                    cutoff = max(resolved, old['resolved_at']) if old else resolved
                    conn.execute('''DELETE FROM informational_current WHERE source_category=? AND source_identity=? AND updated_at<=?''', (category, identity, cutoff))

    def history(self, *, limit=500) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute('SELECT * FROM informational_history ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
        return [{'source_category': row['source_category'], 'source_identity': row['source_identity'], 'model_key': row['model_key'],
                 'source_name': row['source_name'], 'previous': json.loads(row['previous_json']), 'latest': json.loads(row['latest_json']),
                 'changed_fields': json.loads(row['changed_fields_json']), 'detected_at': row['detected_at'],
                 'generation': row['generation'], 'source_revision': row['source_revision']} for row in rows]
