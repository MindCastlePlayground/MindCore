from enum import StrEnum


class Side(StrEnum):
    CODEX = 'codex'
    CLAUDE = 'claude'


class Action(StrEnum):
    REPLY = 'reply'
    DONE = 'done'
    ERROR = 'error'


class Key:
    ID = 'id'
    TYPE = 'type'
    TEXT = 'text'
    MESSAGE = 'message'
    CONTENT = 'content'
    ROLE = 'role'
    PID = 'pid'
    SID = 'sessionId'
    ENTRY = 'entrypoint'
    SOCKET = 'messagingSocketPath'
    TOKEN = 'peerToken'
    THREAD = 'threadId'
    RESULT = 'result'
    ERROR = 'error'
    PARAMS = 'params'
    METHOD = 'method'
    SUCCESS = 'success'
    ITEMS = 'contentItems'
    STATUS = 'status'
    TURNS = 'turns'
    THREAD_DATA = 'thread'
    ARGUMENTS = 'arguments'
    TOOL = 'tool'
    NAMESPACE = 'namespace'
    CALLER = 'callerSource'
    CALL = 'callId'
    TURN = 'turnId'
    JSONRPC = 'jsonrpc'
    PROMPT = 'prompt'
    TURN_LIMIT = 'turnLimit'
    INCLUDE_OUTPUTS = 'includeOutputs'
    MAX_CHARS = 'maxOutputCharsPerItem'
    CODEX_PIPE = 'codex_pipe'
    CODEX_THREAD = 'codex_thread'
    CLAUDE_SESSION = 'claude_session'
    CLAUDE_HOME = 'claude_home'
    ACTION = 'action'
    REQUEST = 'request'
    SIDE = 'side'
    TARGET = 'target'
    RUN = 'run'
    HISTORY = 'history'
    TIME = 'time'
    VERSION = 'version'


class Wire:
    PIPE_ENV = 'CODEX_APP_TOOLS_PIPE_PATH'
    THREAD_ENV = 'CODEX_THREAD_ID'
    NS = 'codex_app'
    CALL = 'tools/call'
    READ = 'read_thread'
    SEND = 'send_message_to_thread'
    ENTRY = 'claude-desktop-3p'
    OPEN = '<desktop-bridge>'
    CLOSE = '</desktop-bridge>'
    FRAME_MAX = 8 * 1024 * 1024
    VERSION = '0.1.0'


class Files:
    LOCAL = '.local'
    PAIR = 'pair.json'
    STATE = 'state.json'
    EVENTS = 'events.jsonl'
    CLAUDE = '.claude'
    SESSIONS = 'sessions'
    PROJECTS = 'projects'
