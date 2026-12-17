"""Minimal, secret-safe OpenCode Go text completion client."""

import json
import os
import re
import urllib.error
import urllib.request


BASE_URL = "https://opencode.ai/inference/go/v1"
_USER_AGENT = "MindSkiff/1.0 (OpenCode Go client)"
_MODEL_ID = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


def models(job):
    """Return the OpenCode Go model catalog in MindSkiff's agent model shape."""
    agent = job.get("agent")
    cwd = job.get("cwd")
    if not isinstance(agent, str) or not agent or not isinstance(cwd, str) or not cwd:
        raise ValueError("agent and cwd are required for model discovery")
    # These clients use Chat Completions; Codex clients use Responses. OpenCode
    # consumes the provider's native catalog and can expose either protocol.
    protocols = {
        "codex": {"responses"}, "codex-desktop": {"responses"},
        "aider": {"chat-completions"}, "kimi-code": {"chat-completions"},
        "kimi-desktop": {"chat-completions"},
        "opencode": None, "opencode-desktop": None,
    }
    if agent not in protocols:
        raise ValueError("unsupported agent for OpenCode Go model discovery")
    requested_model = job.get("model")
    if requested_model is not None:
        if not isinstance(requested_model, str) or not requested_model.startswith("opencode-go/"):
            raise ValueError("model must use opencode-go/<model-id>")
        model_id = requested_model[len("opencode-go/"):]
        if not _MODEL_ID.fullmatch(model_id):
            raise ValueError("invalid OpenCode Go model ID")
    else:
        model_id = None
    requested_effort = job.get("effort")
    if requested_effort is not None and (not isinstance(requested_effort, str) or not requested_effort):
        raise ValueError("effort must be a non-empty string")

    request = urllib.request.Request(
        BASE_URL + "/models", method="GET",
        headers={"Authorization": "Bearer " + api_key(), "Accept": "application/json",
                 "User-Agent": _USER_AGENT, "x-opencode-session": "mindskiff-model-catalog"},
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"OpenCode Go returned HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        kind = "timeout" if isinstance(exc, TimeoutError) else "connection failure"
        raise RuntimeError(f"OpenCode Go {kind}") from None
    except (UnicodeError, json.JSONDecodeError):
        raise RuntimeError("OpenCode Go returned invalid JSON") from None
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise RuntimeError("OpenCode Go model catalog has an unsupported shape")
    allowed = protocols[agent]
    catalog = {}
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not _MODEL_ID.fullmatch(item["id"]):
            raise RuntimeError("OpenCode Go model catalog has an unsupported shape")
        api = item.get("api")
        if not isinstance(api, dict):
            raise RuntimeError("OpenCode Go model catalog has an unsupported shape")
        if allowed is not None and not any(proto in api for proto in allowed):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            name = item["id"]
        capabilities = item.get("capabilities")
        reasoning = capabilities.get("reasoning") if isinstance(capabilities, dict) else None
        efforts = reasoning.get("effort", []) if isinstance(reasoning, dict) else []
        if not isinstance(efforts, list) or any(not isinstance(level, str) for level in efforts):
            raise RuntimeError("OpenCode Go model catalog has an unsupported shape")
        if isinstance(reasoning, dict) and reasoning.get("supported") is False:
            efforts = []
        catalog[item["id"]] = (name, efforts)
    if not catalog:
        raise RuntimeError("OpenCode Go model catalog is empty for this agent")
    if model_id is not None and model_id not in catalog:
        raise ValueError("requested model is not available to this agent")
    if requested_effort is not None:
        if model_id is None:
            raise ValueError("effort requires a requested model")
        # Kimi's Go catalog does not establish ACP effort support; its ACP
        # catalog remains authoritative.
        if agent in {"kimi-code", "kimi-desktop"}:
            raise ValueError("OpenCode Go catalog cannot confirm Kimi effort support")
        if requested_effort not in catalog[model_id][1]:
            raise ValueError("requested effort is not available for this model")
    result = {
        "agent": agent, "cwd": cwd, "source": "opencode-go",
        "model": {"type": "select", "category": "model",
                  "currentValue": requested_model,
                  "options": [{"value": "opencode-go/" + key, "name": value[0]}
                              for key, value in catalog.items()]},
        "thought_level": None, "model_id": None, "effort": None,
    }
    if agent not in {"kimi-code", "kimi-desktop"}:
        options = catalog[model_id][1] if model_id is not None else []
        result["thought_level"] = {"type": "select", "category": "thought_level",
                                   "currentValue": requested_effort,
                                   "options": [{"value": level, "name": level} for level in options]}
    return result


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
