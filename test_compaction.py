import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from agent_runner import AgentError, Runner
from codex_runner import TaskServer
from claude_session import ClaudeSession
from compaction import Compaction, TextTurn, cost, measure, pieces
from mindskiff import Cli
from session_flow import SessionFlow


def options(root, *extra):
    parser = argparse.ArgumentParser()
    Compaction.arguments(parser)
    args = parser.parse_args(extra)
    args.source_home = args.target_home = args.codex_home = None
    args.provider, args.target = 'claude-code', 'dsh'
    args.backup_dir, args.timeout = root, 10
    return args


@pytest.mark.parametrize('agent', ['codex', 'codex-desktop'])
def test_codex_temp_summary_uses_only_optional_overrides(tmp_path, agent):
    config = tmp_path / 'config.toml'
    contents = ('model_provider="custom"\n[mcp_servers.optional-1]\ncommand="example"\n'
                '[mcp_servers.optional-1.env]\nDEMO="placeholder"\n'
                '[mcp_servers.essential]\nrequired=true\n[mcp_servers.off]\nenabled=false\n'
                '[mcp_servers."dotted.name"]\n')
    config.write_text(contents, encoding='utf-8-sig')
    profile = dict(Runner.DEFAULTS[agent], store_paths={'CODEX_HOME': str(tmp_path)})
    job = dict(job_id='compaction', profile=profile, agent=agent, model='selected', text_only=True)
    job['cwd'] = str(tmp_path)
    task = TaskServer(job, None)
    flags = task.options
    assert flags == ['--disable', 'apps', '--disable', 'plugins', '--disable', 'memories',
                         '--disable', 'shell_tool', '--disable', 'unified_exec', '--disable', 'multi_agent',
                         '-c', 'mcp_servers.optional-1.enabled=false']
    assert config.read_text(encoding='utf-8-sig') == contents
    config.write_text('malformed = placeholder', encoding='utf-8')
    with pytest.raises(AgentError, match='config.toml') as error:
        TaskServer(job, None)
    assert 'placeholder' not in str(error.value)
    job['text_only'] = False
    for sid in (None, 'existing'):
        job['resume_session'] = sid
        assert TaskServer(job, None).options == []


@pytest.mark.parametrize('target', ['codex', 'codex-desktop', 'claude-code', 'claude-desktop'])
def test_native_marker_budget_includes_opening_and_multiple_checkpoints(tmp_path, target):
    rows = [SessionFlow.row('a', 'assistant', 'Hello'), SessionFlow.row('u', 'user', 'Ask'),
            SessionFlow.row('s', None, 'summary', 'compact'), SessionFlow.row('b', None, '', 'compact')]
    args = options(tmp_path, '--reserve-tokens', '0')
    args.target = target
    data = {'records': rows, 'raw_sha256': 'sha'}
    opening = cost([{'text': SessionFlow.codex_opening('Hello')}]) if target.startswith('codex') else 0
    label = measure(ClaudeSession.COMPACT_MARKER)
    args.context_window = cost(rows) + opening + 2 * label + 1
    assert Compaction.project(args, data, tmp_path) == (rows, None)
    args.context_window -= 1
    with pytest.raises(ValueError, match='历史超过目标预算'):
        Compaction.project(args, data, tmp_path)
    args.compact, args.compact_window, args.context_window = 'after', 8192, 256 + label
    with patch.object(TextTurn, 'run', return_value={'text': 'result'}) as model:
        with pytest.raises(ValueError, match='空间不足'):
            Compaction.project(args, data, tmp_path)
        model.assert_not_called()
        args.context_window = 4096
        projected, plan = Compaction.project(args, data, tmp_path)
    assert projected[1:] == rows[1:]
    assert plan['targetMarkerBytes'] == 3 * label + 2
    assert plan['targetHistoryBudget'] + plan['targetMarkerBytes'] == args.context_window


@pytest.mark.parametrize('target', ['grok-ide', 'grok-agents', 'trae-ide'])
@pytest.mark.parametrize('mode', ['before', 'after'])
def test_bot_opening_and_consecutive_replies_reach_paired_stores(tmp_path, target, mode):
    from mindskiff import PortableMigration
    from test_bot_turns import ROWS, write_bot_cache
    from test_compact_matrix import invoke, target_profile

    project = tmp_path / 'project'
    project.mkdir()
    cache = tmp_path / 'bot'
    sid = write_bot_cache(cache)
    original = {p: p.read_bytes() for p in cache.iterdir()}
    home = target_profile(tmp_path, target, project)
    destination = ['--manual-chat-file'] if target == 'trae-ide' else ['--target-home', home]
    summary = ' '.join(row['text'] for row in ROWS[:4])
    with patch('go_provider.complete', return_value={'model': 'fixture', 'text': summary}) as go:
        invoke('transfer', '--from', 'grok-bot', '--source-home', cache, '--session', sid,
               '--project', project, '--to', target, *destination, '--backup-dir', tmp_path,
               '--compact', mode, '--compact-provider', 'opencode-go', '--compact-model', 'fixture',
               '--keep-recent', 5, '--compact-require', ROWS[0]['text'])
    go.assert_called_once()
    payload = go.call_args.args[0].split('Level 0, segment 0:\n')[1]
    assert [json.loads(line) for line in payload.splitlines()] == [[r['role'], r['text']] for r in ROWS[:4]]
    path, = tmp_path.glob('transfer-*/target.json')
    record = json.loads(path.read_bytes())
    assert 'returnPoint' not in record
    assert (path.parent / 'incoming.json').exists() == (mode == 'after')
    assert record['compaction']['agent'] == ('grok-bot' if mode == 'before' else target)
    projected = PortableMigration.target_history(record, {'targetHome': str(home), 'project': str(project)}, 60)
    assert [(r['kind'], r['role'], r['text']) for r in projected] == [
        ('compact', None, summary), ('message', 'user', ROWS[4]['text']), ('message', 'assistant', ROWS[5]['text'])]
    assert original == {p: p.read_bytes() for p in cache.iterdir()}


