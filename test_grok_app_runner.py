import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import grok_app_runner


def test_turn_app_serializes_false_defaults_without_mutating_prefix():
    baseline = [{"id": "a", "role": "assistant", "content": "prior"}]
    actual = [dict(baseline[0], isError=False),
              {"role": "user", "marker": "auto_wake", "content": "continue"},
              {"role": "assistant", "isError": False, "content": "new answer"}]
    assert grok_app_runner._turn_reply(actual, baseline, "continue") == "new answer"
    assert "isError" not in baseline[0]
    actual[0]["isError"] = True
    assert grok_app_runner._turn_reply(actual, baseline, "continue") is None
    actual[0].update(isError=False, content="edited")
    assert grok_app_runner._turn_reply(actual, baseline, "continue") is None


class Store:
    def selection(self, identity, model, effort):
        self.selection_result = (identity, model, effort)

    def session(self, identity, value):
        self.saved = value

    def tick(self, identity):
        return False


class GrokRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.project = self.home / 'project'
        self.project.mkdir()
        self.project_id = 'p1'
        self.sid = str(uuid4())
        (self.home / 'projects.json').write_text(json.dumps([
            {'id': self.project_id, 'path': str(self.project), 'trusted': True}
        ]), encoding='utf-8')
        self.messages = []
        self.mode = 'normal'
        self.token = 'synthetic-token-never-logged'
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _json(self, obj, status=200):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                if self.headers.get('Authorization') != 'Bearer ' + outer.token:
                    return self._json({'error': 'auth'}, 401)
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path == '/v1/sessions':
                    outer.prompt = body['prompt']
                    outer.title = body.get('title')
                    outer.sid = str(uuid4())
                    outer.messages = [{'role': 'user', 'content': outer.prompt},
                                      {'role': 'assistant', 'content': 'FULL_SYNTHETIC_ANSWER_' + ('x' * 2300)}]
                    outer._write_session()
                    return self._json({'ok': True, 'status': 'turn_started', 'sessionId': outer.sid})
                if self.path.endswith('/turns'):
                    if outer.mode == 'queued':
                        return self._json({'ok': True, 'status': 'queued', 'sessionId': outer.sid}, 202)
                    outer.prompt = body['prompt']
                    outer.messages.append({'role': 'user', 'content': outer.prompt})
                    outer.messages.append({'role': 'assistant', 'content': 'RESUMED_SYNTHETIC_ANSWER'})
                    outer._write_session()
                    sid = 'wrong-id' if outer.mode == 'wrong-id' else outer.sid
                    return self._json({'ok': True, 'status': 'turn_started', 'sessionId': sid})
                return self._json({}, 404)

            def do_GET(self):
                if self.headers.get('Authorization') != 'Bearer ' + outer.token:
                    return self._json({'error': 'auth'}, 401)
                return self._json({'id': outer.sid, 'projectId': outer.project_id, 'status': 'idle',
                                   'lastAssistantMessage': 'TRUNCATED PREVIEW'})

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        (self.home / 'session-api.json').write_text(json.dumps({
            'url': f'http://127.0.0.1:{self.server.server_port}', 'token': self.token, 'pid': 1
        }), encoding='utf-8')

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def _write_session(self):
        (self.home / 'sessions').mkdir(exist_ok=True)
        d = self.home / 'sessions' / self.sid
        d.mkdir(exist_ok=True)
        (d / 'messages.json').write_text(json.dumps(self.messages), encoding='utf-8')
        (self.home / 'sessions_index.json').write_text(json.dumps([
            {'id': self.sid, 'projectId': self.project_id, 'title': 'synthetic', 'modelId': 'app-model'}
        ]), encoding='utf-8')

    def _job(self, **updates):
        job = {'job_id': 'job-synthetic', 'agent': 'grok-app', 'profile': {'transport': 'grok-app'},
               'prompt': 'SYNTHETIC_MARKER_PROMPT', 'text_only': True, 'timeout': 2,
               'project_id': self.project_id, 'cwd': str(self.project)}
        job.update(updates)
        return job

    def test_new_session_uses_full_messages_not_preview(self):
        store = Store()
        reply = grok_app_runner.run(self._job(), store, self.home)
        self.assertEqual(store.selection_result, ('job-synthetic', 'app-model', None))
        self.assertIsNone(self.title)
        self.assertEqual(reply[0], 'completed')
        self.assertEqual(reply[1], 'FULL_SYNTHETIC_ANSWER_' + 'x' * 2300)

    def test_delegated_title_uses_only_task_headline(self):
        job = self._job(text_only=False, prompt='Review merge\n\nHistorical context')
        self.assertEqual(grok_app_runner.run(job, Store(), self.home)[0], 'completed')
        self.assertEqual(self.title, 'Review merge')
        self.assertTrue(self.prompt.startswith(job['prompt'] + '\n'))
        self.assertIn('Do not delegate again.', self.prompt)
        self.assertEqual(grok_app_runner.run({**job, 'title': 'My task'}, Store(), self.home)[0], 'completed')
        self.assertEqual(self.title, 'My task')

    def test_runner_dispatch_uses_cwd_and_rejects_model_and_wrong_project(self):
        from agent_runner import Runner
        job = self._job()
        del job['project_id']
        job['profile'] = Runner.profile('grok-app', Runner.DEFAULTS['grok-app'])
        with patch('grok_app.GrokAppHistory.default_home', return_value=self.home):
            self.assertEqual(Runner.run(job, Store())[0], 'completed')
            for options in ({'model': 'opencode-go/kimi-k3'}, {'cwd': str(self.home)},
                            {'resume_session': self.sid, 'cwd': str(self.home)}):
                with self.assertRaises(grok_app_runner.GrokAppRunError):
                    Runner.run({**job, **options}, Store())
            self.assertEqual(len(self.messages), 2)

    def test_queued_prompt_never_returns_a_stale_answer(self):
        self.messages = [{'role': 'user', 'content': self._job()['prompt']},
                         {'role': 'assistant', 'content': 'PREVIOUS'}]
        self._write_session()
        self.mode = 'queued'
        result = grok_app_runner.run(self._job(resume_session=self.sid, timeout=0.5), Store(), self.home)
        self.assertEqual(result[:2], ('failed', ''))
        self.assertIn('queued', result[2])

    def test_wrong_turn_or_rewritten_journal_is_not_success(self):
        old = [{'role': 'assistant', 'content': 'first'}]
        user = {'role': 'user', 'content': 'ask'}
        answer = {'role': 'assistant', 'content': 'reply'}
        for rows in ([answer, user, answer], [*old, user, answer, user], [*old, answer]):
            self.assertIsNone(grok_app_runner._turn_reply(rows, old, 'ask'))

    def test_resume_requires_exact_prompt_and_correct_id(self):
        self._write_session()
        with patch('grok_app.GrokAppHistory.project', return_value=self.project), \
             patch('grok_app.GrokAppHistory.messages', side_effect=lambda *_: list(self.messages)):
            result = grok_app_runner.run(self._job(resume_session=self.sid), Store(), self.home)
        self.assertEqual(result[0], 'completed')
        self.assertEqual(result[1], 'RESUMED_SYNTHETIC_ANSWER')

    def test_untrusted_project_rejected(self):
        (self.home / 'projects.json').write_text(json.dumps([
            {'id': self.project_id, 'path': str(self.project), 'trusted': False}
        ]), encoding='utf-8')
        with self.assertRaises(grok_app_runner.GrokAppRunError):
            grok_app_runner.run(self._job(), Store(), self.home)

    def test_non_loopback_url_rejected(self):
        (self.home / 'session-api.json').write_text(json.dumps({'url': 'http://localhost:1234', 'token': self.token}))
        with self.assertRaises(grok_app_runner.GrokAppRunError):
            grok_app_runner.run(self._job(), Store(), self.home)

    def test_resume_mismatched_id_rejected(self):
        self._write_session()
        self.mode = 'wrong-id'
        with patch('grok_app.GrokAppHistory.project', return_value=self.project), \
             patch('grok_app.GrokAppHistory.messages', side_effect=lambda *_: list(self.messages)):
            with self.assertRaises(grok_app_runner.GrokAppRunError):
                grok_app_runner.run(self._job(resume_session=self.sid), Store(), self.home)


if __name__ == '__main__':
    unittest.main()
