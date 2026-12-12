"""Parse explicit TRAE/VS Code ``.chat.json`` exports without a native ID.

TRAE's installed build contains the VS Code Chat export action. It writes
``JSON.stringify(session.toExport(), null, 2)`` to ``chat.json``. The exported
shape has ordered request/response pairs but omits ``sessionId``; identities
therefore refer to the exact export bytes, not to a native TRAE session.
"""

from __future__ import annotations

import hashlib
import json


class TraeHistory:
    """Conservative parser for the installed ``.chat.json`` export shape."""

    _IDENTITY_PREFIX = "trae-export:sha256:"

    @classmethod
    def parse(cls, raw: bytes, hint=None):
        """Return (export handle, portable rows, opaque count, invalid indexes).

        A request's ``message`` is user input. Its ordered ``response`` array
        contains Markdown strings for visible assistant text and may contain
        structured non-text entries. Those entries and request attachments are
        counted as opaque; their full data remains in the caller's raw bytes.
        """
        if not isinstance(raw, bytes):
            raise TypeError("TRAE chat export must be bytes")
        identity = cls._IDENTITY_PREFIX + hashlib.sha256(raw).hexdigest()
        if hint is not None and hint != identity:
            raise ValueError("TRAE export handle does not match the requested identity")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid TRAE chat export JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("requests"), list):
            raise ValueError("unsupported TRAE chat export shape")
        if not isinstance(payload.get("responderUsername"), str):
            raise ValueError("unsupported TRAE chat export metadata")

        rows, opaque, invalid = [], 0, []
        for index, request in enumerate(payload["requests"], 1):
            if not isinstance(request, dict):
                invalid.append(index)
                continue
            message = request.get("message")
            if isinstance(message, str):
                prompt = message
                message_parts = []
            elif isinstance(message, dict) and isinstance(message.get("text"), str):
                prompt = message["text"]
                message_parts = message.get("parts", [])
                if not isinstance(message_parts, list):
                    invalid.append(index)
                    continue
            else:
                invalid.append(index)
                continue

            if prompt.strip():
                rows.append({"kind": "message", "role": "user", "text": prompt})
            opaque += len(message_parts)
            if request.get("variableData") not in (None, {}, []):
                opaque += 1

            response = request.get("response")
            if response is None:
                continue
            if not isinstance(response, list):
                invalid.append(index)
                continue
            for response_part in response:
                if isinstance(response_part, str):
                    if response_part.strip():
                        rows.append({"kind": "message", "role": "assistant", "text": response_part})
                else:
                    opaque += 1

        for number, row in enumerate(rows, 1):
            row["id"] = f"export-{number}"
        if not rows:
            raise ValueError("TRAE chat export contains no portable messages")
        return identity, rows, opaque, invalid