def test_trae_summary_header_must_fit_before_billing_or_copying(tmp_path):
    rows = [SessionFlow.row('s', None, 'example', 'compact')]
    data = {'records': rows, 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', 'after', '--compact-provider', 'opencode-go',
                   '--compact-model', 'kimi-k3', '--context-window', '4400',
                   '--reserve-tokens', '4096', '--compact-window', '32768')
    args.target, args.manual_chat_file = 'trae-ide', True
    with patch('go_provider.complete') as go, pytest.raises(ValueError, match='空间不足'):
        Compaction.project(args, data, tmp_path)
    go.assert_not_called()
    args.compact, args.compact_provider, args.compact_model = 'none', 'native', None
    with pytest.raises(ValueError, match='历史超过目标预算'):
        Compaction.project(args, data, tmp_path)
    args.manual_chat_file = False
    assert Compaction.project(args, data, tmp_path) == (rows, None)


def test_claude_summary_uses_transcript_profile_not_desktop_index(tmp_path):
    args = options(tmp_path, '--compact', 'before')
    args.provider = 'claude-desktop'
    args.source_home, args.claude_home = tmp_path / 'source', tmp_path / 'cli'
    data = {'records': [SessionFlow.row('u', 'user', 'remember me')], 'raw_sha256': 'sha'}
    args.session = 'local_3015a828-7624-4fd8-b08b-cb5ed72002a3'
    indexed = Compaction(args, data, tmp_path)
    assert indexed.home == args.claude_home
    args.session = args.session.removeprefix('local_')
    direct = Compaction(args, data, tmp_path)
    assert direct.home == args.source_home and direct.cache != indexed.cache
    args.provider, args.source_home = 'claude-code', None
    assert Compaction(args, data, tmp_path).home == args.claude_home


@pytest.mark.parametrize('mode', ['before', 'after'])
def test_native_agy_summary_uses_selected_store_and_separate_cache(tmp_path, monkeypatch, mode):
    args = options(tmp_path, '--compact', mode)
    setattr(args, 'provider' if mode == 'before' else 'target', 'agy')
    data = {'records': [SessionFlow.row('u', 'user', 'remember me')], 'raw_sha256': 'sha'}
    default = tmp_path / 'alternate home'
    monkeypatch.setenv('AGY_HOME', str(default))
    inherited = Compaction(args, data, tmp_path)
    selected = tmp_path / 'project store'
    setattr(args, 'source_home' if mode == 'before' else 'target_home', selected)
    explicit = Compaction(args, data, tmp_path)
    assert inherited.home == default and explicit.home == selected
    assert inherited.cache != explicit.cache
    default_args = Runner.DEFAULTS['agy']['args'].copy()
    with (patch.object(Runner, 'executable', return_value='agy'),
          patch.object(Runner, 'run', return_value=('completed', 'summary', None)) as run):
        explicit.execute(data['records'])
    profile = run.call_args.args[0]['profile']
    assert profile['args'] == [*default_args, '--gemini-dir', str(tmp_path.resolve()),
                               '--app-data-dir', selected.name]
    assert Runner.DEFAULTS['agy']['args'] == default_args


@pytest.mark.parametrize('mode', ['before', 'after'])
def test_desktop_acp_requires_opt_in_and_keeps_summary_out_of_desktop(tmp_path, monkeypatch, mode):
    args = options(tmp_path, '--compact', mode, '--compact-provider', 'agy-acp')
    data = {'records': [SessionFlow.row('u', 'user', 'test')], 'raw_sha256': 'sha'}
    with pytest.raises(ValueError, match='仅用于'):
        Compaction(args, data, tmp_path)
    setattr(args, 'provider' if mode == 'before' else 'target', 'agy-desktop')
    monkeypatch.setenv('AGY_HOME', str(tmp_path / 'wrong'))
    args.compact_provider = 'native'
    with pytest.raises(ValueError, match='明确选择'):
        Compaction(args, data, tmp_path)
    args.compact_provider = 'agy-acp'
    args.compact_model = 'opencode-go/kimi-k3'
    with pytest.raises(ValueError, match='显式选择'):
        Compaction(args, data, tmp_path)
    args.compact_model = None
    home = tmp_path / 'selected' / 'antigravity'
    setattr(args, 'source_home' if mode == 'before' else 'target_home', home)
    plan = Compaction(args, data, tmp_path)
    assert plan.home == home
    with patch.object(TextTurn, 'run', return_value={'text': 'summary'}) as run:
        _, receipt = plan.execute(data['records'])
        agent, _, _, _, store = run.call_args.args
        assert agent == receipt['executor'] == 'agy'
        assert receipt['agent'] == 'agy-desktop' and receipt['provider'] == 'agy-acp'
        assert store.parent != home.parent and not store.parent.exists()
        assert not home.exists()
        _, repeated = Compaction(args, data, tmp_path).execute(data['records'])
        assert repeated['calls'][0]['reused'] and run.call_count == 1


