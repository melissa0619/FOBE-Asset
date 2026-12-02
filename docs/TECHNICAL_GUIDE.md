# Technical guide

## Architecture and ownership

The browser communicates through Node-RED and FastAPI; the Pages deployment reaches Node-RED through Cloudflare. The synchronizer (`main.py`, `api/`, `handlers/`, `storage/`) reads itemit and stores its latest inventory and synchronization history in SQLite. FastAPI uses the SQLite inventory, generated IFC indexes and Firestore. No IFC index or complete itemit inventory is duplicated into Firestore.

`frontend/` contains Vite source and tests. `public/` contains source indexes, fragments, WASM and worker; the root Pages HTML, `assets/`, `fragments/`, `ifc-index/`, `wasm/` and `worker.mjs` are deployment copies. `scripts/build-frontend.mjs` rebuilds those root copies. `config/backend.json` is the public runtime endpoint, and `scripts/watch-tunnel.cjs` can publish tunnel changes.

`data/asset_sync.db` holds the synchronized itemit inventory and synchronization history, including `items`, `collections`, `item_locations`, `item_collections`, `change_events`, `sync_runs` and `sync_metadata`. `data/unmapped_change_monitor.db` stores IFC inventory baselines, the successful itemit event cursor, current informational changes, informational history and lifecycle reconciliation boundaries. Firestore separately stores confirmed mapping relationships, verified snapshots, reservations and mapping archives. Failed synchronization or incomplete IFC bundles must not be interpreted as deletion.

Raw IFC files in `ifc-source/` are inputs to the index publishing process. Published JSON indexes and their manifest provide validated element metadata for mapping and change checks; renderable fragment files provide the geometry used by Model View. Refresh reads the published indexes and does not regenerate either indexes or fragments.

## Firestore and identity

The existing collections are `ifc_item_mappings`, `ifc_item_mapping_assignments` and `ifc_item_mapping_history`. Deterministic mapping IDs use `(model_key, IFC GlobalId)`; itemit uses its stable asset UUID. Model keys are `building`, `black`, `white`, `foyer`, `research`. Local IFC IDs are not persistent identities. A Building Overview selection resolves to a room model only for a unique GlobalId match; ambiguity must not select an arbitrary room.

The v2 schema groups mapping presentation under `mapping`, IFC and itemit identities and verified snapshots under `ifc` and `itemit`, verification data under `verification`, timestamps under `metadata`, and preserves other fields in `legacy_fields`. The adapter reads legacy and v2 records. `FOBE_SCHEMA_V2_WRITES` defaults off. Reservations protect mapping uniqueness; transactional archives retain snapshots, reason, operation and lifecycle metadata. Old writers that bypass reservations must not run concurrently.

Each IFC identity `(model_key, GlobalId)` and each itemit UUID may belong to at most one active mapping across all room models. New writes reserve the itemit UUID globally using an `a2_` document in the existing assignment collection. Transactions also check legacy flat and v2 nested mappings across models. The Asset Mapping selection and replacement candidates follow the same global rule. Building Overview resolves uniquely to a room-model identity and does not create a separate relationship.

Room correspondence is maintained in `config/rooms.json`, which FastAPI validates and exposes through `GET /rooms`. The frontend loads the registry once on startup; inaccessible or invalid configuration blocks new mapping. Synchronized location text is split into comma-separated components and must contain both a matching code and alias, without conflicting recognized components. Missing, unknown or conflicting rooms cannot be mapped or verified. A location change remains pending review and does not automatically alter the mapping. Location text does not provide a structured hierarchy; new room labels require an explicit correspondence update.

### Fresh Firestore reset

For a fresh start, stop every mapping writer and refresh worker, including old deployments and external clients. In the Firebase Console, verify the project and manually clear all documents in `ifc_item_mappings`, `ifc_item_mapping_assignments` and `ifc_item_mapping_history`. This permanently removes mappings, reservations, verified snapshots and mapping history. Do not run old writers afterward: they do not enforce the global reservation. Restart only the updated services and use the read-only integrity audit to confirm the collections are empty before creating new mappings. The application uses only `a2_` global reservations; pre-reset `a1_` documents are not supported by this fresh-start procedure.

The local `unmapped_change_monitor.db` is not reset by clearing Firestore. Its IFC baseline, itemit event cursor, informational records and lifecycle reconciliation cutoffs remain. Consequently existing informational records and prior cutoff boundaries may no longer represent the cleared mapping history. Back up the monitoring database and review whether to preserve that historical context or perform a separately approved, targeted monitoring reset before resuming change monitoring. Do not delete `asset_sync.db` or synchronization history. A reset would discard local monitoring history and establish a fresh baseline; it is not automatic.

For an approved reset, stop the controller, all FastAPI and refresh processes, scheduled and manual synchronizers, and all other database users first. Check that no synchronization is active; the controller's stop command waits for its lock. Disable the startup task before stopping it so it cannot restart during the reset. In Windows CMD from the repository root, after confirming the backup names do not already exist and `FOBE_UNMAPPED_CHANGE_DB` does not point elsewhere:

