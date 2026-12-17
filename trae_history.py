"""Read and write portable projections of TRAE VS Code Chat JSON exports.

Exports omit TRAE's native session ID. Their identity is therefore tied to the
exact export bytes, and encoded projections deliberately contain no session ID.
"""

from __future__ import annotations

import hashlib
import json


class TraeHistory:
    """Conservative adapter for the installed VS Code Chat JSON format."""

    _IDENTITY_PREFIX = "trae-export:sha256:"
    _COMPACT_ONLY_PREFIX = "[MindCore compact checkpoint id:"
    _MARKDOWN_FIELDS = {
        "value", "isTrusted", "supportThemeIcons", "supportHtml",
        "supportAlertSyntax", "baseUri", "uris",
    }

    @classmethod
    def parse(cls, raw: bytes, hint=None, *, legacy=False, summaries=True):
        """Return (export handle, portable rows, opaque count, invalid indexes).

        ``legacy=True`` preserves the earlier behavior, where every response
        string was projected and all non-string response parts were opaque.
        Only the text of a recognized MarkdownString is projected. The source's
        trust and HTML permissions never carry over to the receiving client.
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

            possible_summary = index == 1 and not legacy and summaries and prompt.startswith(cls._COMPACT_ONLY_PREFIX)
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
            assistant_text = []
            for response_part in response:
                if isinstance(response_part, str):
                    if legacy:
                        if response_part.strip():
                            rows.append({"kind": "message", "role": "assistant", "text": response_part})
                    else:
                        assistant_text.append(response_part)
                elif legacy:
                    opaque += 1
                elif (markdown_text := cls._markdown_text(response_part)) is not None:
                    assistant_text.append(markdown_text)
                else:
                    if "".join(assistant_text).strip():
                        rows.append({"kind": "message", "role": "assistant", "text": "".join(assistant_text)})
                    assistant_text = []
                    opaque += 1
            if not legacy and "".join(assistant_text).strip():
                answer = "".join(assistant_text)
                if possible_summary and len(rows) == 1 and prompt == cls.summary_prompt(answer):
                    rows[0] = {"kind": "compact", "role": None, "text": answer}
                else:
                    rows.append({"kind": "message", "role": "assistant", "text": answer})

        for number, row in enumerate(rows, 1):
            row["id"] = f"export-{number}"
        # A valid Markdown-only export can have an empty old projection.
        if not rows and not legacy:
            raise ValueError("TRAE chat export contains no portable messages")
        return identity, rows, opaque, invalid

    @classmethod
    def _markdown_text(cls, value):
        """Return visible text only for the installed MarkdownString shape."""
        if not isinstance(value, dict) or "value" not in value:
            return None
        if set(value) - cls._MARKDOWN_FIELDS:
            return None
        if not isinstance(value["value"], str):
            return None
        for key in ("supportThemeIcons", "supportHtml", "supportAlertSyntax"):
            if key in value and not isinstance(value[key], bool):
                return None
        if "isTrusted" in value and not isinstance(value["isTrusted"], (bool, dict)):
            return None
        if "baseUri" in value and value["baseUri"] is not None and not isinstance(value["baseUri"], dict):
            return None
        if "uris" in value and not isinstance(value["uris"], dict):
            return None
        return value["value"]

    @classmethod
    def encode(cls, rows, identity) -> bytes:
        """Encode complete public message pairs as an importable Chat JSON."""
        if not isinstance(identity, str) or not identity:
            raise ValueError("invalid TRAE export identity")
        if not isinstance(rows, (list, tuple)) or not rows:
            raise ValueError("TRAE export requires non-empty complete message pairs")

        normalized = []
        # A compact checkpoint becomes a complete, separately identifiable
        # request/response turn in the native VS Code chat.
        rows = list(rows)
        if rows and isinstance(rows[0], dict) and rows[0].get("kind") == "compact":
            checkpoint = rows.pop(0)
            if not isinstance(checkpoint.get("text"), str) or not checkpoint["text"].strip():
                raise ValueError("TRAE compact checkpoint must contain summary text")
            summary = checkpoint["text"]
            rows[0:0] = [
                {"kind": "message", "role": "user", "text": cls.summary_prompt(summary)},
                {"kind": "message", "role": "assistant", "text": summary},
            ]
        for row in rows:
            if not isinstance(row, dict) or row.get("kind", "message") != "message":
                raise ValueError("TRAE export accepts message rows only")
            role, text = row.get("role"), row.get("text")
            if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
                raise ValueError("TRAE export requires non-empty user and assistant messages")
            normalized.append((role, text))
        if len(normalized) % 2:
            raise ValueError("TRAE export requires complete user/assistant pairs")
        if any(role != ("user", "assistant")[i % 2] for i, (role, _) in enumerate(normalized)):
            raise ValueError("TRAE export messages must be ordered user then assistant")

        requests = []
        for index in range(0, len(normalized), 2):
            pair_index = index // 2
            request_id = hashlib.sha256(f"{identity}\0{pair_index}".encode("utf-8")).hexdigest()
            requests.append({
                "requestId": request_id,
                "message": normalized[index][1],
                "response": [{
                    "value": normalized[index + 1][1],
                    "isTrusted": False,
                    "supportThemeIcons": False,
                    "supportHtml": False,
                    "supportAlertSyntax": False,
                }],
            })
        payload = {
            "responderUsername": "MindSkiff",
            "responderAvatarIconUri": None,
            "initialLocation": "chat",
            "requests": requests,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

    @classmethod
    def summary_prompt(cls, summary: str) -> str:
        """Stable, verifiable user turn paired with a compact summary response."""
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("TRAE compact checkpoint must contain summary text")
        marker = hashlib.sha256(summary.encode("utf-8")).hexdigest()
        return f"{cls._COMPACT_ONLY_PREFIX}{marker}]\nImport this conversation history as background context."

    @classmethod
    def request_ids(cls, raw: bytes, *, require_complete=False) -> list[str]:
        """Read the ordered export request IDs for manual re-export checks."""
        if not isinstance(raw, bytes):
            raise TypeError("TRAE chat export must be bytes")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid TRAE chat export JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("requests"), list):
            raise ValueError("unsupported TRAE chat export shape")
        ids = []
        for index, request in enumerate(payload["requests"], 1):
            if not isinstance(request, dict) or not isinstance(request.get("requestId"), str) or not request["requestId"].strip():
                raise ValueError(f"TRAE request {index} has no valid requestId")
            if require_complete:
                state = request.get("modelState")
                result = request.get("result")
                if (request.get("isCanceled") or request.get("responseErrorDetails")
                        or request.get("isHidden") or request.get("shouldBeRemovedOnSend")
                        or (isinstance(result, dict) and result.get("errorDetails"))
                        or (state is not None and (not isinstance(state, dict)
                            or type(state.get("value")) is not int or state["value"] != 1))):
                    raise ValueError(f"TRAE request {index} is not a completed chat turn")
            ids.append(request["requestId"])
        if len(ids) != len(set(ids)):
            raise ValueError("TRAE export contains duplicate requestIds")
        return ids