def test_long_single_turn_and_cache(tmp_path):
    emoji = '😃测' * 5000
    assert ''.join(pieces(emoji, 13)) == emoji
    rows = [SessionFlow.row('a', 'user', emoji), SessionFlow.row('b', 'user', 'tail')]
    data = {'records': rows, 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', 'after', '--context-window', '4000',
                   '--reserve-tokens', '800', '--compact-output', '512')
    with patch.object(TextTurn, 'run', return_value={'text': 'summary'}) as model:
        projected, report = Compaction.project(args, data, tmp_path)
        assert model.call_count > 10
        assert all(call.args[0] == 'dsh' and measure(call.args[2]) <= 4000-800-512
                   for call in model.call_args_list)
        assert report['calls'][-1]['level'] > 0
        assert projected[1:] == rows[-1:] and projected[0]['role'] is None
        assert cost(projected) <= 3200
        assert json.loads((tmp_path / 'incoming.json').read_bytes())['records'] == rows
        model.reset_mock()
        assert Compaction.project(args, data, tmp_path)[0] == projected
        model.assert_not_called()


@pytest.mark.parametrize('mode', ['before', 'after'])
def test_summary_and_destination_have_independent_overhead(tmp_path, mode):
    data = {'records': [SessionFlow.row('a', 'user', '长' * 13000)], 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', mode, '--context-window', '32768', '--reserve-tokens', '26500',
                   '--compact-window', '16384', '--compact-reserve-tokens', '4096',
                   '--compact-provider', 'opencode-go', '--compact-model', 'kimi-k3')
    with patch('go_provider.complete', return_value={'text': 'summary'}) as go:
        rows, report = Compaction.project(args, data, tmp_path)
        assert report['compactInputBudget'] == 10752 and report['compactReserved'] == 4096
        assert report['targetHistoryBudget'] == 6268 and report['reserved'] == 26500
        assert report['sourceBudget'] > report['window'] > cost(rows)
        assert report['projectedBudget'] == cost(rows) <= 6268
        assert go.call_count == 5 and all(measure(c.args[0]) <= 10752 for c in go.call_args_list)
        assert report['agent'] == ('claude-code' if mode == 'before' else 'dsh')
        go.reset_mock()
        for reserve in (None, -1, 16000):
            args.compact_reserve_tokens = reserve
            with pytest.raises(ValueError):
                Compaction.project(args, data, tmp_path)
        go.assert_not_called()


