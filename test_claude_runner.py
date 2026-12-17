"""Offline protocol tests for the Claude Code stream-json runner."""

import json
import sys
import textwrap

from claude_runner import ClaudeRunner, run


class Store:
    def __init__(self, cancel=False, approval='allow_once', cancel_after=None):
        self.cancelled = cancel
        self.cancel_after = cancel_after
        self.ticks = 0
        self.approval = approval
        self.sessions = []
        self.selections = []
        self.permissions = []

    def tick(self, _identity):
        self.ticks += 1
        if self.cancel_after is not None and self.ticks >= self.cancel_after:
            self.cancelled = True
        return self.cancelled

    def session(self, _identity, value):
        self.sessions.append(value)

    def selection(self, _identity, model, effort):
        self.selections.append((model, effort))

    def permission(self, _identity, request_id, params):
        self.permissions.append((request_id, params))

    def decision(self, _identity, _request_id):
        return self.approval


def _script(tmp_path, body):
    script = tmp_path / 'claude_fixture.py'
    script.write_text(textwrap.dedent('''
        import json, sys, time
        def emit(value): print(json.dumps(value), flush=True)
        args = sys.argv[1:]
        for line in sys.stdin:
            item = json.loads(line)
            if item.get('type') == 'control_request':
                request = item['request']
                if request['subtype'] == 'initialize':
                    emit({'type':'control_response','response':{'request_id':item['request_id'],
                         'subtype':'success','response':{'models':[{'value':'custom-model',
                         'supportedEffortLevels':['medium','high']}, {'value':'claude-opus-5-5',
                         'supportedEffortLevels':['medium','high']} ]}}})
                elif request['subtype'] == 'interrupt':
                    emit({'type':'control_response','response':{'request_id':item['request_id'],
                         'subtype':'success','response':{}}})
            elif item.get('type') == 'control_response':
                pass
            elif item.get('type') == 'user':
                ''' + textwrap.indent(textwrap.dedent(body), '                ') + '''
                break
    '''), encoding='utf-8')
    return script


def _job(tmp_path, script, **values):
    return {'job_id': 'job-1', 'agent': 'claude-code', 'cwd': str(tmp_path), 'prompt': 'hello',
            'profile': {'transport': 'claude', 'command': sys.executable, 'args': [str(script)]}, **values}


def test_stream_turn_captures_reply_session_and_usage(tmp_path):
    script = _script(tmp_path, '''
        emit({'type':'system','subtype':'init','session_id':'sid-1','model':'claude-opus-5-5'})
        emit({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':'answer'}}})
        emit({'type':'result','subtype':'success','session_id':'sid-1','model':'claude-opus-5-5',
              'effort':'medium','modelUsage':{'claude-opus-5-5':{'inputTokens':3}},
              'usage':{'input_tokens':3}})
    ''')
    store = Store()
    job = _job(tmp_path, script)
    assert run(job, store) == ('completed', 'answer', 'CLI turn completed')
    assert store.sessions == ['sid-1']
    assert store.selections == [('claude-opus-5-5', 'medium')]
    assert job['usage'] == {'input_tokens': 3}


def test_resume_and_explicit_default_flags(tmp_path):
    script = _script(tmp_path, '''
        emit({'type':'result','subtype':'success','session_id':'sid-old','model':'custom-model',
              'effort':'high','modelUsage':{'custom-model':{'inputTokens':2}}})
    ''')
    job = _job(tmp_path, script, resume_session='sid-old', model='custom-model', effort='high')
    args = ClaudeRunner(job, Store()).args()
    assert args[args.index('--resume') + 1] == 'sid-old'
    assert args[args.index('--model') + 1] == 'custom-model'
    assert args[args.index('--effort') + 1] == 'high'
    assert args[args.index('--permission-prompt-tool') + 1] == 'stdio'
    assert run(job, Store())[0] == 'completed'


def test_text_only_disables_tools_and_session_persistence(tmp_path):
    job = _job(tmp_path, tmp_path / 'unused', text_only=True, resume_session='sid')
    args = ClaudeRunner(job, Store()).args()
    assert args[args.index('--tools') + 1] == ''
    assert '--no-session-persistence' in args
    assert '--permission-prompt-tool' not in args


def test_can_use_tool_maps_approval_to_jobs_decision(tmp_path):
    script = _script(tmp_path, '''
        emit({'type':'control_request','request_id':'perm-1','request':{'subtype':'can_use_tool',
              'tool_name':'Bash','input':{'command':'echo ok'}}})
        answer = json.loads(sys.stdin.readline())
        with open('approval.json','w',encoding='utf-8') as out: json.dump(answer,out)
        emit({'type':'result','subtype':'success','session_id':'sid','model':'claude-opus-5-5',
              'effort':'medium','modelUsage':{}})
    ''')
    store = Store()
    assert run(_job(tmp_path, script), store)[0] == 'completed'
    assert store.permissions[0][0] == 'perm-1'
    assert store.permissions[0][1]['options'][0]['kind'] == 'allow_once'
    response = json.loads((tmp_path / 'approval.json').read_text(encoding='utf-8'))
    assert response['response']['request_id'] == 'perm-1'
    assert response['response']['response']['behavior'] == 'allow'
    assert response['response']['response']['updatedInput'] == {'command': 'echo ok'}
    assert store.permissions[-1] == (None, None)


def test_cancellation_sends_native_interrupt(tmp_path):
    script = _script(tmp_path, '''
        item = json.loads(sys.stdin.readline())
        if item.get('type') == 'control_request' and item['request']['subtype'] == 'interrupt':
            emit({'type':'control_response','response':{'request_id':item['request_id'],
                 'subtype':'success','response':{}}})
            emit({'type':'result','subtype':'success','session_id':'sid','model':'claude-opus-5-5',
                  'effort':'medium','modelUsage':{}})
    ''')
    store = Store(cancel_after=3)
    assert run(_job(tmp_path, script), store)[0] == 'cancelled'


def test_default_model_and_effort_are_explicit():
    job = {'profile': {'transport': 'claude'}, 'job_id': 'x'}
    args = ClaudeRunner(job, Store()).args()
    assert args[args.index('--model') + 1] == 'claude-opus-5-5'
    assert args[args.index('--effort') + 1] == 'medium'
