"""Conservative reader for one chat selected from Gemini Apps Takeout JSON."""

from __future__ import annotations

import io
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


_CHAT_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


def _chat_id(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.netloc.lower() != "gemini.google.com"
                or parsed.username is not None or parsed.password is not None):
            return None
        match = re.fullmatch(r"/app/(?:c/)?([^/]+)", parsed.path)
        if match and _CHAT_ID.fullmatch(match.group(1)):
            return match.group(1)
    except (ValueError, AttributeError):
        pass
    return None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("non-JSON number")


def _array_objects(raw):
    if not isinstance(raw, bytes):
        raise TypeError("Gemini Takeout input must be bytes")
    with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as stream:
        yield from _activities(stream)


def _activities(stream):
    """Keep at most a read buffer and the current activity while scanning a valid array."""
    size = 64 * 1024
    text, pos = "", 0
    whitespace = re.compile(r"[ \t\r\n]*")

    def peek():
        nonlocal text, pos
        while True:
            pos = whitespace.match(text, pos).end()
            if pos < len(text):
                return text[pos]
            text, pos = stream.read(size), 0
            if not text:
                return ""

    try:
        decoder = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if peek() != "[":
            raise ValueError
        pos += 1
        while peek() != "]":
            if text[pos:pos + 1] != "{":
                raise ValueError
            while True:
                try:
                    obj, end = decoder.raw_decode(text, pos)
                    break
                except json.JSONDecodeError:
                    # A single activity can be larger than a block. Retry with a
                    # growing buffer, retaining escaped strings and CRLF exactly.
                    more = stream.read(max(size, len(text) - pos))
                    if not more:
                        raise
                    text, pos = text[pos:] + more, 0
            yield obj, text[pos:end].encode("utf-8")
            pos = end
            delimiter = peek()
            if delimiter == "]":
                break
            if delimiter != ",":
                raise ValueError
            pos += 1
            if peek() != "{":
                raise ValueError
        pos += 1
        if peek():
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("invalid Gemini Takeout activity array") from None


class GeminiTakeout:
    @classmethod
    def select(cls, raw: bytes, chat: str) -> bytes:
        return cls._select(_array_objects(raw), chat)

    @classmethod
    def select_file(cls, path: Path, chat: str) -> bytes:
        before = path.stat()
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            selected = cls._select(_activities(stream), chat)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Gemini Takeout 文件仍在写入，请等待导出完成")
        return selected

    @staticmethod
    def _select(objects, chat):
        if not isinstance(chat, str) or not _CHAT_ID.fullmatch(chat):
            raise ValueError("invalid Gemini chat ID")
        chosen = []
        for obj, original in objects:
            identity = _chat_id(obj.get("titleUrl"))
            if identity == chat:
                chosen.append(original)
        if not chosen:
            raise ValueError("Gemini chat was not found in Takeout export")
        return b"[" + b",".join(chosen) + b"]"

    @classmethod
    def parse(cls, raw: bytes, native_hint=None):
        items = list(_array_objects(raw))
        if not items:
            raise ValueError("Gemini Takeout contains no conversation activities")
        urls = [_chat_id(obj.get("titleUrl")) for obj, _ in items]
        if any(identity is None for identity in urls) or len(set(urls)) != 1:
            raise ValueError("Gemini Takeout must contain exactly one linked conversation")
        chat = urls[0]
        identity = "gemini-takeout:" + chat
        if native_hint is not None and native_hint != identity:
            raise ValueError("Gemini Takeout chat ID does not match the requested identity")

        ordered = []
        for index, (obj, _) in enumerate(items):
            timestamp = obj.get("time")
            try:
                if not isinstance(timestamp, str):
                    raise ValueError
                parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                    raise ValueError
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("Gemini Takeout activity has an invalid or timezone-free time") from exc
            ordered.append((parsed_time, index, obj))
        ordered.sort(key=lambda entry: entry[0])
        if any(a[0] == b[0] for a, b in zip(ordered, ordered[1:])):
            raise ValueError("Gemini Takeout activity times are ambiguous")

        rows = []
        for _, index, obj in ordered:
            title = obj.get("title")
            details = obj.get("details")
            safe_html = obj.get("safeHtmlItem")
            has_details = isinstance(details, list)
            has_title = isinstance(title, str) and title.startswith("Prompted ")
            has_html = isinstance(safe_html, str)
            recognized_details = has_details and any(isinstance(item, dict) and item.get("name")
                                                     in ("Request", "Response") for item in details)
            if recognized_details and (has_title or has_html):
                raise ValueError("Gemini Takeout activity has ambiguous message fields")
            if recognized_details:
                req = [item.get("value") for item in details if isinstance(item, dict) and item.get("name") == "Request"]
                resp = [item.get("value") for item in details if isinstance(item, dict) and item.get("name") == "Response"]
                if len(req) != 1 or len(resp) != 1 or not all(isinstance(v, str) and v.strip() for v in (req[0], resp[0])):
                    raise ValueError("Gemini Takeout activity has unrecognized or incomplete details")
                prompt, answer = req[0], resp[0]
            elif has_title:
                if not has_html:
                    raise ValueError("Gemini Takeout activity has unrecognized or incomplete message fields")
                prompt = title[len("Prompted "):]
                answer = _html_text(safe_html)
                if not prompt.strip() or not answer.strip():
                    raise ValueError("Gemini Takeout activity has an empty prompt or response")
            else:
                raise ValueError("Gemini Takeout contains unrecognized or non-conversation activity")
            rows.extend((
                {"id": f"activity-{index + 1}-user", "kind": "message", "role": "user", "text": prompt},
                {"id": f"activity-{index + 1}-assistant", "kind": "message", "role": "assistant", "text": answer},
            ))
        return identity, rows, 0, []


class _VisibleText(HTMLParser):
    BLOCKS = {"p", "div", "li", "ul", "ol", "section", "article", "h1", "h2", "h3", "h4", "tr", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0
        self.pre_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        elif not self.skip and tag in {"pre", "code"}:
            self.pre_depth += 1
            if tag == "pre" and (not self.parts or not self.parts[-1].endswith("\n")):
                self.parts.append("\n")
        elif not self.skip and tag in self.BLOCKS:
            self.parts.append("\n")
        elif not self.skip and tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        elif not self.skip and tag in {"pre", "code"} and self.pre_depth:
            self.pre_depth -= 1
            if tag == "pre" and (not self.parts or not self.parts[-1].endswith("\n")):
                self.parts.append("\n")
        elif not self.skip and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _html_text(value):
    parser = _VisibleText()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts).strip("\r\n")