def test_unchanged_reserve_reuses_original_summary_cache(tmp_path):
    data = {'records': [SessionFlow.row('a', 'user', 'x' * 1000)], 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', 'before')
    with patch.object(TextTurn, 'run', return_value={'text': 'short'}) as model:
        Compaction.project(args, data, tmp_path)
        args.compact_reserve_tokens = args.reserve_tokens
        _, receipt = Compaction.project(args, data, tmp_path)
        assert receipt['calls'][0]['reused'] and model.call_count == 1
        args.compact = 'none'
        with pytest.raises(ValueError, match='compact-reserve-tokens'):
            Compaction.project(args, data, tmp_path)


@pytest.mark.parametrize('mode', ['before', 'after'])
@pytest.mark.parametrize('usage', [{'input_tokens': 3900, 'output_tokens': 32},
                                   {'total_tokens': 4200}])
def test_real_overhead_stops_at_first_call_and_reuses_chunk_once_window_is_fixed(tmp_path, mode, usage):
    args = options(tmp_path, '--compact', mode, '--compact-window', '4096',
                   '--compact-reserve-tokens', '1024', '--compact-output', '512')
    data = {'records': [SessionFlow.row('u', 'user', 'X' * 3600)], 'raw_sha256': 'sha'}
    with patch.object(TextTurn, 'run', return_value={'text': 'small', 'usage': usage}) as run:
        for _ in range(2):
            with pytest.raises(ValueError, match='超过摘要窗口 4096'):
                Compaction.project(args, data, tmp_path)
        assert run.call_count == 1
        assert not (tmp_path / 'target.json').exists()
        args.compact_window += 2048
        args.compact_reserve_tokens += 2048
        projected, receipt = Compaction.project(args, data, tmp_path)
        assert projected[0]['text'] == 'small' and len(receipt['calls']) == 3
        assert receipt['calls'][0]['reused'] and receipt['calls'][0]['usage'] == {}
        assert run.call_count == 3
        args.compact_model = 'different-model'
        assert not Compaction.project(args, data, tmp_path)[1]['calls'][0]['reused']


def test_old_same_plan_summary_cache_remains_readable(tmp_path):
    args = options(tmp_path, '--compact', 'after')
    data = {'records': [SessionFlow.row('u', 'user', 'sample')], 'raw_sha256': 'sha'}
    old = Compaction(args, data, tmp_path)
    with patch.object(TextTurn, 'run', return_value={'text': 'cached'}) as request:
        old.execute(data['records'])
        old.cache.rename(old.previous_cache)
        result, receipt = Compaction.project(args, data, tmp_path)
        assert receipt['calls'][0]['reused'] and result[0]['text'] == 'cached'
        request.assert_called_once()


def test_no_implicit_billing_or_truncation(tmp_path):
    data = {'records': [SessionFlow.row('a', 'user', 'a' * 5000)], 'raw_sha256': 'sha'}
    with patch.object(TextTurn, 'run') as model:
        assert Compaction.project(options(tmp_path), data, tmp_path) == (data['records'], None)
        with pytest.raises(ValueError, match='超过'):
            Compaction.project(options(tmp_path, '--context-window', '9000'), data, tmp_path)
        with pytest.raises(ValueError, match='空间不足'):
            Compaction.project(options(tmp_path, '--compact', 'before', '--context-window', '9000'), data, tmp_path)
        model.assert_not_called()
        model.return_value = {'text': 'x' * 6000}
        with pytest.raises(ValueError, match='未缩短'):
            Compaction.project(options(tmp_path, '--compact', 'before'), data, tmp_path)
        assert not (tmp_path / 'target.json').exists()


def test_failed_compaction_reports_known_usage_without_prompt_or_reply(tmp_path):
    data = {'records': [SessionFlow.row('a', 'user', 'x' * 5000)], 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', 'before')
    private_reply = 'PRIVATE_REPLY_MARKER'
    with patch.object(TextTurn, 'run', return_value={
            'text': 'x' * 30000 + private_reply, 'usage': {'total_tokens': 17, 'secret': 'hidden'}}):
        with pytest.raises(ValueError) as caught:
            Compaction.project(args, data, tmp_path)
    message = str(caught.value)
    assert '摘要未缩短' in message
    assert '迁移前压缩' in message and '使用 claude-code 额度' in message
    assert '本次尝试 1 次，完成 1 次' in message
    assert '已报告 17 个 token' in message
    assert '用量未知' not in message
    assert private_reply not in message and 'hidden' not in message and 'x' * 100 not in message
    assert not (tmp_path / 'target.json').exists()


def test_empty_after_response_still_reports_spent_go_tokens(tmp_path):
    args = options(tmp_path, '--compact', 'after', '--compact-provider', 'opencode-go',
                   '--compact-model', 'kimi-k3')
    data = {'records': [SessionFlow.row('u', 'user', 'hello')], 'raw_sha256': 'sha'}
    with patch('go_provider.complete', return_value={
            'text': '', 'usage': {'input_tokens': 19, 'output_tokens': 0}}):
        with pytest.raises(ValueError) as caught:
            Compaction.project(args, data, tmp_path)
    message = str(caught.value)
    assert '迁移后压缩' in message and '使用 OpenCode Go 额度（kimi-k3）' in message
    assert '已报告 19 个 token' in message and '用量未知' not in message


@pytest.mark.parametrize('mode', ['before', 'after'])
@pytest.mark.parametrize('target', ['grok-ide', 'grok-agents'])
def test_grok_build_keeps_only_recent_complete_qa_pairs(tmp_path, mode, target):
    rows = [SessionFlow.row('s', None, 'opening summary', 'compact')]
    for index in range(3):
        rows.extend((SessionFlow.row(f'u{index}', 'user', f'question-{index}'),
                     SessionFlow.row(f'a{index}', 'assistant', f'answer-{index}')))
    original = json.loads(json.dumps(rows))
    args = options(tmp_path, '--compact', mode, '--keep-recent', '3')
    args.provider = args.target = target
    with patch.object(TextTurn, 'run', return_value={'text': 'combined summary'}) as model:
        projected, _ = Compaction.project(args, {'records': rows, 'raw_sha256': 'synthetic'}, tmp_path)

    assert [row['text'] for row in projected[1:]] == ['question-2', 'answer-2']
    prompt = model.call_args.args[2]
    assert all(value in prompt for value in ('opening summary', 'question-0', 'answer-0',
                                              'question-1', 'answer-1'))
    assert 'question-2' not in prompt and 'answer-2' not in prompt
    assert rows == original


@pytest.mark.parametrize('mode', ['before', 'after'])
@pytest.mark.parametrize('target', ['grok-ide', 'grok-agents'])
def test_grok_build_incomplete_or_mismatched_tail_is_summarized(tmp_path, mode, target):
    rows = [SessionFlow.row('s', None, 'opening summary', 'compact'),
            SessionFlow.row('u0', 'user', 'complete question'),
            SessionFlow.row('a0', 'assistant', 'complete answer'),
            SessionFlow.row('u1', 'user', 'orphan at end')]
    original = json.loads(json.dumps(rows))
    args = options(tmp_path, '--compact', mode, '--keep-recent', '4')
    args.provider = args.target = target
    with patch.object(TextTurn, 'run', return_value={'text': 'combined summary'}) as model:
        projected, _ = Compaction.project(args, {'records': rows, 'raw_sha256': 'synthetic'}, tmp_path)

    assert len(projected) == 1
    prompt = '\n'.join(call.args[2] for call in model.call_args_list)
    assert all(value in prompt for value in ('opening summary', 'complete question',
                                              'complete answer', 'orphan at end'))
    assert rows == original


@pytest.mark.parametrize('mode', ['before', 'after'])
@pytest.mark.parametrize('target', ['grok-ide', 'grok-agents'])
def test_grok_build_mismatch_stops_tail_scan_at_complete_pair(tmp_path, mode, target):
    rows = [SessionFlow.row('s', None, 'opening summary', 'compact'),
            SessionFlow.row('u0', 'user', 'earlier question'),
            SessionFlow.row('a0', 'assistant', 'earlier answer'),
            SessionFlow.row('a1', 'assistant', 'mismatched role'),
            SessionFlow.row('u2', 'user', 'latest question'),
            SessionFlow.row('a2', 'assistant', 'latest answer')]
    args = options(tmp_path, '--compact', mode, '--keep-recent', '4')
    args.provider = args.target = target
    with patch.object(TextTurn, 'run', return_value={'text': 'combined summary'}) as model:
        projected, _ = Compaction.project(args, {'records': rows, 'raw_sha256': 'synthetic'}, tmp_path)

    assert [row['text'] for row in projected[1:]] == ['latest question', 'latest answer']
    prompt = '\n'.join(call.args[2] for call in model.call_args_list)
    assert all(value in prompt for value in ('opening summary', 'earlier question',
                                              'earlier answer', 'mismatched role'))
    assert 'latest question' not in prompt and 'latest answer' not in prompt


@pytest.mark.parametrize('mode', ['before', 'after'])
@pytest.mark.parametrize('target', ['grok-ide', 'grok-agents'])
def test_grok_build_budget_rejection_summarizes_whole_pair(tmp_path, mode, target):
    rows = [SessionFlow.row('s', None, 'opening summary', 'compact'),
            SessionFlow.row('u0', 'user', 'question-' + 'x' * 9000),
            SessionFlow.row('a0', 'assistant', 'answer')]
    args = options(tmp_path, '--compact', mode, '--keep-recent', '4', '--context-window', '6000',
                   '--reserve-tokens', '1000')
    args.provider = args.target = target
    with patch.object(TextTurn, 'run', return_value={'text': 'combined summary'}) as model:
        projected, _ = Compaction.project(args, {'records': rows, 'raw_sha256': 'synthetic'}, tmp_path)

    assert len(projected) == 1
    prompt = '\n'.join(call.args[2] for call in model.call_args_list)
    assert 'question-' in prompt and 'answer' in prompt
    assert [row['role'] for row in projected[1:]] == []


def test_failed_request_marks_unknown_usage_and_reports_cache_hits(tmp_path):
    data = {'records': [SessionFlow.row('a', 'user', 'x' * 50000)], 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', 'before')

    def provider(*_args):
        if model.call_count == 1:
            return {'text': 'small summary'}
        raise RuntimeError('synthetic provider failure')

    with patch.object(TextTurn, 'run', side_effect=provider) as model:
        with pytest.raises(RuntimeError) as caught:
            Compaction.project(args, data, tmp_path)
        assert str(caught.value).startswith('synthetic provider failure。迁移前压缩')
        assert '暂无已报告用量' in str(caught.value)
        assert '2 次用量未知' in str(caught.value)
        # The first completed result is cached. On retry it is not billed again;
        # the failing request remains the only attempted request.
        with pytest.raises(RuntimeError) as retried:
            Compaction.project(args, data, tmp_path)
        assert model.call_count == 3
    message = str(retried.value)
    assert '本次尝试 1 次，完成 0 次' in message
    assert '复用 1 次' in message and '1 次用量未知' in message
    assert 'x' * 100 not in message


@pytest.mark.parametrize('mode', ['before', 'after'])
def test_required_text_is_checked_in_source_and_summary_or_tail(tmp_path, mode):
    data = {'records': [SessionFlow.row('u', 'user', 'Ticket MC-502'),
                        SessionFlow.row('a', 'assistant', 'noted'),
                        SessionFlow.row('b', 'user', 'Project Rivet')], 'raw_sha256': 'sha'}
    args = options(tmp_path, '--compact', mode, '--keep-recent', '1',
                   '--compact-require', 'MC-502', '--compact-require', 'Rivet')
    with patch.object(TextTurn, 'run', return_value={'text': 'MC-502'}) as model:
        rows, receipt = Compaction.project(args, data, tmp_path)
        assert receipt['requiredTextCount'] == 2 and rows[-1] == data['records'][-1]
        assert 'Rivet' not in model.call_args.args[2]
        assert 'Rivet' not in json.dumps(receipt)
        args.compact_require.append('wrong case')
        with pytest.raises(ValueError, match='迁出正文.*第 3 项'):
            Compaction.project(args, data, tmp_path)
        assert model.call_count == 1


def test_missing_required_text_in_cached_summary_prevents_publication(tmp_path, capsys):
    home, target, runs = tmp_path / 'source', tmp_path / 'target', tmp_path / 'runs'
    sid, source = ClaudeSession.import_rows(home, tmp_path, [SessionFlow.row('u', 'user', 'CaseID-104')],
                                            'case-104', 'test')
    original = source.read_bytes()
    argv = ['mindskiff.py', 'transfer', '--from', 'claude-code', '--session', sid,
            '--source-home', str(home), '--to', 'claude-code', '--target-home', str(target),
            '--project', str(tmp_path), '--backup-dir', str(runs), '--compact', 'after',
            '--compact-require', 'CaseID-104']
    with patch.object(sys, 'argv', argv), patch.object(TextTurn, 'run', return_value={'text': 'omitted'}) as model:
        for _ in range(2):
            assert Cli.main() == 1
            error = capsys.readouterr().err
            assert '压缩后的迁入内容缺少' in error and 'CaseID-104' not in error
        assert model.call_count == 1
    assert source.read_bytes() == original and not target.exists()
    assert not list(runs.glob('transfer-*/target.json'))


@pytest.mark.parametrize("mode", ["before", "after"])
def test_takeout_is_filtered_before_staging_or_billing(tmp_path, mode):
    from test_gemini_takeout import build_takeout_export
    source = tmp_path / "MyActivity.json"
    source.write_bytes(build_takeout_export())
    runs, target = tmp_path / "runs", tmp_path / "claude"
    with patch("go_provider.complete", return_value={"text": "Selected summary"}) as model:
        cli("transfer", "--from", "gemini-app", "--source-file", source, "--takeout-chat", "mc123",
            "--to", "claude-code", "--project", tmp_path, "--target-home", target, "--backup-dir", runs,
            "--compact", mode, "--compact-provider", "opencode-go", "--compact-model", "kimi-k3",
            "--keep-recent", "0")
    prompt = model.call_args.args[0]
    assert "Synthetic prompt" in prompt and "Second answer" in prompt
    assert "UNRELATED_CHAT" not in prompt and "hidden script" not in prompt
    assert not any(b"UNRELATED_CHAT" in p.read_bytes() for p in runs.rglob("*") if p.is_file())
    assert source.read_bytes() == build_takeout_export()


@pytest.mark.parametrize('target', ['opencode', 'opencode-desktop'])
@pytest.mark.parametrize('mode,model', [('before', 'kimi-k3'), ('after', 'opencode-go/'),
                                        ('after', ' /kimi-k3')])
def test_invalid_opencode_model_stops_before_compaction(tmp_path, capsys, target, mode, model):
    from opencode_session import OpenCodeSession

    home, destination = tmp_path / 'source', tmp_path / 'target'
    sid, _ = ClaudeSession.import_rows(home, tmp_path, [SessionFlow.row('u', 'user', 'Hello')],
                                       'opencode-preflight', 'test')
    argv = ['mindskiff.py', 'transfer', '--from', 'claude-code', '--session', sid,
            '--source-home', str(home), '--to', target, '--target-home', str(destination),
            '--project', str(tmp_path), '--backup-dir', str(tmp_path / 'backups'), '--model', model,
            '--compact', mode, '--compact-provider', 'opencode-go', '--compact-model', 'kimi-k3']
    with (patch.object(sys, 'argv', argv), patch.object(OpenCodeSession, 'executable') as cli_path,
          patch('go_provider.complete') as go):
        assert Cli.main() == 1
    assert '--model provider/model' in capsys.readouterr().err
    cli_path.assert_not_called()
    go.assert_not_called()
    assert not destination.exists()
    assert OpenCodeSession.selection('gateway/org/model') == ('gateway', 'org/model')


def test_zcode_oversize_does_not_create_target_or_bill(tmp_path, capsys):
    home, target = tmp_path / 'source', tmp_path / 'profile' / '.zcode'
    sid, _ = ClaudeSession.import_rows(home, tmp_path, [SessionFlow.row('u', 'user', 'long' * 4000)],
                                       'big', 'test')
    argv = ['mindskiff.py', 'transfer', '--from', 'claude-code', '--session', sid,
            '--source-home', str(home), '--to', 'zcode', '--target-home', str(target),
            '--project', str(tmp_path), '--context-window', '1024', '--reserve-tokens', '256',
            '--backup-dir', str(tmp_path / 'backups')]
    with patch.object(sys, 'argv', argv), patch.object(TextTurn, 'run') as turn:
        assert Cli.main() == 1
    assert '历史超过目标预算' in capsys.readouterr().err
    turn.assert_not_called()
    assert not target.exists()


def cli(*args):
    with patch.object(sys, 'argv', ['mindskiff.py', *map(str, args)]):
        assert Cli.main() == 0


@pytest.mark.parametrize('mode', ['before', 'after'])
def test_roundtrip_smaller_new_prefix_and_original_bytes(tmp_path, mode, capsys):
    project = tmp_path / 'project'
    project.mkdir()
    rows = [SessionFlow.row(str(i), 'user' if i % 2 == 0 else 'assistant', f'old-{i}') for i in range(8)]
    original, path = ClaudeSession.import_rows(tmp_path / 'a', project, rows, 'sample', 'test')
    original_data = [json.loads(x) for x in path.read_bytes().splitlines()]
    original_data[1]['message']['content'].append({'type': 'thinking', 'signature': 'PRIVATE', 'thinking': 'hidden'})
    before = ClaudeSession.encode(original_data)
    path.write_bytes(before)
    with patch.object(TextTurn, 'run', return_value={'text': 'carry marker'}) as model:
        cli('transfer', '--from', 'claude-code', '--session', original, '--source-home', tmp_path/'a',
            '--to', 'claude-desktop', '--target-home', tmp_path/'b', '--compact', mode, '--keep-recent', 2,
            '--backup-dir', tmp_path)
        call = model.call_args.args
        assert call[0] == ('claude-code' if mode == 'before' else 'claude-desktop')
        assert 'PRIVATE' not in call[2] and 'hidden' not in call[2]
    migration = next(tmp_path.glob('transfer-*'))
    receipt = json.loads((migration / 'target.json').read_bytes())
    assert receipt['returnPoint']['originalRowCount'] == 8 and receipt['returnPoint']['rowCount'] == 3
    target, session = Path(receipt['path']), receipt['sessionId']
    tip = ClaudeSession.tip(target.read_bytes(), session)
    delta = [SessionFlow.row('new', 'user', 'returned question')]
    with target.open('ab') as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(delta, session, project, tip)))
    for _ in range(2):
        cli('return', '--migration', migration, '--backup-dir', tmp_path)
        after = path.read_bytes()
        assert after.startswith(before) and after.count(b'returned question') == 1 and b'carry marker' not in after
    assert (migration / 'source' / 'native.jsonl').read_bytes() == before
    first_tip = ClaudeSession.tip(after, original)
    tip = ClaudeSession.tip(target.read_bytes(), session)
    more = [SessionFlow.row('answer', 'assistant', 'follow-up answer')]
    with target.open('ab') as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(more, session, project, tip)))
    cli('return', '--migration', migration, '--backup-dir', tmp_path)
    extended = path.read_bytes()
    assert extended.startswith(after) and extended.count(b'follow-up answer') == 1
    assert ClaudeSession.tip(extended, original)['parentUuid'] == first_tip['uuid']
    assert any(backup.read_bytes() == after for backup in tmp_path.glob('return-*/' + path.name))
    cli('return', '--migration', migration, '--backup-dir', tmp_path)
    assert path.read_bytes() == extended
    path.write_bytes(after.replace(b'returned question', b'local edit'))
    with patch.object(sys, 'argv', ['mindskiff.py', 'return', '--migration', str(migration),
                                    '--backup-dir', str(tmp_path)]):
        assert Cli.main() != 0
    assert '其他新增内容' in capsys.readouterr().err
    assert b'local edit' in path.read_bytes() and b'follow-up answer' not in path.read_bytes()


