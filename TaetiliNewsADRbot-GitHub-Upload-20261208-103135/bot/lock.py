"""OS-released single-process lock; never unlink the locked inode."""
import os
from pathlib import Path

from bot.errors import StartupError


class ProcessLock:
    def __init__(self, path: Path):
        self.file = path.open('a+b')
        try:
            self.file.seek(0, os.SEEK_END)
            if self.file.tell() == 0:
                self.file.write(b'0')
                self.file.flush()
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise StartupError('Another bot process is using this database. Stop the old terminal/systemd instance before starting another. No queue recovery was performed.') from None

    def close(self):
        if not self.file.closed:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            self.file.close()