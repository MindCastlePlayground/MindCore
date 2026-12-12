import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .keys import Files, Key
from .app_keys import Field


class Store:
    def __init__(self, home):
        self.root = Path(home) / Files.LOCAL
        self.pair = self.root / Files.PAIR
        self.state = self.root / Files.STATE
        self.events = self.root / Files.EVENTS
        self.lock = self.root / Field.LOCK
        self.handle = None

    def now(self):
        return datetime.now(timezone.utc).isoformat()

    def read(self, path, default=None):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return default

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, separators=(',', ':'))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def event(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        row = dict(data)
        row[Key.TIME] = self.now()
        with self.events.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')

    def lock_on(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.handle = self.lock.open('a+b')
        try:
            import msvcrt
            self.handle.seek(0)
            if not self.handle.read(1):
                self.handle.write(b'0')
                self.handle.flush()
            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
        except (OSError, ImportError) as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError('another bridge command holds the project lock') from exc

    def lock_off(self):
        if self.handle is None:
            return
        import msvcrt
        self.handle.seek(0)
        msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        self.handle.close()
        self.handle = None

    def active(self):
        state = self.read(self.state, {})
        return state if state.get(Key.STATUS) in (Field.DISPATCHING, Field.WAITING, Field.UNCERTAIN) else None
