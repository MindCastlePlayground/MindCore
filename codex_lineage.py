"""Reconstruct a Codex fork from immutable byte ranges, never the parent's current tip."""

import hashlib
import json
from uuid import UUID


def _header(raw):
    line = next((s for s in raw.split(b'\n') if s.strip()), b'{}')
    try:
        event = json.loads(line)
    except (ValueError, UnicodeError):
        return {}
    if isinstance(event, dict) and event.get('type') == 'session_meta':
        return event
    return {}


def uses_go(raw):
    return (_header(raw).get('payload') or {}).get('model_provider') == 'mindcore_go'


def completed_tip(raw):
    """A turn cutoff may not discard a subsequent injection, compact event or private item."""
    last = json.loads(raw.rstrip().rsplit(b'\n', 1)[-1])
    payload = last.get('payload') or {}
    if last.get('type') == 'event_msg' and payload.get('type') == 'task_complete':
        turn = payload.get('turn_id')
        if isinstance(turn, str) and turn.strip():
            return turn
    return None


def verify_fork(raw, session, parent_reader, origin, expected):
    """The server may ignore a cutoff. Pin all inherited byte ranges before appending."""
    _, child, prefixes = resolve(raw, parent_reader)
    if (child != session or not prefixes or _header(prefixes[0])['payload']['id'] != origin
            or [hashlib.sha256(data).hexdigest() for data in prefixes] != expected):
        raise ValueError('Codex 分支未继承指定历史边界，未追加内容')
    return prefixes[0]


def resolve(raw, parent_reader):
    """Return effective bytes, child ID and nearest-to-oldest native parent prefixes."""
    current = _header(raw)
    child = current.get('payload', {}).get('id')
    seen = {child}
    prefixes = []
    while current.get('payload', {}).get('history_base') is not None:
        if parent_reader is None:
            raise ValueError('Codex 分支引用父线程。请用 transfer --session 和对应的 --source-home 读取完整历史')
        payload = current['payload']
        base = payload['history_base']
        if not isinstance(base, dict) or not isinstance(base.get('thread_id'), str):
            raise ValueError('Codex 父线程定位无效')
        parent = str(UUID(base['thread_id']))
        end = base.get('end_byte_offset')
        cutoff = base.get('end_ordinal_exclusive')
        if (parent in seen or payload.get('forked_from_id', parent) != parent
                or type(end) is not int or end <= 0 or type(cutoff) is not int or cutoff <= 0
                or current.get('ordinal') != cutoff or payload.get('forked_from_ordinal_exclusive', cutoff) != cutoff):
            raise ValueError('Codex 父线程引用循环或分支边界无效')
        seen.add(parent)
        material = parent_reader(parent)
        prefix = material[:end]
        current = _header(prefix)
        if (len(prefix) != end or current.get('payload', {}).get('id') != parent
                or (end < len(material) and not prefix.endswith(b'\n') and material[end:end+1] != b'\n')
                or json.loads(prefix.rstrip().rsplit(b'\n', 1)[-1]).get('ordinal') != cutoff - 1):
            raise ValueError('Codex 父线程的 ID、长度或分支序号不匹配')
        prefixes.append(prefix)
    if not prefixes:
        return raw, None, []
    if not isinstance(child, str):
        raise ValueError('Codex 分支缺少子线程 ID')
    return b'\n'.join([*reversed(prefixes), raw]), child, prefixes


def archive(output, prefixes):
    hashes = []
    for index, prefix in enumerate(prefixes):
        (output / f'parent-{index}.jsonl').write_bytes(prefix)
        hashes.append(hashlib.sha256(prefix).hexdigest())
    return hashes


def verify(directory, raw, hashes):
    remaining = iter(enumerate(hashes))

    def read_parent(_):
        item = next(remaining, None)
        if item is None:
            raise ValueError('Codex 缺少父线程快照')
        index, expected = item
        data = (directory / f'parent-{index}.jsonl').read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError('Codex 父线程快照校验失败')
        return data

    full, child, prefixes = resolve(raw, read_parent)
    if not prefixes or len(prefixes) != len(hashes):
        raise ValueError('Codex 父线程快照数量不匹配')
    return full, child
