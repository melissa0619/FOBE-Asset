"""In-process refresh jobs. The existing synchronizer owns the cross-process lock."""
from __future__ import annotations

import os
import logging
import json
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from storage.run_lock import owner_is_stale


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class RefreshBusy(RuntimeError):
    pass


class RefreshJobs:
    def __init__(self, root: Path, check, latest_sync, *, completed_run=None, runner=subprocess.run, spawn_thread=True, sleep=time.sleep, monotonic=time.monotonic):
        self.root, self.check, self.latest_sync = Path(root), check, latest_sync
        self.completed_run = completed_run or (lambda started_at: None)
        self.runner, self.spawn_thread = runner, spawn_thread
        self.sleep, self.monotonic = sleep, monotonic
        self.guard = threading.Lock()
        self.job = None

    def start(self):
        with self.guard:
            if self.job and self.job['status'] in {'RUNNING', 'WAITING_FOR_SYNC', 'SYNCING_ITEMIT', 'RETRIEVING_IFC', 'CHECKING_MAPPINGS', 'CHECKING_UNMAPPED'}:
                raise RefreshBusy('A manual refresh is already running')
            self.job = {'job_id': uuid.uuid4().hex, 'status': 'RUNNING', 'started_at': timestamp(), 'completed_at': None,
                        'last_successful_itemit_sync': None, 'last_successful_ifc_retrieval': None, 'warnings': [], 'summary': None}
            job_id = self.job['job_id']
        if self.spawn_thread:
            threading.Thread(target=self._run, args=(job_id,), daemon=True, name='fobe-refresh').start()
        else:
            self._run(job_id)
        return self.get(job_id)

    def _update(self, job_id, **values):
        with self.guard:
            if self.job and self.job['job_id'] == job_id:
                self.job.update(values)

    def get(self, job_id=None):
        with self.guard:
            if not self.job or (job_id and self.job['job_id'] != job_id): return None
            from copy import deepcopy
            return deepcopy(self.job)

    def _wait_for_sync(self, job_id, timeout):
        lock = self.root / 'data' / 'asset_sync.lock'
        deadline = self.monotonic() + timeout
        owner = None
        self._update(job_id, status='WAITING_FOR_SYNC')
        while self.monotonic() < deadline:
            try:
                contents = lock.read_text(encoding='utf-8')
            except FileNotFoundError:
                if owner:
                    return bool(self.completed_run(owner))
                return False
            except OSError:
                contents = ''
            try:
                candidate = json.loads(contents)
                candidate = candidate.get('started_at') if isinstance(candidate, dict) else None
            except (ValueError, TypeError):
                candidate = None
            if owner and candidate != owner:
                return False
            if candidate:
                owner = candidate
            self.sleep(min(0.5, max(0, deadline - self.monotonic())))
        return False

    def _run(self, job_id):
        warnings = []
        try:
            self._update(job_id, status='SYNCING_ITEMIT')
            previous_sync = self.latest_sync()
            timeout = max(1, int(os.getenv('FOBE_MANUAL_SYNC_TIMEOUT_SECONDS', '1800')))
            lock = self.root / 'data' / 'asset_sync.lock'
            sync_ok = False
            stale = False
            if lock.exists():
                try:
                    stale = owner_is_stale(lock.read_text(encoding='utf-8'))
                except OSError:
                    pass  # Unknown ownership remains fail-closed.
            if lock.exists() and not stale:
                sync_ok = self._wait_for_sync(job_id, timeout)
                if not sync_ok:
                    warnings.append('The existing synchronization did not complete successfully, could not be identified, or timed out.')
            else:
                try:
                    kwargs = {'cwd': str(self.root), 'timeout': timeout, 'capture_output': True, 'text': True}
                    # The controller's Windows job owns the API, but must not
                    # kill an in-flight synchronization if the controller exits.
                    if os.name == 'nt' and os.getenv('FOBE_MANAGED_JOB') == '1':
                        kwargs['creationflags'] = subprocess.CREATE_BREAKAWAY_FROM_JOB
                    result = self.runner([sys.executable, str(self.root / 'main.py'), '--manual-refresh'], **kwargs)
                    if result.returncode == 75:
                        sync_ok = self._wait_for_sync(job_id, timeout)
                        if not sync_ok:
                            warnings.append('The competing synchronization did not complete successfully, could not be identified, or timed out.')
                    else:
                        sync_ok = result.returncode == 0
                        if not sync_ok:
                            warnings.append(f'itemit synchronization failed (exit {result.returncode}).')
                except subprocess.TimeoutExpired:
                    warnings.append('itemit synchronization timed out; inspect the synchronizer lock before retrying.')
                except OSError:
                    warnings.append('Unable to start the itemit synchronizer.')
            last_sync = self.latest_sync()
            if sync_ok and not last_sync:
                sync_ok = False
                warnings.append('Synchronizer exited without a successful sync record.')
            if sync_ok and not lock.exists() and last_sync == previous_sync and self.get(job_id)['status'] != 'WAITING_FOR_SYNC':
                sync_ok = False
                warnings.append('Synchronizer exited without a new successful sync record.')
            # A failed itemit run is not a successful refresh, but a trusted
            # IFC bundle can still be compared.  ``check`` receives sync_ok
            # and must not use stale SQLite data as current itemit data.
            self._update(job_id, status='RETRIEVING_IFC', last_successful_itemit_sync=last_sync, warnings=warnings)
            summary = self.check(sync_ok, lambda stage: self._update(job_id, status=stage))
            warnings.extend(summary.pop('warnings', []))
            self._update(job_id, status='COMPLETED' if sync_ok and not warnings else 'PARTIALLY_COMPLETED', completed_at=timestamp(),
                         last_successful_ifc_retrieval=summary.get('ifc_retrieved_at'), summary=summary, warnings=warnings)
        except Exception:
            logging.exception('Manual refresh processing failed')
            self._update(job_id, status='FAILED', completed_at=timestamp(), warnings=warnings + ['Refresh processing failed; inspect backend logs.'])