@pytest.mark.parametrize('compact', ['before', 'after'])
@pytest.mark.parametrize('destination', ['original', 'new'])
def test_claude_compaction_return_archives_checked_receiver(tmp_path, compact, destination):
    project = tmp_path / 'project'
    project.mkdir()
    rows = [SessionFlow.row(str(i), 'user' if i % 2 == 0 else 'assistant', f'old-{i}') for i in range(8)]
    original, source_path = ClaudeSession.import_rows(tmp_path / 'a', project, rows, 'sample', 'test')
    with patch.object(TextTurn, 'run', return_value={'text': 'carry marker'}):
        cli('transfer', '--from', 'claude-code', '--session', original, '--source-home', tmp_path/'a',
            '--to', 'claude-desktop', '--target-home', tmp_path/'b', '--compact', compact, '--keep-recent', 2,
            '--backup-dir', tmp_path)
    migration = next(tmp_path.glob('transfer-*'))
    receipt = json.loads((migration / 'target.json').read_bytes())
    target, session = Path(receipt['path']), receipt['sessionId']

    # Add private Claude fields and a session-owned tool asset after migration.
    receiver = [json.loads(line) for line in target.read_bytes().splitlines()]
    assistant = next(event for event in receiver if event.get('type') == 'assistant')
    assistant['message']['content'].append({'type': 'thinking', 'thinking': 'receiver private thought',
                                             'signature': 'signed-by-receiver'})
    receiver_raw = ClaudeSession.encode(receiver)
    target.write_bytes(receiver_raw)
    tool_asset = target.parent / session / 'tool-results' / 'result.txt'
    tool_asset.parent.mkdir(parents=True)
    tool_asset.write_bytes(b'receiver tool result\x00bytes')
    tip = ClaudeSession.tip(receiver_raw, session)
    delta = [SessionFlow.row('return-user', 'user', 'return request'),
             SessionFlow.row('return-assistant', 'assistant', 'return answer')]
    with target.open('ab') as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(delta, session, project, tip)))
    checked_receiver = target.read_bytes()
    source_before = source_path.read_bytes()

    args = ['return', '--migration', migration, '--backup-dir', tmp_path, '--original-file', source_path]
    if destination == 'new':
        args += ['--destination', 'new']
    cli(*args)

    run = next(tmp_path.glob('return-*'))
    continuation = run / 'continuation' / 'session.json'
    archived = SessionFlow.verify(continuation)
    raw_path = continuation.with_name(archived['raw_file'])
    archived_raw = raw_path.read_bytes()
    assert archived_raw == checked_receiver
    assert b'signed-by-receiver' in archived_raw and b'receiver private thought' in archived_raw
    owned = next(asset for asset in archived['owned_assets'] if asset['path'].endswith('tool-results/result.txt'))
    assert (continuation.parent / 'assets' / owned['path']).read_bytes() == b'receiver tool result\x00bytes'
    # Later receiver writes do not rewrite the evidence captured for this return.
    with target.open('ab') as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(
            [SessionFlow.row('later', 'user', 'after snapshot')], session, project,
            ClaudeSession.tip(target.read_bytes(), session))))
    assert SessionFlow.verify(continuation)['raw_sha256'] == archived['raw_sha256']
    assert raw_path.read_bytes() == checked_receiver

    if destination == 'original':
        assert source_path.read_bytes().startswith(source_before)
        result = source_path.read_bytes()
    else:
        assert source_path.read_bytes() == source_before
        branch = json.loads((run / 'target.json').read_bytes())
        assert branch['sessionId'] != original
        result = Path(branch['path']).read_bytes()
    assert b'return answer' in result
    assert b'signed-by-receiver' not in result and b'receiver private thought' not in result


