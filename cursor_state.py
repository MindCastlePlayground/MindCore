"""Collect the content-addressed records behind a Grok Build IDE conversation.

Only follow typed references. Never search unrelated chats for byte sequences
that look like hashes. Values are copied in their original SQLite encoding.
"""
from __future__ import annotations

import base64
import hashlib
import re
from collections import Counter


# Grok Build 3.33.23. A leading * means the field stores the SHA-256 of a
# separate record. Other message fields are embedded protobuf messages.
# Map entries store the value in field 2. Fields without references stay opaque.
_EDGES = {
    'state': {1: '*raw', 3: '*raw', 6: '*raw', 7: '*raw', 8: '*turn',
              11: '*archive', 12: 'fileMap', 13: '*archive', 15: 'fileMapV2',
              16: 'agentMap', 31: 'agentRefMap'},
    'archive': {1: '*raw', 4: '*raw'},
    'fileMap': {2: '*raw'}, 'fileMapV2': {2: 'file'},
    'file': {1: '*raw', 2: '*raw'},
    'agentMap': {2: 'agent'}, 'agentRefMap': {2: '*agent'}, 'agent': {1: 'state'},
    'turn': {1: 'chat', 2: 'shell'}, 'shell': {1: '*raw', 2: '*raw'},
    'chat': {1: '*user', 2: '*step'},
    'user': {3: 'selection', 10: '*state', 18: '*raw', 19: '*raw'},
    'selection': {1: 'asset', 2: 'context', 16: 'extra', 9: 'link', 20: 'diff',
                  21: 'pull', 23: 'asset', 25: 'asset'},
    'asset': {1: '*raw', 9: 'assetData'}, 'assetData': {1: '*raw'},
    'context': {10: '*context'}, 'extra': {2: '*raw'}, 'link': {6: '*raw'},
    'diff': {6: '*diff'}, 'pull': {7: '*pull'},
    'step': {2: 'tool'}, 'tool': {8: 'read', 19: 'task', 34: 'truncated'},
    'read': {2: 'readResult'}, 'readResult': {1: 'readSuccess'},
    'readSuccess': {9: '*raw', 10: '*raw'},
    'task': {2: 'taskResult'}, 'taskResult': {1: 'taskSuccess'},
    'taskSuccess': {1: 'step'}, 'truncated': {1: '*step', 5: 'tool'},
}


def _varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        if offset == len(data):
            break
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError('invalid protobuf varint')


def _children(kind, data):
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = divmod(tag, 8)
        if not 0 < number < 1 << 29:
            raise ValueError('invalid field number')
        child = _EDGES[kind].get(number)
        if child and wire != 2:
            raise ValueError('invalid reference field')
        if wire == 0:
            _, offset = _varint(data, offset)
            continue
        if wire == 2:
            length, offset = _varint(data, offset)
        elif wire in (1, 5):
            length = 8 if wire == 1 else 4
        else:
            raise ValueError('unknown wire type')
        end = offset + length
        if end > len(data):
            raise ValueError('truncated message')
        if child and length:
            yield child, data[offset:end]
        offset = end


def decode_head(text):
    if not isinstance(text, str):
        raise ValueError('invalid state')
    data = (base64.b64decode(text[1:], validate=True) if text.startswith('~')
            else bytes.fromhex(text))
    if not data:
        raise ValueError('empty state')
    return data


def payload(value):
    if isinstance(value, str):
        value = bytes.fromhex(value)
    if not isinstance(value, bytes):
        raise ValueError('invalid blob')
    return b'' if value == b'\x00' else value


def collect(head, bubble_heads, lookup):
    """Return original SQLite values and a description of any incomplete links."""
    problems = Counter()
    pending, seen, blobs = [], set(), {}
    if not head:
        problems['no-head'] += 1
    roots = (head, *bubble_heads)
    for root in dict.fromkeys(value for value in roots if isinstance(value, str) and value):
        try:
            pending.append(('state', decode_head(root)))
        except ValueError:
            problems['undecodable-head'] += 1
    for value in roots:
        if value is not None and not isinstance(value, str):
            problems['undecodable-head'] += 1
    while pending:
        kind, data = pending.pop()
        if kind.startswith('*'):
            if len(data) != 32:
                problems['invalid-reference'] += 1
                continue
            digest = data.hex()
            if (kind, digest) in seen:
                continue
            seen.add((kind, digest))
            raw = blobs.get(digest)
            if raw is None:
                raw = lookup(digest)
                if raw is None:
                    problems['missing-blob'] += 1
                    continue
                if not isinstance(raw, (str, bytes)):
                    problems['invalid-blob'] += 1
                    continue
                blobs[digest] = raw
            try:
                data = payload(raw)
            except ValueError:
                problems['invalid-blob'] += 1
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                problems['hash-mismatch'] += 1
                continue
            kind = kind[1:]
            if kind == 'raw':
                continue
        try:
            pending.extend(_children(kind, data))
        except ValueError:
            problems['invalid-protobuf'] += 1
    return blobs, dict(problems)


def workspace_key(value):
    return (isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', value))
            and value not in ('.', '..') and not value.endswith('.'))
