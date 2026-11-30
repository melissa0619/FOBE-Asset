import os
import subprocess
import sys
import threading
import runpy
from concurrent.futures import ThreadPoolExecutor

import pytest

import storage.run_lock as locking
from storage.run_lock import SyncAlreadyRunning, SyncRunLock


def test_lock_released_after_success_and_exception(tmp_path):
    path = tmp_path / 'sync.lock'
    with SyncRunLock(path, started_at='run-1'):
        assert path.is_file()
    assert not path.exists()
    with pytest.raises(RuntimeError):
        with SyncRunLock(path, started_at='run-2'):
            raise RuntimeError('fixture failure')
    assert not path.exists()


def test_concurrent_lock_attempt_cannot_enter(tmp_path):
    path = tmp_path / 'sync.lock'
    entered = threading.Event()
    release = threading.Event()

    def owner():
        with SyncRunLock(path, started_at='owner'):
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(owner)
        try:
            assert entered.wait(5)
            with pytest.raises(SyncAlreadyRunning):
                with SyncRunLock(path):
                    pytest.fail('concurrent sync must not enter')
        finally:
            release.set()
        future.result()
    assert not path.exists()


def test_abrupt_exit_is_recovered_and_archived(tmp_path):
    path = tmp_path / 'sync.lock'
    code = 'from storage.run_lock import SyncRunLock; import os,sys; lock=SyncRunLock(sys.argv[1], started_at="crash"); lock.__enter__(); os._exit(13)'
    process = subprocess.run([sys.executable, '-c', code, str(path)], cwd=os.getcwd(), check=False)
    assert process.returncode == 13
    assert path.is_file()
    with SyncRunLock(path) as lock:
        assert lock.recovered_backup.is_file()
        assert '"crash"' in lock.recovered_backup.read_text()
    assert not path.exists()


def test_active_owner_and_unknown_identity_are_never_recovered(tmp_path, monkeypatch):
    path = tmp_path / 'sync.lock'
    path.write_text('{"pid":123,"process_start":"original"}')
    for result in [(True, 'original'), (None, None), (True, None)]:
        monkeypatch.setattr(locking, 'process_identity', lambda pid, result=result: result)
        with pytest.raises(SyncAlreadyRunning):
            with SyncRunLock(path): pass
        assert path.exists()
    assert not list(tmp_path.glob('*.stale-*'))


def test_pid_reuse_is_recovered_when_creation_identity_differs(tmp_path, monkeypatch):
    path = tmp_path / 'sync.lock'
    path.write_text('{"pid":123,"process_start":"old"}')
    real_probe = locking.process_identity
    monkeypatch.setattr(locking, 'process_identity', lambda pid: (True, 'new') if pid == 123 else real_probe(pid))
    with SyncRunLock(path) as lock:
        assert lock.recovered_backup.is_file()


def test_wmi_timestamp_rounding_does_not_recover_an_active_lock(tmp_path, monkeypatch):
    path = tmp_path / 'sync.lock'
    path.write_text('{"pid":123,"process_start":"1000000000"}')
    monkeypatch.setattr(locking, 'process_identity', lambda pid: (True, 'wmi:1000000009'))
    with pytest.raises(SyncAlreadyRunning):
        with SyncRunLock(path): pass
    assert path.exists()


def test_legacy_live_pid_is_uncertain_even_with_old_timestamp(tmp_path, monkeypatch):
    path = tmp_path / 'sync.lock'
    path.write_text('{"pid":123,"started_at":"2000-01-01T00:00:00Z"}')
    monkeypatch.setattr(locking, 'process_identity', lambda pid: (True, 'wmi:140000000000000000'))
    with pytest.raises(SyncAlreadyRunning):
        with SyncRunLock(path): pass
    assert path.exists()


def test_concurrent_stale_recovery_allows_only_one_owner(tmp_path, monkeypatch):
    path = tmp_path / 'sync.lock'
    path.write_text('{"pid":123,"process_start":"old"}')
    real_probe = locking.process_identity
    monkeypatch.setattr(locking, 'process_identity', lambda pid: (False, None) if pid == 123 else real_probe(pid))
    barrier = threading.Barrier(2)
    release = threading.Event()
    acquired = threading.Event()
    blocked = threading.Event()
    def attempt():
        barrier.wait()
        try:
            with SyncRunLock(path):
                acquired.set()
                assert release.wait(5)
                return 'owner'
        except SyncAlreadyRunning:
            blocked.set()
            return 'blocked'
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(attempt) for _ in range(2)]
        try:
            assert acquired.wait(5)
            assert blocked.wait(5)
        finally:
            release.set()
        results = [f.result() for f in futures]
    assert sorted(results) == ['blocked', 'owner']
    assert len(list(tmp_path.glob('*.stale-*'))) == 1


@pytest.mark.parametrize('manual', [False, True])
def test_skipped_sync_returns_distinct_exit_code_without_running(tmp_path, monkeypatch, manual):
    script = os.path.abspath('main.py')
    (tmp_path / 'data').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', [script] + (['--manual-refresh'] if manual else []))
    def busy(_self):
        raise SyncAlreadyRunning('fixture active sync')
    monkeypatch.setattr(SyncRunLock, '__enter__', busy)
    with pytest.raises(SystemExit) as exit_result:
        runpy.run_path(script, run_name='__main__')
    assert exit_result.value.code == 75
