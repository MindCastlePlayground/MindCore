"""Explicit, billable local acceptance with synthetic challenges. No real histories are read."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from agent_runner import AgentError, Runner
from claude_session import ClaudeSession
from compaction import Compaction, TextTurn
from dsh_session import DshSession
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from mindskiff import PortableMigration


ROOT = Path(__file__).resolve().parent


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def cli(action, *args):
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'mindskiff.py'), action, *map(str, args)],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=480)
    if result.returncode:
        # CLI error bodies and endpoint diagnostics may include arbitrary provider content.
        for marker in ('上下文', '摘要', '原会话', '找不到', '超时', '压缩', '签名', '预算', 'OpenCode Go'):
            if marker.encode() in result.stderr:
                raise ValueError(f'{action} failed ({marker})')
        raise ValueError(f'{action} failed ({result.returncode})')


def turn(args, project, home, text, session=None):
    settings = Runner.DEFAULTS[args.agent]
    if args.agent == 'agy' and home is not None:
        settings = {**settings, 'home': str(home), 'args': [
            *settings['args'], '--disable-telemetry', '--include-default-customizations=false']}
    profile = Runner.profile(args.agent, settings)
    kind = SessionFlow.FORMATS[args.agent]
    if home is not None and kind not in ('zcode', 'workbuddy', 'agy'):
        if kind == 'opencode':
            env = {k: v for k, v in OpenCodeSession._environment(home).items()
                   if k.startswith('XDG_') or k in {'OPENCODE_CONFIG_DIR', 'OPENCODE_DB', 'OPENCODE_DATA_DIR'}}
        else:
            var = {'claude': 'CLAUDE_CONFIG_DIR', 'codex': 'CODEX_HOME', 'dsh': 'DSH_HOME',
                   'kimi': 'KIMI_CODE_HOME', 'grok': 'GROK_HOME', 'gemini': 'GEMINI_CLI_HOME',
                   'aider': 'MINDSKIFF_AIDER_HOME'}
            env = {var[kind]: str(home if kind != 'gemini' else home.parent)}
        profile['env'] = {**profile.get('env', {}), **env}
    if kind == 'codex':
        profile['args'] = ['-c', 'approval_policy="never"']
    if kind == 'claude':
        profile['args'] = ['--tools', '']
    job = {'agent': args.agent, 'profile': profile, 'cwd': str(project), 'model': args.model, 'prompt': text,
           'job_id': 'mindskiff-acceptance', 'wake_notification': True, 'resume_session': session}
    store = TextTurn(args.timeout)
    status, reply, reason = Runner.run(job, store)
    if status != 'completed' or not store.session_id:
        raise AgentError(f'{status} ({reason})')
    if session and session != store.session_id:
        raise ValueError('wrong session')
    return store.session_id, reply.strip()


def consume_queue(args, folder, project, home, remember, marker):
    """The challenge is present only in the delta returned from DSH."""
    executable = OpenCodeSession.executable(desktop=args.agent == 'opencode-desktop')
    origin = [SessionFlow.row('u', 'user', 'Reply only READY.'), SessionFlow.row('a', 'assistant', 'READY')]
    session, _ = OpenCodeSession.import_rows(home, project, origin, str(folder), 'MindSkiff queue',
                                            args.model, folder, executable)
    cli('transfer', '--from', args.agent, '--source-home', home, '--session', session, '--project', project,
        '--to', 'dsh', '--target-home', folder / 'dsh', '--backup-dir', folder, '--opencode-cli', executable)
    migration = next(folder.glob('transfer-*'))
    receipt = json.loads((migration / 'target.json').read_bytes())
    path = Path(receipt['path'])
    # Each batch contributes an independently generated value. The question gives neither away.
    second = secrets.token_hex(4).upper()
    delta = []
    for index, text in enumerate((remember, f'The batch ID is {second}. Reply only OK. Do not use tools.')):
        backup = folder / f'append-{index}'
        backup.mkdir()
        batch = [SessionFlow.row(f'u{index}', 'user', text), SessionFlow.row(f'a{index}', 'assistant', 'OK')]
        DshSession.return_rows(path, path.read_bytes(), receipt['sessionId'], batch, backup)
        delta.extend(batch)
        cli('return', '--migration', migration, '--backup-dir', folder)
        emit(step='queued', batch=index+1)
    recall = 'Return the earlier verification code followed by one space and the batch ID. Nothing else. Do not use tools.'
    marker += ' ' + second
    _, answer = turn(args, project, home, recall, session)
    if answer != marker:
        raise ValueError('queue challenge not recalled')

    def exported():
        raw = OpenCodeSession.export_session(home, project, session, executable)
        return [(r['role'], r['text']) for r in SessionFlow.opencode(raw)[1]]

    rows = exported()
    if rows[:len(origin + delta)] != [(r['role'], r['text']) for r in origin + delta] or rows[-1] != ('assistant', marker):
        raise ValueError('unexpected OpenCode history after consumption')
    cli('return', '--migration', migration, '--backup-dir', folder)
    if exported() != rows:
        raise ValueError('duplicate after consumption')
    with OpenCodeSession._server(executable, OpenCodeSession._environment(home), project, args.timeout) as server:
        if OpenCodeSession._request(server, args.timeout, f'/api/session/{session}/inbox'):
            raise ValueError('unexpected item after consumption')
    emit(step='consumed', sameId=True, recalled=True, idempotent=True)


def transfer_target(args):
    return 'agy-desktop' if getattr(args, 'agy_desktop_store', False) else args.agent


def validate_long_compaction(compaction, args):
    if not compaction:
        raise ValueError('long compact transfer has no compaction receipt')
    calls = compaction.get('calls', [])
    if sum(call.get('level') == 0 for call in calls) < 2 or not any(call.get('level', 0) > 0 for call in calls):
        raise ValueError('long compact transfer did not chunk and merge summaries')
    expected_agent = 'claude-code' if args.compact == 'before' else transfer_target(args)
    if (compaction.get('agent') != expected_agent
            or compaction.get('provider') != args.compact_provider
            or compaction.get('model') != args.compact_model):
        raise ValueError('compaction billing endpoint mismatch')
    source_budget = compaction.get('sourceBudget')
    target_budget = compaction.get('targetHistoryBudget')
    projected_budget = compaction.get('projectedBudget')
    if (not all(type(value) is int for value in (source_budget, target_budget, projected_budget))
            or source_budget <= target_budget or projected_budget > target_budget):
        raise ValueError('compaction budget receipt mismatch')
    input_budget = compaction.get('compactInputBudget', 0)
    if input_budget <= 0 or any(call.get('promptBytes', input_budget + 1) > input_budget for call in calls):
        raise ValueError('compaction request exceeded its recorded input budget')
    if 'compactWindow' in compaction and 'maxOutput' in compaction:
        for call in calls:
            Compaction.check_usage(compaction, call.get('usage'))
    if (args.compact_provider == 'opencode-go'
            and any(call.get('providerModel') != args.compact_model for call in calls)):
        raise ValueError('compaction response model mismatch')


def validate_long_return(returned_rows, original_rows, question, answer):
    delta = returned_rows[len(original_rows):]
    if (len(delta) != 2 or [row['role'] for row in delta] != ['user', 'assistant']
            or [row['text'] for row in delta] != [question, answer]):
        raise ValueError('return must append exactly one question and one answer')


def test(args, folder):
    marker = 'MC' + secrets.token_hex(6).upper()
    project = folder / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    home = folder / 'target' if (args.isolate or args.transfer and not args.registered_target
                                 or (args.model or '').startswith('opencode-go/')) else None
    if getattr(args, 'agy_desktop_store', False):
        home = folder / 'antigravity'
    if args.agent == 'workbuddy':
        if not args.model or not args.registered_target or args.isolate or args.model.startswith('opencode-go/'):
            raise ValueError('WorkBuddy needs --registered-target, MINDSKIFF_WORKBUDDY_HOME and a configured --model. For Go use test_workbuddy_replay.py.')
        home = Path(Runner.profile('workbuddy', Runner.DEFAULTS['workbuddy'])['home'])
    elif args.agent == 'zcode':
        if not args.model or not args.registered_target or args.isolate or args.model.startswith('opencode-go/'):
            raise ValueError('ZCode needs --registered-target, MINDSKIFF_ZCODE_HOME and a configured --model provider/model. For Go use test_zcode_replay.py.')
        home = Path(Runner.profile('zcode', Runner.DEFAULTS['zcode'])['home'])
    elif home:
        home.mkdir()
    remember = f'The verification code is {marker}. Remember it and reply only OK. Do not use tools.'
    recall = 'Return only the exact verification code from our earlier conversation. Do not use tools.'
    if args.consume_queue:
        return consume_queue(args, folder, project, home, remember, marker)
    if not args.transfer:
        session, answer = turn(args, project, home, remember)
        emit(step='new', answered=bool(answer))
        session, answer = turn(args, project, home, recall, session)
        if answer != marker:
            raise ValueError('resume did not recall marker')
        emit(step='resume', sameId=True, recalled=True)
        return
    rows = [SessionFlow.row('u1', 'user', remember), SessionFlow.row('a1', 'assistant', 'OK')]
    if args.long:
        # Keep the only copy of the challenge inside one oversized source turn.
        rows = [SessionFlow.row('u2', 'user',
                                f'{remember}\n' + 'archived test data ' * 2000),
                SessionFlow.row('a2', 'assistant', 'OK')]
    source, path = ClaudeSession.import_rows(folder / 'origin', project, rows, str(folder), 'MindSkiff acceptance')
    before = path.read_bytes()
    extra = []
    if args.compact != 'none':
        extra = ['--compact', args.compact, '--compact-provider', args.compact_provider,
                 '--keep-recent', 0, '--context-window', 16384, '--reserve-tokens', 4096]
        if args.long:
            extra.extend(['--compact-require', marker])
        if args.compact_model:
            extra.extend(['--compact-model', args.compact_model])
    if SessionFlow.FORMATS[args.agent] == 'opencode' or (args.model and SessionFlow.FORMATS[args.agent] in ('codex', 'zcode')):
        if not args.model:
            raise ValueError('OpenCode needs --model')
        extra.extend(['--model', args.model])
    if home:
        extra.extend(['--target-home', home])
    cli('transfer', '--from', 'claude-code', '--session', source, '--source-home', folder / 'origin',
        '--to', transfer_target(args), '--project', project, '--backup-dir', folder, *extra)
    migration = next(folder.glob('transfer-*'))
    receipt = json.loads((migration / 'target.json').read_bytes())
    session = receipt.get('threadId') or receipt['sessionId']
    if receipt['provider'] != transfer_target(args):
        raise ValueError('wrong migration destination')
    compaction = receipt.get('compaction')
    if args.compact_provider == 'agy-acp':
        if not compaction or compaction.get('executor') != 'agy' or compaction['agent'] != 'agy-desktop':
            raise ValueError('Antigravity ACP summary binding mismatch')
        if {p.stem for p in (home / 'conversations').glob('*.db')} != {session}:
            raise ValueError('ACP summary polluted the desktop store')
        emit(step='compact', executor='agy', desktopSessions=1)
    if args.long and args.compact != 'none':
        validate_long_compaction(compaction, args)
        projected = PortableMigration.target_history(receipt, receipt['returnPoint'], args.timeout)
        if len(projected) != 1 or projected[0].get('kind') != 'compact':
            raise ValueError('long compact target does not contain only the summary')
        if marker not in projected[0]['text']:
            raise ValueError('long compact target summary omitted the challenge')
    emit(step='transfer', returnPoint='returnPoint' in receipt,
         calls=len(compaction.get('calls', [])) if compaction else 0)
    _, answer = turn(args, project, home, recall, session)
    if answer != marker:
        raise ValueError('imported session did not recall marker')
    if getattr(args, 'agy_desktop_store', False):
        continued = PortableMigration.target_history(receipt, receipt['returnPoint'], args.timeout)
        if [(r['role'], r['text']) for r in continued[-2:]] != [('user', recall), ('assistant', marker)]:
            raise ValueError('agy did not append the new turn in the selected desktop store')
        emit(step='storage', target='agy-desktop', runtime='agy acp', stored=True)
    emit(step='resume', sameId=True, recalled=True)
    cli('return', '--migration', migration, '--backup-dir', folder)
    after = path.read_bytes()
    if not after.startswith(before) or marker.encode() not in after[len(before):]:
        raise ValueError('original history or returned answer mismatch')
    if args.long and args.compact != 'none':
        _, returned_rows, _, _ = SessionFlow.parse('claude', after, source)
        _, original_rows, _, _ = SessionFlow.parse('claude', before, source)
        validate_long_return(returned_rows, original_rows, recall, marker)
    cli('return', '--migration', migration, '--backup-dir', folder)
    if after != path.read_bytes():
        raise ValueError('second return changed original')
    emit(step='return', originalPrefix=True, idempotent=True)


def option_error(args):
    """Reject incompatible client, storage and isolation options."""
    if getattr(args, 'compact_provider', None) == 'agy-acp' and not (
            getattr(args, 'agy_desktop_store', False) and args.compact == 'after'):
        return 'agy-acp requires --agy-desktop-store --compact after'
    if getattr(args, 'agy_desktop_store', False):
        if args.agent != 'agy' or not args.transfer or args.registered_target:
            return '--agy-desktop-store requires agy --transfer with an isolated destination'
        if args.compact == 'after' and args.compact_provider not in ('opencode-go', 'agy-acp'):
            return 'agy-desktop requires explicit --compact-provider agy-acp or opencode-go for --compact after'
        if (args.model or '').startswith(Runner.GO_PREFIX):
            return 'agy ACP requires a native continuation model'
    if args.agent != 'grok-app':
        return None
    if args.isolate:
        return ('grok-app has no isolated live runner; use '
                'python -B -m unittest test_grok_app_runner for synthetic loopback validation, '
                'or python -B test_grok_app_replay.py --dispatch for isolated App acceptance')
    if args.transfer:
        return ('grok-app does not support live_acceptance --transfer: migration requires an '
                'explicit, closed isolated --target-home, then App access uses its independent '
                'session-api.json. Use python -B test_grok_app_replay.py --window or '
                'python -B test_grok_app_replay.py --window --summary for isolated native App acceptance')
    if args.model:
        return ('grok-app uses its configured App model and does not accept --model; '
                'use python -B test_grok_app_runner.py for synthetic loopback validation')
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('agent', choices=Runner.DEFAULTS)
    parser.add_argument('--model')
    parser.add_argument('--timeout', type=int, default=90)
    parser.add_argument('--isolate', action='store_true')
    parser.add_argument('--transfer', action='store_true', help='import an isolated synthetic Claude session first')
    parser.add_argument('--agy-desktop-store', action='store_true',
                        help='import into an isolated Antigravity Desktop store and resume via agy ACP')
    parser.add_argument('--registered-target', action='store_true',
                        help='create a new synthetic session in the selected runtime’s registered home')
    parser.add_argument('--compact', choices=['before', 'after', 'none'], default='none')
    parser.add_argument('--compact-provider', choices=['native', 'opencode-go', 'agy-acp'], default='native')
    parser.add_argument('--compact-model')
    parser.add_argument('--long', action='store_true')
    parser.add_argument('--consume-queue', action='store_true',
                        help='test OpenCode inbox consumption using an isolated Go session')
    args = parser.parse_args()
    error = option_error(args)
    if error:
        parser.error(error)
    if args.consume_queue and (args.agent not in ('opencode', 'opencode-desktop')
                               or not (args.model or '').startswith('opencode-go/')
                               or args.transfer or args.registered_target or args.compact != 'none' or args.long):
        parser.error('--consume-queue requires isolated OpenCode and an explicit opencode-go/ model')
    root = ROOT / '.mindskiff' / 'live'
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=args.agent + '-', dir=root))
    emit(agent=args.agent, model=args.model or 'native', run=folder.name, transfer=args.transfer)
    try:
        test(args, folder)
    except (AgentError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        if isinstance(error, OSError):
            import traceback
            emit(os_error=error.errno, winerror=getattr(error, 'winerror', None),
                 frames=[(Path(frame.filename).name, frame.lineno)
                         for frame in traceback.extract_tb(error.__traceback__)])
        emit(error=str(error) if type(error) in (AgentError, ValueError) else type(error).__name__)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
