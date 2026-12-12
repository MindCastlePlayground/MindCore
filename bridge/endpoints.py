import hashlib
import json
import os
import pathlib
import threading
import uuid

from .keys import Key
from .models import AgentMessage, BridgeError
from .native import Pipe
from .wire_keys import Claude, Files, Native, Report, Win


class CodexEndpoint:
    def __init__(self, pair):
        self._pipe = pair.get(Key.CODEX_PIPE)
        self._thread = pair.get(Key.CODEX_THREAD)

    def _read(self):
        args = {Native.THREAD: self._thread, Native.TURN_LIMIT: 2,
                Native.INCLUDE_OUTPUTS: False, Native.MAX_CHARS: 0}
        data = Pipe.call(self._pipe, self._thread, Native.READ, args, str(uuid.uuid4()))
        if data.get(Native.SUCCESS) is False:
            raise BridgeError('Codex thread read failed')
        content = data.get(Native.CONTENT, data)
        return content if isinstance(content, dict) else data

    def probe(self):
        try:
            data = self._read()
            thread = data.get(Native.THREAD_DATA, {})
            reachable = isinstance(thread, dict) and thread.get(Native.THREAD_ID) == self._thread
            return {Report.BOUND: bool(self._pipe and self._thread), Report.REACHABLE: reachable,
                    Report.THREAD: self._thread,
                    Report.STATUS: thread.get(Native.STATUS) if isinstance(thread, dict) else None}
        except BridgeError:
            return {Report.BOUND: bool(self._pipe and self._thread), Report.REACHABLE: False,
                    Report.THREAD: self._thread, Report.STATUS: None}

    def mark(self):
        data = self._read()
        ids = self._ids(data)
        return {Files.MARK_IDS: sorted(ids)}

    def send(self, text):
        data = self._read()
        turn = self._turn(data) or str(uuid.uuid4())
        args = {Native.THREAD: self._thread, Native.PROMPT: text}
        result = Pipe.call(self._pipe, self._thread, Native.SEND, args, turn)
        if result.get(Native.SUCCESS) is False:
            raise BridgeError('Codex message submission failed')

    def poll(self, mark):
        data = self._read()
        old = set(mark.get(Files.MARK_IDS, [])) if isinstance(mark, dict) else set()
        out = []
        for turn in data.get(Native.TURNS, []):
            for item in turn.get(Native.ITEMS, []):
                if item.get(Native.TYPE) != Native.AGENT or not isinstance(item.get(Native.TEXT), str):
                    continue
                mid = item.get(Native.ID_FIELD)
                fid = self._finger(mid, item[Native.TEXT]) if mid else None
                if fid and fid not in old:
                    out.append(AgentMessage(str(mid), item[Native.TEXT]))
                    old.add(fid)
        if isinstance(mark, dict):
            mark[Files.MARK_IDS] = sorted(old)
        return out

    @staticmethod
    def _ids(data):
        return {CodexEndpoint._finger(i.get(Native.ID_FIELD), i.get(Native.TEXT)) for t in data.get(Native.TURNS, [])
                for i in t.get(Native.ITEMS, [])
                if i.get(Native.TYPE) == Native.AGENT and i.get(Native.ID_FIELD) and isinstance(i.get(Native.TEXT), str)}

    @staticmethod
    def _finger(mid, text):
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        return f'{mid}:{digest}'

    @staticmethod
    def _turn(data):
        turns = data.get(Native.TURNS, [])
        for turn in reversed(turns):
            if turn.get(Native.STATUS) in (Native.STATUS_BOUND, Native.STATUS_ACTIVE) and turn.get(Native.ID_FIELD):
                return turn[Native.ID_FIELD]
        return turns[-1].get(Native.ID_FIELD) if turns else None


