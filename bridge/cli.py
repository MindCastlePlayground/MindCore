import argparse
import json
import os
import sys
from pathlib import Path

from . import DEFAULT_HOME
from .app_keys import Field
from .control import Control
from .endpoints import ClaudeEndpoint, CodexEndpoint
from .keys import Files, Key, Side, Wire
from .store import Store


class CLI:
    def __init__(self, parser=None):
        self.parser = parser or argparse.ArgumentParser(prog='python -m bridge')
        self.parser.add_argument('--home', default=str(DEFAULT_HOME))
        cmds = self.parser.add_subparsers(dest='bridge_action', required=True)
        bind = cmds.add_parser(Field.BIND)
        bind.add_argument('--codex-pipe')
        bind.add_argument('--codex-thread')
        bind.add_argument('--claude-session')
        bind.add_argument('--claude-home', default=str(Path.home() / Files.CLAUDE))
        cmds.add_parser(Field.DOCTOR)
        cmds.add_parser(Field.STATUS)
        cmds.add_parser(Field.RESET)
        ask = cmds.add_parser(Field.ASK)
        ask.add_argument('--to', required=True, choices=(Side.CLAUDE, Side.CODEX))
        self._input(ask)
        ask.add_argument('--timeout', type=float)
        dlg = cmds.add_parser(Field.DIALOGUE)
        dlg.add_argument('--first', required=True, choices=(Side.CLAUDE, Side.CODEX))
        self._input(dlg)
        dlg.add_argument('--timeout', type=float)
        dlg.add_argument('--max-turns', type=int)

    @staticmethod
    def _input(parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument('--text')
        group.add_argument('--file')

    def run(self, argv=None):
        return self.execute(self.parser.parse_args(argv))

    def execute(self, args):
        action = args.bridge_action
        if getattr(args, Field.TIMEOUT, None) is not None and args.timeout <= 0:
            self.parser.error('--timeout must be positive')
        if getattr(args, Field.MAX_TURNS, None) is not None and args.max_turns < 1:
            self.parser.error('--max-turns must be positive')
        store = Store(args.home)
        try:
            if action == Field.BIND:
                pair = self._pair(args)
                ctrl = Control(args.home, {})
                ctrl.bind(pair)
                self._print({Field.BOUND: True})
                return 0
            ctrl = Control(args.home, {})
            if action == Field.DOCTOR:
                report = ctrl.doctor()
                self._print(report)
                if not ctrl.reachable(report):
                    return 2
            elif action == Field.STATUS:
                self._print(ctrl.status())
            elif action == Field.RESET:
                ctrl.reset()
                self._print({Key.STATUS: Field.IDLE})
            elif action == Field.ASK:
                ctrl.ask(args.to, self._text(args), args.timeout)
                self._print(ctrl.status())
            elif action == Field.DIALOGUE:
                ctrl.dialogue(args.first, self._text(args), args.timeout, args.max_turns)
                self._print(ctrl.status())
            return 0
        except KeyboardInterrupt:
            return 130
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            print(str(exc), file=sys.stderr)
            return 2

    def _pair(self, args):
        if args.claude_session and not (args.codex_pipe or args.codex_thread):
            return {Key.CLAUDE_SESSION: args.claude_session, Key.CLAUDE_HOME: args.claude_home}
        pipe = args.codex_pipe or os.environ.get(Wire.PIPE_ENV)
        thread = args.codex_thread or os.environ.get(Wire.THREAD_ENV)
        if (args.codex_pipe or args.codex_thread) and not args.claude_session:
            if not pipe or not thread:
                raise ValueError('请提供 Codex 的 pipe 和 thread')
            return {Key.CODEX_PIPE: pipe, Key.CODEX_THREAD: thread}
        sess = args.claude_session or self._session(args.claude_home)
        if not pipe or not thread or not sess:
            raise ValueError('Codex pipe/thread or unique Claude session not found')
        return {Key.CODEX_PIPE: pipe, Key.CODEX_THREAD: thread,
                Key.CLAUDE_SESSION: sess, Key.CLAUDE_HOME: args.claude_home}

    def _session(self, home):
        found = []
        for path in (Path(home) / Files.SESSIONS).glob('*.json'):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if data.get(Key.ENTRY) == Wire.ENTRY and isinstance(data.get(Key.SID), str):
                pair = {Key.CLAUDE_SESSION: data[Key.SID], Key.CLAUDE_HOME: home}
                if ClaudeEndpoint(pair).probe().get(Field.OWNER):
                    found.append(data[Key.SID])
        found = list(dict.fromkeys(found))
        if len(found) != 1:
            raise ValueError('Claude Desktop active session is not unique; pass --claude-session')
        return found[0]

    @staticmethod
    def _text(args):
        return args.text if args.text is not None else Path(args.file).read_text(encoding='utf-8')

    @staticmethod
    def _print(data):
        data = {key: val for key, val in data.items() if key != Field.MARK}
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
