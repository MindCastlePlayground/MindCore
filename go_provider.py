"""Minimal, secret-safe OpenCode Go text completion client."""

import json
import os
import re
import urllib.error
import urllib.request


BASE_URL = "https://opencode.ai/inference/go/v1"
_USER_AGENT = "MindCore/1.0 (OpenCode Go client)"


class RateLimited(RuntimeError):
    def __init__(self, retry_after):
        super().__init__("OpenCode Go returned HTTP 429")
        self.retry_after = (int(retry_after) if isinstance(retry_after, str)
                            and re.fullmatch(r"[0-9]{1,9}", retry_after) else None)


def api_key():
    key = os.environ.get("OPENCODE_GO_API_KEY")
    if not key and os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                key, _ = winreg.QueryValueEx(env, "OPENCODE_GO_API_KEY")
        except (OSError, ImportError):
            key = None
    if not isinstance(key, str) or not key.strip():
        raise RuntimeError("OPENCODE_GO_API_KEY is unavailable")
    return key.strip()


def complete(prompt: str, *, model: str, session_id: str, max_tokens: int,
             timeout: float = 120) -> dict:
    """Return {text, model, usage} from OpenCode Go Chat Completions.

    This function sends prompts only to the fixed OpenCode Go endpoint. It does
    not log request or response bodies, credentials, or server error details.
    """
    if not isinstance(prompt, str) or not prompt:
        raise ValueError("prompt must be a non-empty string")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string")
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", session_id):
        raise ValueError("session_id contains unsupported characters")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise ValueError("max_tokens must be a positive integer")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout must be positive")

    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }).encode("utf-8")
    request = urllib.request.Request(
        BASE_URL + "/chat/completions", data=body, method="POST",
        headers={
            "Authorization": "Bearer " + api_key(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
            "x-opencode-session": session_id,
        },
    )
    try:
        # Do not follow redirects: the credential must remain scoped to Go.
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited((exc.headers or {}).get("Retry-After")) from None
        raise RuntimeError(f"OpenCode Go returned HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Avoid exception strings, which can contain URLs or request metadata.
        kind = "timeout" if isinstance(exc, TimeoutError) else "connection failure"
        raise RuntimeError(f"OpenCode Go {kind}") from None
    except (UnicodeError, json.JSONDecodeError):
        raise RuntimeError("OpenCode Go returned invalid JSON") from None

    try:
        choice = data["choices"][0]
        if choice.get('finish_reason') not in (None, 'stop'):
            raise RuntimeError("OpenCode Go response is incomplete")
        text = choice["message"]["content"]
        if not isinstance(text, str):
            raise TypeError
        usage = data.get("usage") or {}
        return {
            "text": text,
            "model": data.get("model", model),
            "usage": {
                "input_tokens": usage.get("prompt_tokens"),
                "output_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
            },
        }
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("OpenCode Go response has an unsupported shape") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
