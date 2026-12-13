"""Append plain user/assistant turns to a Grok Build IDE protobuf state."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid


_NAMESPACE = uuid.UUID("9d42f4f7-6c8a-5c9a-a2fb-fc72c2d923a1")


def _varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("protobuf integers must be non-negative")
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7f) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _bytes_field(number: int, value: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def text_field(number: int, value: str) -> bytes:
    return _bytes_field(number, value.encode("utf-8"))


def _reference(payload: bytes, blobs: dict[str, bytes]) -> bytes:
    digest = hashlib.sha256(payload).digest()
    blobs[digest.hex()] = payload
    return digest


def _prompt_message(role, message_id, text, blobs):
    # The host reads the model's transcript from root_prompt_messages_json.
    # The turn list alone populates the chat view but leaves that transcript empty.
    message = {"id": message_id, "role": role, "content": [{"type": "text", "text": text}]}
    raw = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _bytes_field(1, _reference(raw, blobs))


def _row_text(row, index):
    if not isinstance(row, dict):
        raise ValueError(f"invalid turn row at index {index}")
    fields = set(row)
    message = fields == {"id", "kind", "role", "text"} and row.get("kind") == "message"
    if fields != {"role", "text"} and not message:
        raise ValueError(f"invalid turn row at index {index}")
    text = row["text"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"empty turn text at index {index}")
    if row["role"] not in ("user", "assistant"):
        raise ValueError(f"unsupported turn role at index {index}")
    return row["role"], text


def append_turns(head: bytes, session: str, rows: list[dict]) -> tuple[bytes, list[dict], dict[str, bytes]]:
    """Append complete public-text Q/A pairs, returning new state and content-addressed records."""
    if not isinstance(head, bytes) or not head:
        raise ValueError("head must be non-empty bytes")
    if not isinstance(session, str) or not session or len(session) > 256:
        raise ValueError("invalid session ID")
    if not isinstance(rows, list) or not rows or len(rows) % 2:
        raise ValueError("turn rows must contain complete user/assistant pairs")
    validated = [_row_text(row, index) for index, row in enumerate(rows, 1)]
    for index in range(0, len(validated), 2):
        if validated[index][0] != "user" or validated[index + 1][0] != "assistant":
            raise ValueError("turn rows must alternate user and assistant")

    new_head = head
    bubbles = []
    blobs: dict[str, bytes] = {}
    for index in range(0, len(validated), 2):
        question, answer = validated[index][1], validated[index + 1][1]
        prior = new_head
        prior_digest = _reference(prior, blobs)
        identity = json.dumps([session, prior_digest.hex(), question, answer],
                              ensure_ascii=False, separators=(",", ":"))
        user_id = str(uuid.uuid5(_NAMESPACE, identity + ":user"))
        assistant_id = str(uuid.uuid5(_NAMESPACE, identity + ":assistant"))

        user_message = (text_field(1, question) + text_field(2, user_id)
                        + _bytes_field(10, prior_digest))
        user_digest = _reference(user_message, blobs)
        assistant_message = text_field(1, answer)
        step = _bytes_field(1, assistant_message)
        step_digest = _reference(step, blobs)
        agent_turn = (_bytes_field(1, user_digest) + _bytes_field(2, step_digest)
                      + text_field(10, user_id) + _bytes_field(13, b"\x00")
                      + _varint((14 << 3) | 0) + _varint(1))
        turn_structure = _bytes_field(1, agent_turn)
        turn_digest = _reference(turn_structure, blobs)
        new_head = (prior + _prompt_message("user", user_id, question, blobs)
                    + _prompt_message("assistant", assistant_id, answer, blobs)
                    + _bytes_field(8, turn_digest))

        bubbles.extend((
            {"bubbleId": user_id, "type": 1, "text": question,
             "conversationState": "~" + base64.b64encode(prior).decode("ascii")},
            {"bubbleId": assistant_id, "type": 2, "text": answer,
             "conversationState": "~" + base64.b64encode(new_head).decode("ascii")},
        ))
    return new_head, bubbles, blobs