```cmd
schtasks /Change /TN "FOBE Asset Management" /Disable
scripts\stop_all.bat
scripts\check_services.bat
ren data\unmapped_change_monitor.db unmapped_change_monitor.before-reset.db
if exist data\unmapped_change_monitor.db-wal ren data\unmapped_change_monitor.db-wal unmapped_change_monitor.before-reset.db-wal
if exist data\unmapped_change_monitor.db-shm ren data\unmapped_change_monitor.db-shm unmapped_change_monitor.before-reset.db-shm
```

Verify each rename succeeded and retain the database and any sidecars together as the backup. After clearing the three Firestore collections and updating the application, re-enable and run the task with `schtasks /Change /TN "FOBE Asset Management" /Enable` and `schtasks /Run /TN "FOBE Asset Management"`. The next successful monitoring pass initializes the IFC inventory without reporting existing elements as changes and initializes the itemit cursor from completed event history. An incomplete synchronization event can block the cursor; investigate incomplete runs before resetting and do not mark them successful manually. New source changes occurring after the fresh baseline are detected normally. This reset removes the old local lifecycle cutoffs along with monitoring history, not the itemit inventory database.

## Mapping and change lifecycle

Mapping and verification status are independent. Confirmation requires current IFC and itemit snapshots; changes do not automatically alter confirmed relationships. Legacy mappings without snapshots require explicit baseline establishment in Mapping Review. Checks compare the last verified snapshots against the latest trusted sources, preserve previous/latest values and track unavailable, removed and restored sources separately. Verification uses the existing transaction and validates source revision and lifecycle/version; unmapping requires a reason and archives the relationship transactionally while releasing reservations. Hard DELETE is blocked. Informational changes to unmapped assets do not require verification; additions and deletions are not reported as informational modifications.

Ordinary IFC comparisons include `ifc_name`, `ifc_type`, `ifc_description`, `ifc_object_type`, `ifc_tag` and `ifc_classification`. ItemIT comparisons include name, serial, description, type, location, collections and archived status. Identity, raw API metadata, collection provenance, synchronization timestamps and index metadata are retained where already stored but excluded from property comparisons. Geometry, dimensions, placement and IFC property sets are not monitored. Availability, deletion, restoration and room-compatibility warnings are separate from property comparisons.

Collection comparisons use stable IDs and names, ignore ordering and provenance, and display one Collections entry. Legacy name-only baselines compare names. Unmapped records accumulate the earliest previous and latest values per property; returning to the original value removes the current net difference while preserving history. Initial observations establish a baseline without fabricating changes. Existing lifecycle reconciliation suppresses current information on mapping and uses archive boundaries on unmapping; historical events remain stored. Collection monitoring requires successful completed synchronization and applied, complete membership reconciliation (`ITEMIT_COLLECTION_SYNC_APPLY`); incomplete retrieval does not establish removals. The first complete observation establishes a baseline.

The local monitoring database adds `informational_current.current_changes_json` and `lifecycle_observation` on first use. The inventory database adds `item_collection_monitor_snapshots` during applied collection synchronization and `completed_itemit_observations` plus `completed_itemit_checkpoints` when a run completes. Schema creation and the completion marker are transactional and idempotent. Back up both SQLite databases, including any WAL/SHM sidecars, and stop all writers before upgrading; keep matching backups for rollback. Older completed runs do not have full observations or event checkpoints and cannot retroactively supply them.

After an interrupted run has partially committed inventory events, a later fully completed run under the same synchronization lock supplies a trusted inventory observation. Recovery compares the last trustworthy completed observation with the later observation; failed-run payloads are not treated as confirmed changes. `completed_itemit_checkpoints` records the maximum event ID at each completed observation, in the same transaction as its completion marker, so historical events with unknown run identities can be ordered without treating detection time as source modification time. If there is no trustworthy previous observation, the later observation establishes a fresh baseline and a diagnostic is logged. If a trustworthy later observation or complete collection result is not yet available, or synchronization lock ownership is active or uncertain, the cursor waits and logs a diagnostic. Cursor advancement and monitoring history commit together. Do not manually advance the cursor or mark a run successful. Collection recovery requires a complete applied membership observation. Successful-run snapshots contain only the monitored recovery fields, not the entire itemit inventory.

Neither ItemIT synchronization detection time nor IFC index retrieval time proves when an underlying property was modified. After an unmapping archive is reconciled, the first trustworthy observation establishes a new unmapped baseline; ambiguous changes visible in that observation are kept in informational history but excluded from the current feed. Later differences can be displayed as informational changes. IFC uses the first validated bundle observed after reconciliation; ItemIT requires a completed synchronization that started after the boundary. This conservative policy can omit a genuine change made between unmapping and the first observation. A failed-run recovery interval that spans the boundary is also excluded rather than using a pre-unmapping value. Repeated archive reconciliation does not reset an established boundary.

