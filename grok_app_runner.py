"""Conservative runner for Grok App's documented loopback session API."""
import json
import threading
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid5, NAMESPACE_URL

from agent_runner import AgentError, Runner
from grok_app import GrokAppHistory


_locks_guard = threading.Lock()
_session_locks = {}


class GrokAppRunError(AgentError):
    pass


def _safe_json(path):
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise GrokAppRunError('Grok App session-api.json is unavailable')
    try:
        value = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        raise GrokAppRunError('Grok App session-api.json is invalid') from None
    if not isinstance(value, dict):
        raise GrokAppRunError('Grok App session-api.json is invalid')
    return value


def _endpoint(home):
    cfg = _safe_json(Path(home) / 'session-api.json')
    url, token = cfg.get('url'), cfg.get('token')
    try:
        parts = urlsplit(url)
        port = parts.port
    except (TypeError, ValueError):
        parts, port = None, None
    if (not parts or parts.scheme != 'http' or parts.hostname != '127.0.0.1' or
            parts.username or parts.password or parts.query or parts.fragment or
            parts.path not in ('', '/') or not port or not isinstance(token, str) or not token):
        raise GrokAppRunError('Grok App API must use its authenticated 127.0.0.1 endpoint')
    return port, token


def _request(port, token, method, path, payload=None, timeout=10):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    conn = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        status = response.status
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise GrokAppRunError('Grok App API response is too large')
        if status < 200 or status >= 300:
            raise GrokAppRunError(f'Grok App API returned HTTP {status}')
        try:
            value = json.loads(data.decode('utf-8'))
        except (UnicodeError, ValueError):
            raise GrokAppRunError('Grok App API returned invalid JSON') from None
        if not isinstance(value, dict):
            raise GrokAppRunError('Grok App API returned an invalid response')
        return value
    except GrokAppRunError:
        raise
    except (OSError, HTTPException, ValueError):
        raise GrokAppRunError('Grok App loopback request failed or timed out') from None
    finally:
        conn.close()


