import ctypes
import json
import os
import struct
import threading
import uuid

from .keys import Key, Wire
from .models import BridgeError
from .wire_keys import Native, Win


class Pipe:
    _kernel = ctypes.WinDLL('kernel32', use_last_error=True) if os.name == 'nt' else None

    @staticmethod
    def _cfg():
        if Pipe._kernel is None:
            raise BridgeError('Codex Desktop live delivery requires Windows')
        Pipe._kernel.CreateFileW.restype = ctypes.c_void_p
        Pipe._kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        Pipe._kernel.WaitNamedPipeW.restype = ctypes.c_int
        Pipe._kernel.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        Pipe._kernel.ReadFile.restype = ctypes.c_int
        Pipe._kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        Pipe._kernel.WriteFile.restype = ctypes.c_int
        Pipe._kernel.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        Pipe._kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        Pipe._kernel.CancelSynchronousIo.argtypes = [ctypes.c_void_p]
        Pipe._kernel.OpenThread.restype = ctypes.c_void_p
        Pipe._kernel.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        Pipe._kernel.OpenProcess.restype = ctypes.c_void_p
        Pipe._kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]

    @staticmethod
    def _err(code):
        if code in (Win.ERROR_FILE_NOT_FOUND, Win.ERROR_PIPE_BUSY, Win.ERROR_SEM_TIMEOUT):
            return 'Codex pipe unavailable'
        if code in (Win.ERROR_BROKEN_PIPE, Win.ERROR_NO_DATA):
            return 'Codex pipe closed'
        return 'Codex pipe I/O failed'

    @staticmethod
    def _call(path, req):
        Pipe._cfg()
        done = threading.Event()
        out = {}
        lock = threading.Lock()
        live = {Win.HANDLE: None}

        def run():
            handle = None
            try:
                if not Pipe._kernel.WaitNamedPipeW(path, Win.TIMEOUT_MS):
                    raise BridgeError(Pipe._err(ctypes.get_last_error()))
                handle = Pipe._kernel.CreateFileW(path, Win.GENERIC_READ | Win.GENERIC_WRITE, 0, None, Win.OPEN_EXISTING, Win.FILE_ATTRIBUTE_NORMAL, None)
                if handle in (None, Win.INVALID_HANDLE):
                    raise BridgeError(Pipe._err(ctypes.get_last_error()))
                with lock:
                    live[Win.HANDLE] = handle
                data = json.dumps(req, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                frame = struct.pack('<I', len(data)) + data
                buf = ctypes.create_string_buffer(frame)
                n = ctypes.c_uint32()
                if not Pipe._kernel.WriteFile(handle, buf, len(frame), ctypes.byref(n), None) or n.value != len(frame):
                    raise BridgeError(Pipe._err(ctypes.get_last_error()))
                header = Pipe._exact(handle, 4)
                size = struct.unpack('<I', header)[0]
                if size > Wire.FRAME_MAX:
                    raise BridgeError('Codex response exceeds frame limit')
                out[Win.LOCAL_DATA] = Pipe._exact(handle, size)
            except BaseException as exc:
                out[Win.LOCAL_ERROR] = exc if isinstance(exc, BridgeError) else BridgeError('Codex pipe I/O failed')
            finally:
                if handle not in (None, Win.INVALID_HANDLE):
                    with lock:
                        owns = live.get(Win.HANDLE) == handle
                        if owns:
                            live[Win.HANDLE] = None
                    if owns:
                        Pipe._kernel.CloseHandle(handle)
                done.set()

        th = threading.Thread(target=run, daemon=True)
        th.start()
        if not done.wait(Win.TIMEOUT_MS / 1000 + 0.25):
            native = Pipe._kernel.OpenThread(Win.THREAD_TERMINATE, False, th.native_id or 0)
            if native:
                Pipe._kernel.CancelSynchronousIo(native)
                Pipe._kernel.CloseHandle(native)
            with lock:
                handle = live[Win.HANDLE]
                live[Win.HANDLE] = None
            if handle:
                Pipe._kernel.CloseHandle(handle)
            raise BridgeError('Codex pipe timed out')
        if Win.LOCAL_ERROR in out:
            raise out[Win.LOCAL_ERROR]
        try:
            return json.loads(out[Win.LOCAL_DATA].decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BridgeError('Codex returned invalid JSON') from None

    @staticmethod
    def _exact(handle, size):
        data = bytearray()
        while len(data) < size:
            buf = ctypes.create_string_buffer(size - len(data))
            n = ctypes.c_uint32()
            if not Pipe._kernel.ReadFile(handle, buf, len(buf), ctypes.byref(n), None) or n.value == 0:
                raise BridgeError(Pipe._err(ctypes.get_last_error()))
            data.extend(buf.raw[:n.value])
        return bytes(data)

    @staticmethod
    def call(path, thread, tool, args, turn):
        req = {
            Native.JSONRPC: Native.VERSION, Native.ID: str(uuid.uuid4()), Native.METHOD: Wire.CALL,
            Native.PARAMS: {Native.NS: Wire.NS, Native.CALLER: Native.CODEX_CALLER, Native.CALL: str(uuid.uuid4()),
                            Native.THREAD: thread, Native.TOOL: tool, Native.TURN: turn, Native.ARGS: args},
        }
        res = Pipe._call(path, req)
        if Key.ERROR in res:
            raise BridgeError('Codex native request failed')
        raw = res.get(Key.RESULT, {})
        if raw.get(Native.SUCCESS) is not True:
            raise BridgeError('Codex native request was rejected')
        for item in raw.get(Native.CONTENT_ITEMS, []):
            text = item.get(Native.TEXT)
            if item.get(Native.TYPE) == Native.INPUT_TYPE and isinstance(text, str):
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    continue
        return raw
