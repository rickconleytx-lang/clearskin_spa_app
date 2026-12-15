"""Shared OS-managed execution lock for PSP system backups."""

import fcntl
import os
import stat

from contextlib import contextmanager
from pathlib import Path


LOCK_FILENAME = "backup_execution.flock"


@contextmanager
def execution_lock(log_directory, *, blocking=False):
    """Acquire the stable backup execution lock.

    The lock file must never be deleted or replaced.
    Closing the final inherited descriptor releases the lock.
    """

    path = Path(log_directory) / LOCK_FILENAME

    fd = os.open(
        path,
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
        0o600,
    )

    try:
        info = os.fstat(fd)

        current = path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or info.st_nlink != 1
            or (info.st_dev, info.st_ino)
                != (current.st_dev, current.st_ino)
        ):
            raise RuntimeError(
                "invalid_backup_execution_lock"
            )

        flags = fcntl.LOCK_EX

        if not blocking:
            flags |= fcntl.LOCK_NB

        try:
            fcntl.flock(fd, flags)
        except BlockingIOError:
            yield None
            return

        yield fd

    finally:
        # Do not explicitly unlock. A backup child may
        # still hold an inherited copy of this descriptor.
        os.close(fd)