def _projects(home):
    try:
        data = json.loads((Path(home) / 'projects.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        raise GrokAppRunError('Grok App project registry is unavailable or invalid') from None
    if not isinstance(data, list) or not all(isinstance(p, dict) for p in data):
        raise GrokAppRunError('Grok App project registry is invalid')
    return data


def _trusted_project(home, project_id):
    if not isinstance(project_id, str) or not project_id:
        raise GrokAppRunError('需要已登记的 Grok App 项目')
    matches = [p for p in _projects(home) if p.get('id') == project_id]
    if len(matches) != 1 or matches[0].get('trusted') is not True:
        raise GrokAppRunError('Grok App project is not uniquely registered as trusted')
    p = matches[0]
    if p.get('ssh') or p.get('sshHost') or p.get('sshAlias') or p.get('remote'):
        raise GrokAppRunError('Remote Grok App projects are not supported')
    root = p.get('path')
    if not isinstance(root, str) or not Path(root).is_absolute() or not Path(root).is_dir():
        raise GrokAppRunError('Grok App trusted project path is unavailable')
    return Path(root).resolve()


def _text(msg):
    if not isinstance(msg, dict) or msg.get('role') not in ('user', 'assistant'):
        return None
    content = msg.get('content')
    return content if isinstance(content, str) else None


def _turn_reply(rows, baseline, prompt):
    # The native store serializes a missing isError field as false on append.
    def prefix(items):
        return [{'isError': False, **row} for row in items]
    if not isinstance(rows, list) or prefix(rows[:len(baseline)]) != prefix(baseline):
        return None
    delta = rows[len(baseline):]
    user_positions = [i for i, row in enumerate(delta)
                      if isinstance(row, dict) and row.get('role') == 'user' and _text(row) == prompt]
    if len(user_positions) != 1:
        return None
    start = user_positions[0]
    if any(isinstance(row, dict) and row.get('role') == 'user' for row in delta[start + 1:]):
        return None
    answers = []
    for row in delta[start + 1:]:
        if row.get('isError'):
            return None
        text = _text(row)
        if (text is not None and row.get('role') == 'assistant' and not row.get('isError')
                and not row.get('marker') and text.strip()):
            answers.append(text)
    return '\n'.join(answers) if answers else None


def _lock(key):
    with _locks_guard:
        return _session_locks.setdefault(key, threading.Lock())


def run(job, store, home=None):
    """Run a single prompt; returns Runner-compatible (status, reply, reason)."""
    identity = job['job_id']
    if job.get('model'):
        raise GrokAppRunError('Grok App 只使用应用内模型，无法指定 model 或注入 Go')
    if not job.get('cwd') or not Path(job['cwd']).is_dir():
        raise GrokAppRunError('需要已存在的工作目录')
    cwd = Path(job['cwd']).resolve()
    idempotency_key = 'mc-' + uuid5(NAMESPACE_URL, 'mindcore:job:' + str(identity)).hex
    prompt = Runner.prompt(job)
    if not isinstance(prompt, str) or not prompt.strip():
        raise GrokAppRunError('Prompt must be non-empty text')
    home = Path(home) if home is not None else GrokAppHistory.default_home()
    port, token = _endpoint(home)
    timeout = job.get('timeout', 120)
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        timeout = 120
    deadline = time.monotonic() + min(float(timeout), 1800)
    session_id = job.get('resume_session')
    creating = not bool(session_id)
    if creating:
        project_id = job.get('project_id')
        if project_id is None:
            matches = [p for p in _projects(home) if isinstance(p.get('path'), str)
                       and Path(p['path']).is_absolute() and Path(p['path']).resolve() == cwd]
            if len(matches) != 1:
                raise GrokAppRunError('请使用 Grok App 中唯一登记并已信任的项目目录')
            project_id = matches[0].get('id')
        project = _trusted_project(home, project_id)
        worktree = job.get('worktree_path')
        if cwd != project:
            if not isinstance(worktree, str) or Path(worktree).resolve() != cwd:
                raise GrokAppRunError('A worktree must be explicitly tied to the trusted project')
        payload = {'projectId': project_id, 'prompt': prompt, 'idempotencyKey': idempotency_key,
                   'source': 'mindcore'}
        if job.get('title'):
            payload['title'] = str(job['title'])[:200]
        elif not job.get('text_only') and not job.get('wake_notification'):
            # Keep the paired CLI message untouched. The App otherwise lists
            # each delegated session as "New chat".
            payload['title'] = job['prompt'].strip().split('\n', 1)[0].strip()[:80]
        if cwd != project:
            payload['worktreePath'] = str(cwd)
        result = _request(port, token, 'POST', '/v1/sessions', payload, min(20, max(.1, deadline-time.monotonic())))
        session_id = result.get('sessionId')
        try:
            GrokAppHistory._id(session_id)
        except ValueError:
            raise GrokAppRunError('Grok App did not return a session ID') from None
        if result.get('status') not in ('turn_started', 'queued') or result.get('ok') is not True:
            raise GrokAppRunError('Grok App did not accept the new session turn')
        baseline = []
    else:
        try:
            entry = GrokAppHistory.entry(home, session_id)
            project_id = entry.get('projectId')
            _trusted_project(home, project_id)
            actual = GrokAppHistory.project(home, session_id)
            if actual is None or not actual.is_absolute() or actual.resolve() != cwd:
                raise GrokAppRunError('Grok App 会话工作目录与本次委派不符')
            baseline = GrokAppHistory.messages(home, session_id)
        except GrokAppRunError:
            raise
        except Exception:
            raise GrokAppRunError('Grok App session could not be safely verified') from None
        key = (str(home.resolve()), session_id)
        lock = _lock(key)
        if not lock.acquire(blocking=False):
            raise GrokAppRunError('A turn is already being observed for this Grok App session')
        try:
            result = _request(port, token, 'POST', f'/v1/sessions/{session_id}/turns',
                              {'prompt': prompt, 'idempotencyKey': idempotency_key},
                              min(20, max(.1, deadline-time.monotonic())))
            if result.get('sessionId') != session_id:
                raise GrokAppRunError('Grok App returned a mismatched session ID')
            if result.get('status') not in ('turn_started', 'queued') or result.get('ok') is not True:
                raise GrokAppRunError('Grok App did not accept the session turn')
        except BaseException:
            lock.release()
            raise

    key = (str(home.resolve()), session_id)
    if creating:
        lock = _lock(key)
        if not lock.acquire(blocking=False):
            return 'failed', '', 'A turn is already being observed for this Grok App session'
    try:
        store.session(identity, session_id)
        while time.monotonic() < deadline:
            try:
                if store.tick(identity):
                    return 'cancelled', '', '等待已停止；Grok App 中已投递的提示可能仍会排队或继续运行'
                state = _request(port, token, 'GET', '/v1/sessions/' + session_id,
                                 timeout=min(5, max(.1, deadline-time.monotonic())))
                if state.get('id') != session_id or state.get('projectId') != project_id:
                    raise GrokAppRunError('Grok App returned a mismatched session ID')
                status = state.get('status')
                if status == 'error':
                    return 'failed', '', 'Grok App reported an error for this turn'
                if status == 'needs_input':
                    return 'failed', '', 'Grok App is waiting for user input'
                if status == 'idle':
                    actual = GrokAppHistory.project(home, session_id)
                    if actual is None or actual.resolve() != cwd:
                        raise GrokAppRunError('Grok App 返回的会话工作目录与委派不符')
                    rows = GrokAppHistory.messages(home, session_id)
                    answer = _turn_reply(rows, baseline, prompt)
                    if answer:
                        model = state.get('modelId') or GrokAppHistory.entry(home, session_id).get('modelId')
                        if isinstance(model, str) and model and hasattr(store, 'selection'):
                            store.selection(identity, model, None)
                        return 'completed', answer, 'Grok App local session API turn completed'
            except GrokAppRunError:
                raise
            except (FileNotFoundError, json.JSONDecodeError):
                # A partial write while the app is persisting messages is retried until timeout.
                pass
            time.sleep(min(.25, max(0, deadline-time.monotonic())))
        return 'failed', '', 'Grok App turn timed out; an accepted queued prompt may still run later'
    finally:
        lock.release()
