"""Process-scoped OpenCode Go injection for Kimi Code ACP sessions."""

from contextlib import contextmanager
from pathlib import Path

from go_provider import BASE_URL, api_key


GO_PREFIX = "opencode-go/"
KIMI_ENV_MODEL_ID = "__kimi_env_model__"


@contextmanager
def inject(profile: dict, job: dict, *, model: str):
    """Yield copies of a Kimi ACP profile/job configured for OpenCode Go.

    Kimi Code 2.x supports KIMI_MODEL_* environment overrides. The API key
    stays in the child process environment; no config, argv, or file receives
    its value. The caller continues the existing `resume_session` unchanged.
    """
    command = Path(str(profile.get("command", ""))).stem.lower()
    if profile.get("transport") != "acp" or command != "kimi":
        raise ValueError("OpenCode Go injection requires the Kimi Code ACP profile")
    if not isinstance(model, str) or not model.startswith(GO_PREFIX):
        raise ValueError("model must use opencode-go/<model-id>")
    model_id = model[len(GO_PREFIX):]
    if not model_id or "/" in model_id or any(char.isspace() for char in model_id):
        raise ValueError("model must use opencode-go/<model-id>")
    session_id = job.get("resume_session") or job.get("job_id")
    if not isinstance(session_id, str) or not session_id or any(c in session_id for c in "\r\n"):
        raise ValueError("Kimi Go continuation requires a stable resume_session ID")

    key = api_key()
    variables = {
        "KIMI_MODEL_NAME": model_id,
        "KIMI_MODEL_PROVIDER_TYPE": "openai",
        "KIMI_MODEL_BASE_URL": BASE_URL,
        "KIMI_MODEL_API_KEY": key,
        "KIMI_MODEL_MAX_CONTEXT_SIZE": "262144",
        "KIMI_MODEL_CAPABILITIES": "tool_use,thinking",
        "KIMI_CODE_CUSTOM_HEADERS": f"x-opencode-session: {session_id}",
        "KIMI_DISABLE_TELEMETRY": "1",
    }
    configured_profile = dict(profile)
    configured_profile["env"] = {**profile.get("env", {}), **variables}
    allowed = list(profile.get("inherit_env", ()))
    for name in variables:
        if name not in allowed:
            allowed.append(name)
    configured_profile["inherit_env"] = allowed
    # Kimi Code 2.3.1 exposes its env-defined model under this ACP config ID.
    configured_job = {**job, "profile": configured_profile, "model": KIMI_ENV_MODEL_ID}
    try:
        yield configured_profile, configured_job
    finally:
        # Drop our last reference to the process-only credential on scope exit.
        variables["KIMI_MODEL_API_KEY"] = ""
        configured_profile["env"].pop("KIMI_MODEL_API_KEY", None)
        key = ""
