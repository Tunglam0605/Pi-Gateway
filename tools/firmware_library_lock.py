"""Cross-process lock for the OTA firmware library.

WebUI takes an exclusive lock while it promotes an uploaded image.  otad takes
a shared lock while it scans/selects firmware.  The kernel releases the lock
if either process exits, and a restarted otad still observes a lock held by an
unchanged WebUI transaction.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import time
from typing import Iterator


@contextlib.contextmanager
def firmware_library_lock(path: pathlib.Path, *, exclusive: bool,
                          blocking: bool = True,
                          timeout: float | None = None) -> Iterator[bool]:
    """Acquire the OTA library lock and yield whether it was acquired.

    Non-blocking callers receive ``False`` instead of an exception.  Blocking
    callers may provide a timeout; expiration raises ``TimeoutError``.
    Windows uses an exclusive byte-range lock for both modes because msvcrt has
    no shared-lock primitive.  Production Raspberry Pi systems use ``flock``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    handle = os.fdopen(descriptor, "r+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                handle.seek(0)
                try:
                    mode = msvcrt.LK_LOCK if blocking and timeout is None else msvcrt.LK_NBLCK
                    msvcrt.locking(handle.fileno(), mode, 1)
                    acquired = True
                    break
                except OSError:
                    if not blocking:
                        break
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring firmware library lock {path}")
                    time.sleep(0.02)
        else:
            import fcntl

            operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            deadline = None if timeout is None else time.monotonic() + timeout
            if not blocking or timeout is not None:
                operation |= fcntl.LOCK_NB
            while True:
                try:
                    fcntl.flock(handle.fileno(), operation)
                    acquired = True
                    break
                except BlockingIOError:
                    if not blocking:
                        break
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring firmware library lock {path}")
                    time.sleep(0.02)

        yield acquired
    finally:
        if acquired:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