Confirmed mapping views and confirmed report rows display the last verified IFC and itemit presentation fields; Change Review compares that baseline with latest source values. Unmapped inventory uses latest source values. For a mapping without a verified baseline, those verified fields are unavailable until an authorized user establishes one. The existing public mapping responses expose a limited projection of verified names, types, description, tag, serial, location and collections so the public views can display them. They do not expose complete snapshots, detected changes or verification history. These verified values are historical source information and their public exposure must be reviewed for the deployment environment.

Refresh reuses the synchronization lock. If a scheduled run is active, the manual job waits for it and requires its matching successful completion marker. It then validates published IFC indexes and checks mappings; an incomplete source remains unavailable. Firestore and SQLite do not share a distributed transaction: reconciliation and version checks reduce, but cannot eliminate, cross-system race windows.

The scheduled synchronizer updates the itemit inventory and its event history when due. Manual Refresh coordinates synchronization, reads the published IFC bundle and performs change checks; it does not itself verify changes. Only explicit successful verification updates confirmed mappings' verified snapshots. `GET /changes/unmapped` does not run itemit synchronization, but it can reconcile mapping archives into the local monitoring database before returning the informational feed.

Batch confirmation submits assignments sequentially and stops at the first failed request. Successful earlier mappings remain saved; the UI removes those from its queue and leaves the failed and later entries for review. A network failure can make the result of the in-flight request uncertain, so reload and check the mapping before retrying. Batch submission is not an all-or-nothing transaction.

## API and exports

FastAPI paths are forwarded under `/api` by Node-RED:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health`, `/assets`, `/assets/{id}`, `/collections`, `/collections/{id}` | Health and synchronized inventory |
| POST | `/matching/candidates` | Candidate search; does not create mappings |
| GET | `/mappings`, `/mappings/status` | Active mappings and a selected identity |
| POST | `/mappings` | Confirm a mapping with verified snapshots |
| POST | `/mappings/display-name` | Edit presentation name only |
| GET/POST | `/sync/refresh-capability`, `/sync/refresh`, `/sync/refresh/{job_id}` | Capability, request and job polling |
| POST | `/mappings/check-changes`, `/mappings/verify`, `/mappings/establish-baseline` | Detection and explicit verification |
| GET | `/mappings/pending-verification`, `/mappings/verification-capability`, `/mappings/management` | Review and baseline context |
| GET | `/changes/unmapped`, `/changes/unmapped/history`, `/mappings/history`, `/mappings/resolution-capability` | Informational changes, histories and capabilities |
| POST | `/mappings/unlink`, `/mappings/remap` | Explicit transactional resolution |
| GET | `/mapped-assets`, `/mapped-assets.csv` | Existing projection and CSV export |

`/mapped-assets.csv?report=complete|confirmed|changes&format=csv|xlsx` uses a shared read-only projection. No report request synchronizes data. The complete workbook has Summary, Asset Register, Confirmed Mappings, Unmapped IFC, Unmapped itemit and Detected Changes. Dates use Malaysia time; identifiers are text, and formula-like content is kept literal. CSV uses UTF-8 BOM; Excel may still coerce CSV identifiers unless imported as text. Excel bytes must remain binary through Node-RED. Report access follows the mapping-review write flag, which is not authentication.

The FastAPI application does not authenticate callers. Health, asset, collection, candidate, mapping-status and legacy mapped-asset read routes have no user authentication; mapping writes, review data, detailed reports, refresh and resolution are controlled by feature flags, not user identity. Legacy hard DELETE is blocked. Authentication establishes who a caller is; authorization decides what that identity may do; a feature flag only turns functionality on or off for everyone reaching the API. Confirm and secure the actual external Node-RED, proxy and Cloudflare access path before exposing it.

## Tests and maintenance

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm test
npm run test:browser
node .\node_modules\vite\bin\vite.js build --config vite.config.js --outDir "$env:TEMP\fobe-validation-build"
Push-Location .\FOBE-API
..\.venv\Scripts\python.exe -m pytest tests -q
Pop-Location
```

Firestore emulator tests require a cached emulator JAR, Java and explicit opt-in. From `FOBE-API`, set `FOBE_RUN_FIRESTORE_EMULATOR=1` and run `..\.venv\Scripts\python.exe -m pytest tests/test_firestore_emulator.py -q`; they use an isolated demo project. The lifecycle browser test is opt-in and uses isolated dependencies; consult its test setup before running it. Never point tests at a production project. The historical UI comparison requires `FOBE_UI_REFERENCE_DIR`.

`FOBE-API/mapping_integrity_audit.py` is a read-only diagnostic, not a migration. Monitor Firestore archive growth and document-size limits. The legacy maintenance gateway was retired; the SQLite-to-Firestore migration utility remains for historical recovery review and is not required by the normal application. Verification review remains in Asset Mapping. Review exposure and authorization before enabling public maintenance features.

Room registration configures compatibility only: the IFC index generator, manifest validation and model catalogue, picker, fragment paths, overview resolution, unmapped monitoring and Excel reporting still use published model assumptions. A new registry entry does not publish a model; full dynamic registration is future work. The public gateway must forward `GET /api/rooms` to `GET /rooms`. Do not expose credentials in this file.
