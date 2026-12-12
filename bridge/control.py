import json
import re
import time
import uuid

from .app_keys import Field, Protocol
from .keys import Action, Key, Side, Wire
from .models import Stopped
from .store import Store
from .endpoints import CodexEndpoint, ClaudeEndpoint


class Control:
    IDENTITIES = {Side.CODEX: Key.CODEX_THREAD, Side.CLAUDE: Key.CLAUDE_SESSION}
    FIELDS = {Side.CODEX: {Key.CODEX_PIPE, Key.CODEX_THREAD},
              Side.CLAUDE: {Key.CLAUDE_SESSION, Key.CLAUDE_HOME}}

    def __init__(self, home, endpoints):
        self.store = Store(home)
        self.ends = endpoints

    @classmethod
    def bound_id(cls, home, side):
        store = Store(home)
        session = store.read(store.pair, {}).get(cls.IDENTITIES[side])
        if not session:
            raise ValueError(f'{side} 尚未绑定，请先运行 bridge bind')
        return session

    @staticmethod
    def reachable(report):
        return bool(report) and all(info.get(Field.REACHABLE if side == Side.CODEX else Field.OWNER)
                                    for side, info in report.items())

    def _connect(self, pair, sides):
        classes = {Side.CODEX: CodexEndpoint, Side.CLAUDE: ClaudeEndpoint}
        for side in sides:
            if not all(isinstance(pair.get(k), str) and pair[k] for k in self.FIELDS[side]):
                raise ValueError(f'{side} 尚未绑定，请先运行 bridge bind')
        self.ends = {side: classes[side](pair) for side in sides}
        return {side: end.probe() for side, end in self.ends.items()}

    def bind(self, pair):
        sides = [side for side, fields in self.FIELDS.items() if fields & pair.keys()]
        if not sides or set(pair) != set().union(*(self.FIELDS[side] for side in sides)):
            raise ValueError('binding fields are incomplete')
        self.store.lock_on()
        try:
            if self.store.active():
                raise RuntimeError('unfinished request exists; use reset explicitly first')
            if not self.reachable(self._connect(pair, sides)):
                raise RuntimeError('无法验证所选桌面会话，请检查目标 ID、进程和接口')
            self.store.write(self.store.pair, {**self.store.read(self.store.pair, {}), **pair})
        finally:
            self.store.lock_off()

    def doctor(self, side=None):
        pair = self.store.read(self.store.pair)
        if not pair:
            raise RuntimeError('run bind first')
        sides = [side] if side else [s for s, key in self.IDENTITIES.items() if pair.get(key)]
        return self._connect(pair, sides)

    def status(self):
        return self.store.read(self.store.state, {Key.STATUS: Field.IDLE})

    def reset(self):
        self.store.lock_on()
        try:
            state = self.status()
            self.store.write(self.store.state, {Key.STATUS: Field.IDLE, Field.RESET_AT: self.store.now(),
                                                Field.PREVIOUS: state.get(Key.ID)})
            self.store.event({Key.ACTION: Field.RESET, Key.ID: state.get(Key.ID)})
        finally:
            self.store.lock_off()

    def ask(self, target, text, timeout=None):
        return self._run(target, text, False, timeout, None)

    def ask_bound(self, target, session, text, timeout=None, cancelled=None):
        return self._run(target, text, False, timeout, None, session, cancelled)

    def dialogue(self, first, text, timeout=None, max_turns=None):
        self._run(first, text, True, timeout, max_turns)

    def _run(self, target, text, dialogue, timeout, max_turns, session=None, cancelled=None):
        self.store.lock_on()
        try:
            if self.store.active():
                raise RuntimeError('unfinished request exists; use reset explicitly first')
            try:
                if not self.ends or session:
                    pair = self.store.read(self.store.pair, {})
                    if session and pair.get(self.IDENTITIES[target]) != session:
                        raise ValueError('桌面会话绑定已变更，任务未投递')
                    if not self.reachable(self._connect(pair, list(Side) if dialogue else [target])):
                        raise RuntimeError('所需桌面会话未在线')
                if cancelled and cancelled():
                    raise Stopped()
                return self._begin(target, text, dialogue, timeout, max_turns, cancelled)
            except (KeyboardInterrupt, Stopped):
                state = self.store.active()
                if state:
                    state[Key.STATUS] = Field.CANCELLED
                    state[Key.TIME] = self.store.now()
                    self.store.write(self.store.state, state)
                    self.store.event({Key.ID: state.get(Key.ID), Key.STATUS: Field.CANCELLED})
                raise
        finally:
            self.store.lock_off()

    def _begin(self, target, text, dialogue, timeout, max_turns, cancelled=None):
        if target not in self.ends or not text:
            raise ValueError('target and nonempty task required')
        request = str(uuid.uuid4())
        mark = self.ends[target].mark()
        state = {Key.ID: request, Key.TARGET: target, Key.STATUS: Field.DISPATCHING,
                 Field.DIALOGUE: dialogue, Field.TURN: 1, Field.MARK: mark, Field.REPLIES: []}
        self.store.write(self.store.state, state)
        self.store.event({Key.ID: request, Key.TARGET: target, Key.STATUS: Field.DISPATCHING})
        try:
            self.ends[target].send(self._prompt(request, text, dialogue))
        except Exception:
            state[Key.STATUS] = Field.UNCERTAIN
            self.store.write(self.store.state, state)
            self.store.event({Key.ID: request, Key.TARGET: target, Key.STATUS: Field.UNCERTAIN})
            raise RuntimeError('send result uncertain; no automatic retry')
        state[Key.STATUS] = Field.WAITING
        self.store.write(self.store.state, state)
        self.store.event({Key.ID: request, Key.TARGET: target, Key.STATUS: Field.WAITING})
        return self._wait(state, timeout, max_turns, cancelled)

    def _prompt(self, request, text, dialogue):
        mode = Protocol.DIALOGUE if dialogue else Protocol.ASK
        return f'{Protocol.TASK}{text}\nrequest={request}\n{Protocol.INSTRUCTION}\n{mode}'

    def _wait(self, state, timeout, max_turns, cancelled=None):
        start = time.monotonic()
        while True:
            if cancelled and cancelled():
                raise Stopped()
            if timeout is not None and time.monotonic() - start >= timeout:
                state[Key.STATUS] = Field.UNCERTAIN
                self.store.write(self.store.state, state)
                raise TimeoutError('request timed out; remote execution may continue')
            endpoint = self.ends[state[Key.TARGET]]
            for msg in endpoint.poll(state[Field.MARK]):
                parsed = self._parse(msg.text, state[Key.ID])
                if not parsed:
                    continue
                action, answer = parsed
                state[Field.REPLIES].append({Key.ID: msg.id, Key.TEXT: answer,
                                         Key.TIME: self.store.now()})
                self.store.event({Key.ID: state[Key.ID], Key.TARGET: state[Key.TARGET],
                                  Key.ACTION: action, Key.TEXT: answer})
                if action == Field.ERROR:
                    state[Key.STATUS] = Field.ERROR
                    self.store.write(self.store.state, state)
                    raise RuntimeError(answer)
                if action == Field.DONE:
                    state[Key.STATUS] = Field.DONE
                    self.store.write(self.store.state, state)
                    return answer
                if not state[Field.DIALOGUE]:
                    state[Key.STATUS] = Field.ERROR
                    self.store.write(self.store.state, state)
                    raise RuntimeError('ask received reply instead of done; no task was forwarded')
                if max_turns is not None and state[Field.TURN] >= max_turns:
                    state[Key.STATUS] = Field.LIMIT
                    self.store.write(self.store.state, state)
                    raise RuntimeError('round limit reached before completion')
                nxt = Side.CODEX if state[Key.TARGET] == Side.CLAUDE else Side.CLAUDE
                rid = str(uuid.uuid4())
                state.update({Key.TARGET: nxt, Key.ID: rid, Field.TURN: state[Field.TURN] + 1,
                              Field.MARK: self.ends[nxt].mark(), Key.STATUS: Field.DISPATCHING})
                self.store.write(self.store.state, state)
                self.store.event({Key.ID: rid, Key.TARGET: nxt, Key.STATUS: Field.DISPATCHING})
                try:
                    self.ends[nxt].send(self._prompt(rid, answer, True))
                except Exception as exc:
                    state[Key.STATUS] = Field.UNCERTAIN
                    self.store.write(self.store.state, state)
                    self.store.event({Key.ID: rid, Key.TARGET: nxt, Key.STATUS: Field.UNCERTAIN})
                    raise RuntimeError('send result uncertain; no automatic retry') from exc
                state[Key.STATUS] = Field.WAITING
                self.store.write(self.store.state, state)
                self.store.event({Key.ID: rid, Key.TARGET: nxt, Key.STATUS: Field.WAITING})
                break
            time.sleep(1)

    def _parse(self, text, request):
        found = re.findall(re.escape(Wire.OPEN) + r'(.*?)' + re.escape(Wire.CLOSE), text, re.S)
        for raw in found:
            try:
                obj = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if (not isinstance(obj, dict) or set(obj) != {Key.REQUEST, Key.ACTION, Key.TEXT}
                    or obj[Key.REQUEST] != request or obj[Key.ACTION] not in tuple(Action)
                    or not isinstance(obj[Key.TEXT], str)):
                continue
            return obj[Key.ACTION], obj[Key.TEXT]
        return None