def test_claude_return_archive_failure_does_not_write_source(tmp_path, capsys):
    project = tmp_path / 'project'
    project.mkdir()
    rows = [SessionFlow.row('old-user', 'user', 'old question'),
            SessionFlow.row('old-answer', 'assistant', 'old answer')]
    original, source_path = ClaudeSession.import_rows(tmp_path / 'a', project, rows, 'sample', 'test')
    with patch.object(TextTurn, 'run', return_value={'text': 'carry marker'}):
        cli('transfer', '--from', 'claude-code', '--session', original, '--source-home', tmp_path/'a',
            '--to', 'claude-desktop', '--target-home', tmp_path/'b', '--compact', 'after', '--keep-recent', 1,
            '--backup-dir', tmp_path)
    migration = next(tmp_path.glob('transfer-*'))
    receipt = json.loads((migration / 'target.json').read_bytes())
    target, session = Path(receipt['path']), receipt['sessionId']
    tip = ClaudeSession.tip(target.read_bytes(), session)
    with target.open('ab') as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(
            [SessionFlow.row('u', 'user', 'new question'), SessionFlow.row('a', 'assistant', 'new answer')],
            session, project, tip)))
    before = source_path.read_bytes()
    with patch.object(SessionFlow, 'capture_raw', side_effect=OSError('archive write failed')):
        with patch.object(sys, 'argv', ['mindskiff.py', 'return', '--migration', str(migration),
                                        '--backup-dir', str(tmp_path), '--original-file', str(source_path)]):
            assert Cli.main() != 0
    assert 'archive write failed' in capsys.readouterr().err
    assert source_path.read_bytes() == before


@pytest.mark.parametrize('missing', ['ephemeral', 'sandbox', 'approvalPolicy', None])
def test_summary_thread_must_confirm_isolation(tmp_path, missing):
    from unittest.mock import Mock
    job = dict(job_id='compaction', profile=dict(Runner.DEFAULTS['codex'], store_paths={'CODEX_HOME': str(tmp_path)}),
               cwd=str(tmp_path), text_only=True, agent='codex')
    task = TaskServer(job, Mock())
    response = {'cwd': str(tmp_path), 'thread': {'id': 'summary', 'ephemeral': True},
                'model': 'selected', 'sandbox': {'type': 'readOnly'}, 'approvalPolicy': 'never'}
    task.call = Mock(return_value=response)
    if missing:
        (response['thread'] if missing == 'ephemeral' else response).pop(missing)
        with pytest.raises(AgentError, match='临时只读'):
            task.open_thread()
    else:
        task.open_thread()
    task.call.assert_called_once_with('thread/start', {'cwd': str(tmp_path), 'sandbox': 'read-only',
                                                       'ephemeral': True, 'approvalPolicy': 'never'})
