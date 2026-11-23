"""Select one Claude privacy-export conversation and project portable rows.

The privacy export schema is not formally documented by Anthropic. This
reader supports the observed conversations.json shape while returning the
complete selected object unchanged so non-text fields remain available.
"""

from __future__ import annotations

import json
from typing import Any


class ClaudeChatExport:
    """Read a conversations.json export without modifying its source."""

    @classmethod
    def select(cls, raw: bytes, conversation_id: str | None = None) -> dict:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("conversations.json must contain a top-level array")
        if not data:
            raise ValueError("conversations.json contains no conversations")
        if conversation_id is None:
            if len(data) != 1:
                raise ValueError("conversation_id is required when the export contains multiple conversations")
            selected = data[0]
        else:
            matches = [item for item in data if isinstance(item, dict) and str(item.get("uuid", "")) == str(conversation_id)]
            if len(matches) != 1:
                raise ValueError(f"expected one conversation with uuid {conversation_id!r}; found {len(matches)}")
            selected = matches[0]
        if not isinstance(selected, dict):
            raise ValueError("conversation entry must be an object")
        return selected

    @classmethod
    def project(cls, selected: dict) -> tuple[str, list[dict]]:
        identity = selected.get('uuid')
        if not isinstance(identity, str) or not identity:
            raise ValueError('Claude Chat 会话缺少 UUID')
        messages = selected.get("chat_messages")
        if not isinstance(messages, list):
            raise ValueError("chat_messages must be an array")
        rows: list[dict[str, Any]] = []
        for position, message in enumerate(messages):
            if not isinstance(message, dict):
                continue
            role = {"human": "user", "assistant": "assistant"}.get(message.get("sender"))
            if role is None:
                continue
            text = cls._visible_text(message)
            if text.strip():
                message_id = message.get("uuid") or f"{identity}:{position}"
                rows.append({"id": str(message_id), "kind": "message", "role": role, "text": text})
        if not rows:
            raise ValueError('未解析出 Claude Chat 的可读会话正文')
        return identity, rows

    @staticmethod
    def _visible_text(message: dict) -> str:
        # Export's legacy flat text is preferred when present. Otherwise
        # project only explicit text blocks; thinking/tool/attachment blocks
        # remain available in the raw conversation returned by extract().
        legacy = message.get("text")
        if isinstance(legacy, str) and legacy:
            return legacy
        content = message.get("content")
        if not isinstance(content, list):
            return ""
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text", ""), str)
        ]
        return "\n".join(part for part in parts if part)
