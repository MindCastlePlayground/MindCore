"""Append only the presentation events for messages already injected by Codex."""

from datetime import datetime, timezone
import hashlib
import json
import os
import time


PREFIX = 'mindcore-return-'


def groups(messages):
    result = []
    for role, text in messages:
        if role == 'user':
            result.append([])
        if not result or role not in ('user', 'assistant') or not text.strip():
            raise ValueError('Codex 显示轮次需要从用户提问开始的完整问答')
        result[-1].append((role, text))
    if any(len(group) < 2 for group in result):
        raise ValueError('Codex 显示轮次需要每个问题都有助手回复')
    return result


def validate_source(raw, session):
    header = json.loads(raw.split(b'\n', 1)[0])
    tail = json.loads(raw.rstrip().rsplit(b'\n', 1)[-1])
    if (header.get('type') != 'session_meta' or header['payload'].get('id') != session
            or type(header.get('ordinal')) is not int or type(tail.get('ordinal')) is not int
            or not raw.endswith(b'\n')):
        raise ValueError('仅支持有连续序号的 Codex 分页日志，请先核对会话 ID 和格式')
    return tail['ordinal'] + 1


def events(session, group, ordinal, ms):
    """Mirror the event_msg records of a native external import, never response_item."""
    key = json.dumps([session, ordinal, group], ensure_ascii=False).encode()
    turn = PREFIX + hashlib.sha256(key).hexdigest()[:32]
    when = datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds')
    payloads = [dict(type='task_started', turn_id=turn, started_at=ms // 1000,
                     model_context_window=None, collaboration_mode_kind='default')]
    for index, (role, text) in enumerate(group):
        if role == 'user':
            item = dict(type='UserMessage', content=[dict(type='text', text=text, text_elements=[])])
        else:
            item = dict(type='AgentMessage', content=[dict(type='Text', text=text)])
        item['id'] = f'{turn}-{index}'
        payloads.append(dict(type='item_completed', thread_id=session, turn_id=turn,
                             item=item, completed_at_ms=ms))
    payloads.append(dict(type='task_complete', turn_id=turn, last_agent_message=None,
                         started_at=ms // 1000, completed_at=ms // 1000))
    return [dict(timestamp=when.replace('+00:00', 'Z'), ordinal=ordinal + i,
                 type='event_msg', payload=payload) for i, payload in enumerate(payloads)]


def verify_group(first, lines, session, pending):
    # Accept only a complete, byte-sequence-bound view of an injected prefix.
    if not pending or pending[0][0] != 'user':
        raise ValueError('Codex 回迁轮次没有对应的模型问答')
    end = next((i for i, row in enumerate(pending[1:], 1) if row[0] == 'user'), len(pending))
    if end < 2:
        raise ValueError('Codex 回迁轮次缺少答复')
    rest = [json.loads(next(lines, b'{}')) for _ in range(end + 1)]
    ms = (rest[0].get('payload') or {}).get('completed_at_ms')
    if (type(ms) is not int or type(first.get('ordinal')) is not int
            or [first, *rest] != events(session, pending[:end], first['ordinal'], ms)):
        raise ValueError('Codex 回迁轮次与已写入的模型问答不一致')
    return end


def append(path, base, session, missing):
    ordinal = validate_source(base, session)
    records = []
    for group in groups(missing):
        records.extend(events(session, group, ordinal + len(records), time.time_ns() // 1_000_000))
    data = b''.join((json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
                    for row in records)
    if path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError('Codex 会话日志存在链接，未追加轮次')
    with path.open('r+b', buffering=0) as stream:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 2**31 - 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if stream.read() != base:
            raise ValueError('Codex 原会话在回迁期间有变化，未追加显示轮次')
        try:
            if stream.write(data) != len(data):
                raise OSError('Codex 显示轮次写入不完整')
            os.fsync(stream.fileno())
        except OSError:
            stream.seek(len(base))
            suffix = stream.read()
            if data.startswith(suffix):
                stream.truncate(len(base))
            raise
    return base + data
