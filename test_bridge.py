import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.app_keys import Field
from bridge.cli import CLI
from bridge.control import Control
from bridge.endpoints import ClaudeEndpoint, CodexEndpoint
from bridge.keys import Action, Key, Side, Wire
from bridge.models import AgentMessage, BridgeError
from bridge.store import Store
from bridge.wire_keys import Claude, Files, Native


class FakeEndpoint:
    def __init__(self, messages=(), send_error=None):
        self.messages = list(messages)
        self.send_error = send_error
        self.sent = []
        self.marks = 0

    def mark(self):
        self.marks += 1
        return {Files.MARK_IDS: []}

    def send(self, text):
        self.sent.append(text)
        if self.send_error:
            raise self.send_error

    def poll(self, mark):
        messages, self.messages = self.messages, []
        return messages


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.codex = FakeEndpoint()
        self.claude = FakeEndpoint()
        self.control = Control(self.temp.name, {Side.CODEX: self.codex, Side.CLAUDE: self.claude})
        self.control.store.lock_on = lambda: None
        self.control.store.lock_off = lambda: None

    @staticmethod
    def frame(request, action, text):
        data = json.dumps({Key.REQUEST: request, Key.ACTION: action, Key.TEXT: text})
        return f'{Wire.OPEN}{data}{Wire.CLOSE}'

    def test_parse_ignores_malformed_wrong_id_and_invalid_shapes(self):
        expected = self.frame('right', Action.DONE, 'complete')
        payload = (f'{Wire.OPEN}not-json{Wire.CLOSE}'
                   + self.frame('wrong', Action.DONE, 'stale')
                   + f'{Wire.OPEN}' + json.dumps({Key.REQUEST: 'right', Key.ACTION: 'unknown', Key.TEXT: 'x'}) + f'{Wire.CLOSE}'
                   + f'{Wire.OPEN}' + json.dumps({Key.REQUEST: 'right', Key.ACTION: Action.DONE, Key.TEXT: 4}) + f'{Wire.CLOSE}'
                   + expected)
        self.assertEqual(self.control._parse(payload, 'right'), (Action.DONE, 'complete'))
        self.assertIsNone(self.control._parse(self.frame('old', Action.DONE, 'stale'), 'right'))

    def test_ask_dispatches_once_and_records_done(self):
        self.claude.messages.append(AgentMessage('m1', self.frame('placeholder', Action.DONE, 'ok')))

        def reply_for_current(mark):
            state = self.control.status()
            rid = state[Key.ID]
            return [AgentMessage('m1', self.frame(rid, Action.DONE, 'ok'))]

        self.claude.poll = reply_for_current
        with patch('bridge.control.time.sleep'):
            self.control.ask(Side.CLAUDE, 'task', timeout=2)
        state = self.control.status()
        self.assertEqual(state[Key.STATUS], Field.DONE)
        self.assertEqual(len(self.claude.sent), 1)
        self.assertIn('task', self.claude.sent[0])
        self.assertIn(ProtocolText.ASK, self.claude.sent[0])

    def test_dialogue_forwards_reply_then_done(self):
        self.claude.poll = lambda mark: [AgentMessage('c1', self.frame(self.control.status().get(Key.ID), Action.REPLY, 'handoff'))]
        self.codex.poll = lambda mark: [AgentMessage('d1', self.frame(self.control.status().get(Key.ID), Action.DONE, 'finished'))]
        with patch('bridge.control.time.sleep'):
            self.control.dialogue(Side.CLAUDE, 'pair task', timeout=3, max_turns=3)
        state = self.control.status()
        self.assertEqual(state[Key.STATUS], Field.DONE)
        self.assertEqual(state[Field.TURN], 2)
        self.assertEqual(len(self.claude.sent), 1)
        self.assertEqual(len(self.codex.sent), 1)
        self.assertIn('handoff', self.codex.sent[0])
        self.assertTrue(self.codex.sent[0].splitlines()[-1].startswith(ProtocolText.DIALOGUE))

    def test_error_is_terminal(self):
        self.claude.poll = lambda mark: [AgentMessage('m1', self.frame(self.control.status().get(Key.ID), Action.ERROR, 'failed'))]
        with patch('bridge.control.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                self.control.ask(Side.CLAUDE, 'task', timeout=2)
        self.assertEqual(self.control.status()[Key.STATUS], Field.ERROR)

    def test_send_uncertainty_is_not_retried_and_blocks_new_request(self):
        self.claude.send_error = OSError('offline mock')
        with self.assertRaisesRegex(RuntimeError, 'no automatic retry'):
            self.control.ask(Side.CLAUDE, 'task')
        self.assertEqual(len(self.claude.sent), 1)
        self.assertEqual(self.control.status()[Key.STATUS], Field.UNCERTAIN)
        with self.assertRaisesRegex(RuntimeError, 'reset explicitly'):
            self.control.ask(Side.CLAUDE, 'again')
        self.assertEqual(len(self.claude.sent), 1)

    def test_store_active_recognizes_only_inflight_statuses(self):
        for status in (Field.DISPATCHING, Field.WAITING, Field.UNCERTAIN):
            self.control.store.write(self.control.store.state, {Key.STATUS: status})
            self.assertIsNotNone(self.control.store.active())
        self.control.store.write(self.control.store.state, {Key.STATUS: Field.DONE})
        self.assertIsNone(self.control.store.active())

    def test_ask_keyboard_interrupt_cancels_before_unlock(self):
        self.claude.send_error = KeyboardInterrupt()
        self.control.store.lock_off = lambda: self.assertEqual(self.control.status()[Key.STATUS], Field.CANCELLED)
        with self.assertRaises(KeyboardInterrupt):
            self.control.ask(Side.CLAUDE, 'task')

    def test_ask_poll_keyboard_interrupt_cancels_before_unlock(self):
        self.claude.poll = lambda mark: (_ for _ in ()).throw(KeyboardInterrupt())
        self.control.store.lock_off = lambda: self.assertEqual(self.control.status()[Key.STATUS], Field.CANCELLED)
        with patch('bridge.control.time.sleep'):
            with self.assertRaises(KeyboardInterrupt):
                self.control.ask(Side.CLAUDE, 'task')

    def test_dialogue_send_keyboard_interrupt_cancels_before_unlock(self):
        self.claude.send_error = KeyboardInterrupt()
        self.control.store.lock_off = lambda: self.assertEqual(self.control.status()[Key.STATUS], Field.CANCELLED)
        with self.assertRaises(KeyboardInterrupt):
            self.control.dialogue(Side.CLAUDE, 'task')

    def test_dialogue_poll_keyboard_interrupt_cancels_before_unlock(self):
        self.claude.poll = lambda mark: (_ for _ in ()).throw(KeyboardInterrupt())
        self.control.store.lock_off = lambda: self.assertEqual(self.control.status()[Key.STATUS], Field.CANCELLED)
        with patch('bridge.control.time.sleep'):
            with self.assertRaises(KeyboardInterrupt):
                self.control.dialogue(Side.CLAUDE, 'task')


class EndpointTests(unittest.TestCase):
    def test_codex_send_rejects_inner_failure(self):
        endpoint = CodexEndpoint({Key.CODEX_PIPE: 'mock', Key.CODEX_THREAD: 'thread'})
        with patch.object(endpoint, '_read', return_value={}), patch('bridge.endpoints.Pipe.call', return_value={Native.SUCCESS: False}):
            with self.assertRaises(BridgeError):
                endpoint.send('hello')

    def test_codex_send_accepts_inner_success(self):
        endpoint = CodexEndpoint({Key.CODEX_PIPE: 'mock', Key.CODEX_THREAD: 'thread'})
        with patch.object(endpoint, '_read', return_value={}), patch('bridge.endpoints.Pipe.call', return_value={Native.SUCCESS: True}) as call:
            endpoint.send('hello')
        self.assertEqual(call.call_args.args[2], Native.SEND)

    def test_cli_status_interrupt_preserves_existing_active_state(self):
        with tempfile.TemporaryDirectory() as home:
            store = Store(home)
            active = {Key.ID: 'existing', Key.STATUS: Field.WAITING}
            store.write(store.state, active)
            with patch('bridge.cli.Control', side_effect=KeyboardInterrupt()), patch.object(Store, 'read', wraps=store.read):
                self.assertEqual(CLI().run(['--home', home, 'status']), 130)
            self.assertEqual(store.read(store.state), active)

    def test_codex_poll_filters_non_agent_and_seen_messages(self):
        endpoint = CodexEndpoint({Key.CODEX_PIPE: 'mock', Key.CODEX_THREAD: 'thread'})
        data = {Native.TURNS: [{Native.ITEMS: [
            {Native.TYPE: Native.AGENT, Native.ID_FIELD: 'old', Native.TEXT: 'seen'},
            {Native.TYPE: 'userMessage', Native.ID_FIELD: 'u1', Native.TEXT: 'ignore'},
            {Native.TYPE: Native.AGENT, Native.ID_FIELD: 'new', Native.TEXT: 'fresh'},
        ]}]}
        mark = {Files.MARK_IDS: [endpoint._finger('old', 'seen')]}
        with patch.object(endpoint, '_read', return_value=data):
            got = endpoint.poll(mark)
        self.assertEqual(got, [AgentMessage('new', 'fresh')])
        self.assertEqual(len(mark[Files.MARK_IDS]), 2)

    def test_claude_poll_reads_complete_assistant_text_and_advances_offset(self):
        with tempfile.TemporaryDirectory() as home:
            project = Path(home) / Claude.SESSION_PROJECT / 'project'
            project.mkdir(parents=True)
            log = project / ('session' + Claude.JSONL)
            row = {Claude.TYPE_FIELD: Claude.ASSISTANT_VALUE, Claude.UUID_FIELD: 'a1',
                   Claude.MESSAGE_FIELD: {Claude.ROLE_FIELD: Claude.ASSISTANT_VALUE,
                                          Claude.CONTENT_FIELD: [{Claude.TYPE_FIELD: Claude.TEXT_VALUE, Claude.TEXT_VALUE: 'hello'},
                                                                 {Claude.TYPE_FIELD: Claude.TEXT_VALUE, Claude.TEXT_VALUE: ' world'}]}}
            encoded = (json.dumps(row) + '\n').encode()
            log.write_bytes(encoded + b'{"partial":')
            endpoint = object.__new__(ClaudeEndpoint)
            endpoint._home = Path(home)
            endpoint._sid = 'session'
            mark = {Files.MARK_OFFSETS: {}, Files.MARK_IDS: []}
            self.assertEqual(endpoint.poll(mark), [AgentMessage('a1', 'hello world')])
            self.assertEqual(mark[Files.MARK_OFFSETS][str(log)], len(encoded))
            with log.open('ab') as stream:
                stream.write(b'"ignored":true}\n')
            self.assertEqual(endpoint.poll(mark), [])


class ProtocolText:
    ASK = '本次为单次问答'
    DIALOGUE = '本次为两方协作'


if __name__ == '__main__':
    unittest.main()