class ClaudeEndpoint:
    def __init__(self, pair):
        home = pair.get(Key.CLAUDE_HOME) or str(pathlib.Path.home() / '.claude')
        self._home = pathlib.Path(home)
        self._sid = pair.get(Key.CLAUDE_SESSION)
        self._reg = None
        self._token = None
        self._sock = None
        self._pid = None
        self._find()

    def _find(self):
        p = self._home / Claude.SESSION_FILES
        for f in p.glob(Claude.SESSION_JSON):
            try:
                d = json.loads(f.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if d.get(Claude.REG_SID) != self._sid or d.get(Claude.REG_ENTRY) != Claude.ENTRY_VALUE:
                continue
            pid = d.get(Claude.REG_PID)
            sock = d.get(Claude.REG_SOCKET)
            if not isinstance(pid, int) or not isinstance(sock, str) or not self._owner(pid, sock):
                continue
            keys = list(p.glob(Claude.SESSION_KEY.format(pid=pid)))
            if len(keys) != 1:
                continue
            try:
                key = json.loads(keys[0].read_text(encoding='utf-8'))
                token = key.get(Claude.KEY_TOKEN)
            except (OSError, ValueError):
                continue
            if isinstance(token, str) and token:
                self._reg, self._token, self._sock, self._pid = f, token, sock, pid
                return

    @staticmethod
    def _owner(pid, sock):
        if os.name != 'nt':
            return False
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL('kernel32', use_last_error=True)
            k.CreateFileW.restype = ctypes.c_void_p
            k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            k.GetNamedPipeServerProcessId.restype = ctypes.c_int
            k.GetNamedPipeServerProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            k.CancelSynchronousIo.argtypes = [ctypes.c_void_p]
            k.OpenThread.restype = ctypes.c_void_p
            k.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            k.OpenProcess.restype = ctypes.c_void_p
            k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            done = threading.Event()
            state = {}

            def check():
                h = None
                try:
                    h = k.CreateFileW(sock, Win.PIPE_ACCESS, 0, None, Win.OPEN_EXISTING, 0, None)
                    if h in (None, -1, ctypes.c_void_p(-1).value):
                        return
                    actual = wintypes.ULONG()
                    if k.GetNamedPipeServerProcessId(h, ctypes.byref(actual)) and actual.value == pid:
                        state[Win.STATE_OK] = True
                except BaseException:
                    return
                finally:
                    if h not in (None, -1, ctypes.c_void_p(-1).value):
                        k.CloseHandle(h)
                    done.set()

            th = threading.Thread(target=check, daemon=True)
            th.start()
            if not done.wait(Win.TIMEOUT_MS / 1000):
                tid = k.OpenThread(Win.THREAD_TERMINATE, False, th.native_id or 0)
                if tid:
                    k.CancelSynchronousIo(tid)
                    k.CloseHandle(tid)
                return False
            if not state.get(Win.STATE_OK):
                return False
            ph = k.OpenProcess(Win.PROCESS_QUERY_LIMITED, False, pid)
            if not ph:
                return False
            k.CloseHandle(ph)
            return True
        except (AttributeError, OSError):
            return False

    def probe(self):
        owner = self._owner(self._pid or 0, self._sock or '') if self._pid else False
        return {Report.BOUND: bool(self._sid), Report.SESSION: self._sid,
                Report.REGISTRY: bool(self._reg), Report.OWNER: owner}

    def mark(self):
        offsets = {}
        for f in (self._home / Claude.SESSION_PROJECT).glob(f'*/{self._sid}{Claude.JSONL}'):
            try:
                offsets[str(f)] = f.stat().st_size
            except OSError:
                continue
        return {Files.MARK_OFFSETS: offsets, Files.MARK_IDS: []}

    def send(self, text):
        if not self._owner(self._pid or 0, self._sock or '') or not self._token:
            raise BridgeError('Claude Desktop session is unavailable')
        lines = [
            {Claude.TYPE_FIELD: Claude.AUTH_VALUE, Claude.AUTH_TOKEN: self._token},
            {Claude.TYPE_FIELD: Claude.USER_VALUE, Claude.SESSION_FIELD: self._sid, Claude.UUID_FIELD: str(uuid.uuid4()),
             Claude.MESSAGE_FIELD: {Claude.ROLE_FIELD: Claude.USER_VALUE, Claude.CONTENT_FIELD: text}},
        ]
        data = ''.join(json.dumps(x, ensure_ascii=False, separators=(',', ':')) + Claude.NEWLINE for x in lines).encode('utf-8')
        try:
            self._write(data)
        except OSError:
            raise BridgeError('Claude inbox submission failed') from None

    def _write(self, data):
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateFileW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k.WriteFile.restype = ctypes.c_int
        k.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CancelSynchronousIo.argtypes = [ctypes.c_void_p]
        k.OpenThread.restype = ctypes.c_void_p
        k.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        done = threading.Event()
        result = {}
        live = {}
        guard = threading.Lock()

        def run():
            h = None
            try:
                h = k.CreateFileW(self._sock, Win.GENERIC_WRITE, 0, None, Win.OPEN_EXISTING, 0, None)
                if h in (None, -1, ctypes.c_void_p(-1).value):
                    raise OSError('pipe unavailable')
                with guard:
                    live[Win.STATE_HANDLE] = h
                buf = ctypes.create_string_buffer(data)
                n = wintypes.DWORD()
                if not k.WriteFile(h, buf, len(data), ctypes.byref(n), None) or n.value != len(data):
                    raise OSError('pipe write failed')
            except BaseException as exc:
                result[Win.LOCAL_ERROR] = exc
            finally:
                if h not in (None, Win.INVALID_HANDLE):
                    with guard:
                        owns = live.get(Win.STATE_HANDLE) == h
                        if owns:
                            live[Win.STATE_HANDLE] = None
                    if owns:
                        k.CloseHandle(h)
                done.set()

        th = threading.Thread(target=run, daemon=True)
        th.start()
        if not done.wait(Win.TIMEOUT_MS / 1000):
            tid = k.OpenThread(Win.THREAD_TERMINATE, False, th.native_id or 0)
            if tid:
                k.CancelSynchronousIo(tid)
                k.CloseHandle(tid)
            with guard:
                h = live.get(Win.STATE_HANDLE)
                live[Win.STATE_HANDLE] = None
            if h:
                k.CloseHandle(h)
            raise OSError('pipe timed out')
        if result:
            raise OSError('pipe I/O failed')

    def poll(self, mark):
        offsets = dict(mark.get(Files.MARK_OFFSETS, {})) if isinstance(mark, dict) else {}
        seen = set(mark.get(Files.MARK_IDS, [])) if isinstance(mark, dict) else set()
        out = []
        for f in (self._home / Claude.SESSION_PROJECT).glob(f'*/{self._sid}{Claude.JSONL}'):
            key = str(f)
            pos = offsets.get(key, 0)
            try:
                with f.open('rb') as stream:
                    stream.seek(pos)
                    chunk = stream.read()
                    end = chunk.rfind(b'\n') + 1
                    complete = chunk[:end]
                    newpos = pos + len(complete)
                    lines = complete.splitlines()
            except OSError:
                continue
            offsets[key] = newpos
            for line in lines:
                try:
                    row = json.loads(line)
                except (UnicodeDecodeError, ValueError):
                    continue
                msg = row.get(Claude.MESSAGE_FIELD, {})
                if row.get(Claude.TYPE_FIELD) != Claude.ASSISTANT_VALUE or msg.get(Claude.ROLE_FIELD) not in (None, Claude.ASSISTANT_VALUE):
                    continue
                content = msg.get(Claude.CONTENT_FIELD, [])
                texts = [part.get(Claude.TEXT_VALUE, '') for part in content
                         if isinstance(part, dict) and part.get(Claude.TYPE_FIELD) == Claude.TEXT_VALUE]
                text = ''.join(texts)
                if not text:
                    continue
                mid = row.get(Claude.UUID_FIELD) or msg.get(Claude.ID_FIELD)
                ident = str(mid or hashlib.sha256((key + text).encode('utf-8')).hexdigest())
                if ident not in seen:
                    seen.add(ident)
                    out.append(AgentMessage(ident, text))
        if isinstance(mark, dict):
            mark[Files.MARK_OFFSETS] = offsets
            mark[Files.MARK_IDS] = sorted(seen)
        return out
