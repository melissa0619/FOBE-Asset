"""Cross-process synchronization lock with conservative stale-owner recovery."""
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class SyncAlreadyRunning(RuntimeError):
    """A sync owns the lock, or its ownership cannot safely be established."""


def process_identity(pid):
    """Return (alive, creation identity), or (None, None) when uncertain."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return False, None
            # Some protected Windows processes deny OpenProcess even though
            # their creation time is available through WMI. Any failure is
            # still uncertain and must never permit recovery.
            import subprocess
            command = (f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction Stop; "
                       "if ($null -eq $p) { 'absent' } elseif ($null -ne $p.CreationDate) { $p.CreationDate.ToUniversalTime().ToFileTimeUtc() }")
            try:
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                output = result.stdout.strip()
                # WMI may not disclose a protected process; absence there is
                # not strong enough evidence to remove an existing lock.
                if result.returncode == 0 and output.isdecimal(): return True, 'wmi:' + output
            except (OSError, subprocess.TimeoutExpired):
                pass
            return None, None
        try:
            creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                return None, None
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            if exit_time.dwHighDateTime or exit_time.dwLowDateTime:
                return False, None
            return True, str(ticks)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False, None
    except (PermissionError, OSError):
        return None, None
    try:
        # /proc field 22 is process start time in clock ticks; process names
        # may contain spaces or parentheses, so parse after the closing ')'.
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return True, fields[19]
    except (OSError, IndexError):
        return True, None


def owner_is_stale(data):
    try:
        owner = json.loads(data)
        pid = owner.get('pid') if isinstance(owner, dict) else None
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return False
        alive, identity = process_identity(pid)
        if alive is False:
            return True
        if alive is not True or not identity:
            return False
        recorded = owner.get('process_start')
        if recorded is not None:
            # WMI timestamps can have lower precision than GetProcessTimes.
            # Never treat a sub-second rounding difference as PID reuse.
            if identity.startswith('wmi:'):
                return abs(int(recorded) - int(identity[4:])) > 10_000_000
            return str(recorded) != identity
        # A legacy record lacks a reliable process-start identity. Wall-clock
        # adjustments make timestamp-only comparisons insufficient proof.
        # If its PID is alive, leave the lock for manual investigation.
    except (ValueError, TypeError, OverflowError):
        pass
    return False


@contextmanager
def recovery_guard(path, *, wait=False):
    """An OS-held guard serializes acquisition, recovery and release."""
    guard = path.with_name(path.name + '.guard')
    with open(guard, 'a+b') as handle:
        deadline = time.monotonic() + (5 if wait else 0)
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise SyncAlreadyRunning('Synchronization lock is being acquired or recovered') from error
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class SyncRunLock:
    def __init__(self, path: Path, *, started_at=None):
        self.path = Path(path)
        self.started_at = started_at
        self.acquired = False
        self.token = uuid.uuid4().hex
        self.recovered_backup = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with recovery_guard(self.path):
            if self.path.exists():
                try:
                    contents = self.path.read_text(encoding='utf-8')
                except OSError as error:
                    raise SyncAlreadyRunning('Synchronization lock cannot be inspected') from error
                if not owner_is_stale(contents):
                    raise SyncAlreadyRunning(f'Another synchronization is running or ownership is uncertain ({self.path}).')
                # The guard keeps cooperating processes from replacing the lock.
                # Refuse recovery if the observed contents changed meanwhile.
                if self.path.read_text(encoding='utf-8') != contents:
                    raise SyncAlreadyRunning('Synchronization lock changed during recovery')
                backup = self.path.with_name(f'{self.path.name}.stale-{uuid.uuid4().hex}')
                os.rename(self.path, backup)
                self.recovered_backup = backup
                logging.warning('Recovered stale synchronization lock; preserved as %s', backup.name)
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError as error:
                raise SyncAlreadyRunning(f'Another synchronization is already running ({self.path}).') from error
            try:
                alive, identity = process_identity(os.getpid())
                payload = {'pid': os.getpid(), 'started_at': self.started_at, 'process_start': identity if alive else None, 'token': self.token}
                with os.fdopen(fd, 'w', encoding='utf-8') as lock_file:
                    json.dump(payload, lock_file)
                self.acquired = True
            except Exception:
                # A partially written lock remains fail-closed for inspection.
                raise
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.acquired:
            try:
                with recovery_guard(self.path, wait=True):
                    try:
                        current = json.loads(self.path.read_text(encoding='utf-8'))
                        if current.get('token') == self.token:
                            self.path.unlink()
                    except FileNotFoundError:
                        pass
            except SyncAlreadyRunning:
                # Never delete a lock if another process is inspecting it.
                logging.error('Could not safely release synchronization lock; manual inspection may be required')
