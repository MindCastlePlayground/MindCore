from unittest.mock import patch

from agent_matrix import CLIENTS, CONTEXT_TARGETS, MANUAL_TARGETS, READ_ONLY, matrix, render
from agent_runner import Runner
from mindskiff import PortableMigration
from session_flow import SessionFlow


def test_explicit_codex_visible_copy():
    for source in ('codex', 'codex-desktop'):
        for target in ('dsh', 'trae-ide'):
            row, = matrix(source, target)
            assert row['new_branch'] == 'native'
            assert row['codex_visible_copy'] == '--codex-visible-copy'
            assert row['codex_visible_turns'] == '--codex-visible-turns'
            assert '--codex-visible-turns' in render([row])
            assert '--destination new --codex-visible-copy' in render([row])
        takeout, = matrix(source, 'gemini-app')
        assert not takeout['codex_visible_copy']
        assert takeout['manual_context']['codex_visible_copy'] == '--codex-visible-copy'
        assert takeout['manual_context']['codex_visible_turns'] == '--codex-visible-turns'
    assert {(r['source'], r['target'], r['host_turn_replay']['destination']) for r in matrix()
            if r['host_turn_replay']} == {('codex-desktop', 'agy', 'original'), ('codex-desktop', 'dsh', 'new')}
    assert not matrix('claude-code', 'dsh')[0]['codex_visible_copy']
    assert not matrix('codex', 'grok-bot')[0]['codex_visible_copy']
    checked = [r for r in matrix() if r['host_copy_replay']]
    assert [(r['source'], r['target']) for r in checked] == [('codex-desktop', 'dsh')]
    assert '两轮问答并续聊' in render(checked)


def test_desktop_discovery_distinguishes_browser_shortcut():
    from local_agents import _web_shortcut
    assert _web_shortcut(r'C:\Chrome\User Data\Default\Web Applications\_crx_123\Grok.ico')
    assert not _web_shortcut(r'"C:\Apps\Grok\grok-app.exe"')


def test_inventory_and_independent_registrations():
    assert set(CLIENTS) <= set(PortableMigration.TARGETS)
    assert all(client in SessionFlow.FORMATS for client in CLIENTS)
    assert all(client in Runner.DEFAULTS for client in CLIENTS)


def test_migration_resume_requires_import_and_explicit_executor():
    assert matrix('gemini-app', 'dsh-desktop')[0]['migration_resume_via'] == ['dsh-desktop', 'dsh']
    agy = matrix('dsh', 'agy-desktop')[0]
    assert agy['migration_resume_via'] == ['agy'] and not agy['resume']
    assert '--migration' in render([agy])
    for target in ('trae-ide', 'gemini-app', 'grok-agents', 'grok-ide', 'void'):
        assert matrix('codex', target)[0]['migration_resume_via'] == []
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'agy-desktop': {}, 'unknown': {}}):
        assert matrix('dsh', 'agy-desktop', local=True)[0]['migration_resume_via'] == []
        assert matrix('unknown', 'dsh', local=True)[0]['migration_resume_via'] == []


def test_return_resume_uses_source_runtime_and_separate_evidence():
    from test_return_resume import SOURCES
    tested = [row for row in matrix() if row['return_resume_replay']]
    assert {(row['source'], row['target']) for row in tested} == {(s, 'dsh') for s in SOURCES}
    for row in tested:
        proof = row['return_resume_replay']
        assert proof['executor'] in row['return_resume_via']
        assert proof['destinations'] == ['original', 'new']
        assert proof['delta_recalled']
    assert '原会话及分支' in render(tested)
    assert matrix('agy-desktop', 'dsh')[0]['return_resume_via'] == ['agy']
    assert matrix('dsh', 'agy-desktop')[0]['return_resume_via'] == ['dsh']
    assert not matrix('dsh', 'agy-desktop')[0]['return_resume_replay']
    for source, target in [('gemini-app', 'dsh'), ('trae-ide', 'dsh'), ('void', 'dsh'),
                           ('grok-ide', 'dsh'), ('codex', 'grok-bot')]:
        assert not matrix(source, target)[0]['return_resume_via']
    with patch('agent_matrix.inventory', return_value={'agy-desktop': {}, 'dsh': {}}):
        assert not matrix('agy-desktop', 'dsh', local=True)[0]['return_resume_via']


def test_receipt_replay_documents_only_the_tested_direction_and_store():
    tested = [r for r in matrix() if r['migration_resume_replay']]
    assert len(tested) == 23
    assert len({r['target'] for r in tested}) == 17
    assert all(r['migration_resume_replay']['executor'] in r['migration_resume_via'] for r in tested)
    assert sum(r['migration_resume_replay']['return_original'] for r in tested) == 21
    assert sum(r['migration_resume_replay']['inference_via'] == 'test-loopback' for r in tested) == 8
    assert {(r['source'], r['target']) for r in tested if r['migration_resume_replay']['exact_prompt_verified']} == {
        ('grok-ide', 'kimi-code'), ('grok-agents', 'agy'),
        ('grok-agents', 'kimi-desktop'), ('grok-ide', 'codex-desktop'),
        ('claude-code', 'opencode-desktop'), ('grok-agents', 'claude-code'),
        ('grok-ide', 'claude-desktop'), ('grok-ide', 'dsh'), ('grok-agents', 'dsh-desktop'),
        ('claude-code', 'workbuddy'), ('grok-ide', 'zcode'), ('dsh', 'grok-app'),
        ('grok-agents', 'grok'),
    }
    assert not matrix('agy', 'grok-ide')[0]['migration_resume_replay']
    row = matrix('grok-agents', 'agy-desktop')[0]
    result = row['migration_resume_replay']
    assert (result['executor'], result['continuation_model'], result['return_branch']) == ('agy', 'native', 'projection')
    assert not row['desktop_replay'] and not row['live']


def test_matrix_counts_and_directed_relationships():
    rows = matrix()
    sources = len(PortableMigration.SOURCES)
    clients = len(set(PortableMigration.SOURCES) | set(CONTEXT_TARGETS))
    assert len(rows) == clients ** 2
    counts = {kind: sum(row['relation'] == kind for row in rows)
              for kind in ('cross-storage', 'shared-storage', 'clone')}
    native = len(PortableMigration.TARGETS) - len(MANUAL_TARGETS)
    assert counts['clone'] == native
    assert sum(counts.values()) + 2 == sources * native
    manual = [r for r in rows if r['relation'] == 'manual-file']
    assert len(manual) == sources and {r['target'] for r in manual} == {'trae-ide'}
    assert not any(r[k] for r in manual for k in ('new', 'resume', 'live', 'inbox'))
    assert all('opencode-go' in r['compact_before'] and r['compact_after'] == ['opencode-go'] for r in manual)
    assert matrix('dsh', 'trae-ide')[0]['return_input'] == 'chat-export-with-request-ids'
    assert not matrix('trae-ide', 'trae-ide')[0]['return_mode']
    assert '手动文件' in render(manual)
    zcode = matrix('zcode', 'dsh')[0]
    assert not zcode['source_read_only'] and zcode['source_by_id']
    assert zcode['source_id_condition'] == 'zcode-session-id-in-db.sqlite'
    assert zcode['return_condition'] == 'explicit-offline-source-home'
    app = matrix('grok-app', 'grok-app')[0]
    assert not app['source_read_only'] and app['source_by_id']
    assert app['return_mode'] == 'append'
    assert app['new'] and app['native_resume_by_id'] and not app['live']
    assert app['resume_condition'] == 'running-app-trusted-project-sidebar-id'
    assert app['target_condition'] == 'explicit-offline-target-home'
    assert 'grok-app（API 配置、可信项目、宿主在线）' in render([app])
    assert matrix('grok-app', 'codex')[0]['return_condition'] == 'explicit-offline-source-home'
    assert matrix('grok-app', 'codex')[0]['compact_before'] == ['opencode-go']
    trae = matrix('trae-ide', 'codex')[0]
    assert not trae['source_by_id'] and trae['source_by_file']
    assert '仅导出文件' in render([trae])
    takeout = matrix('gemini-app', 'codex')[0]
    assert takeout['source_read_only'] and not takeout['source_by_id'] and takeout['source_by_file']
    assert not takeout['return_mode'] and not takeout['new_branch']
    assert takeout['compact_before'] == ['opencode-go']
    assert '导出文件及聊天 ID' in render([takeout])
    assert matrix('codex', 'gemini-app')[0]['relation'] == 'unverified'
    assert matrix('gemini-app', 'gemini-cli')[0]['relation'] == 'cross-storage'
    assert not matrix('void', 'codex')[0]['source_read_only']
    assert matrix('void', 'codex')[0]['return_condition'] == 'explicit-offline-source-home'
    assert matrix('void', 'codex')[0]['return_mode'] == 'append'
    assert matrix('void', 'codex')[0]['compact_before'] == ['opencode-go']
    assert matrix('void', 'codex')[0]['compact_after'] == ['native', 'opencode-go']
    assert matrix('codex', 'agy-desktop')[0]['compact_after'] == ['agy-acp', 'opencode-go']
    assert matrix('codex', 'void')[0]['relation'] == 'cross-storage'
    assert matrix('codex', 'void')[0]['target_condition'] == 'explicit-offline-target-home'
    assert matrix('codex', 'zcode')[0]['target_condition'] == 'explicit-offline-target-home'
    route = matrix('codex', 'zcode')[0]
    assert route['new'] and route['native_resume_by_id'] and not route['live']
    assert route['resume_condition'] == 'isolated-zcode-profile-plan-mode'
    assert route['resume_model_condition'] == 'explicit-matching-provider-model'
    assert route['compact_after'] == ['native', 'opencode-go']
    assert route['compact_after_conditions'] == {
        'native': ['--target-home <独立配置目录>', '--compact-model provider/model'],
        'opencode-go': ['--compact-model <模型 ID>'],
    }
    assert route['compact_before_conditions'] == {
        'native': [], 'opencode-go': ['--compact-model <模型 ID>']}
    assert '--target-home <独立配置目录>' in render([route])
    assert '--compact-model <模型 ID>' in render([route])
    assert 'zcode（独立配置、指定匹配模型）' in render([route])
    assert 'workbuddy' in PortableMigration.SOURCES
    workbuddy_target = matrix('claude-code', 'workbuddy')[0]
    assert workbuddy_target['new'] and workbuddy_target['resume'] and not workbuddy_target['live']
    assert workbuddy_target['source_by_id'] and workbuddy_target['source_by_file']
    assert workbuddy_target['compact_after'] == ['native', 'opencode-go']
    assert workbuddy_target['compact_after_conditions']['native'] == [
        '--target-home <独立配置目录>', '--compact-model <模型 ID>']
    assert workbuddy_target['compact_after_conditions']['opencode-go'] == ['--compact-model <模型 ID>']
    assert 'workbuddy（独立配置、启用模型、无工具）' in render([workbuddy_target])
    workbuddy_source = matrix('workbuddy', 'codex')[0]
    assert workbuddy_source['source_by_id'] and workbuddy_source['source_by_file']
    assert not workbuddy_source['source_read_only']
    assert workbuddy_source['return_condition'] == 'explicit-offline-source-home'
    assert workbuddy_source['return_mode'] == 'append'
    assert workbuddy_source['compact_before'] == ['native', 'opencode-go']
    assert workbuddy_source['compact_before_conditions']['native'] == [
        '--source-home <独立配置目录>', '--compact-model <模型 ID>']
    assert workbuddy_source['compact_before_conditions']['opencode-go'] == ['--compact-model <模型 ID>']
    assert sum(row['live'] for row in rows) == 2 * clients
    host = matrix('grok-agents', 'aider')[0]
    assert host['return_mode'] == 'append' and host['new_branch'] == 'projection'
    assert host['source_id_condition'] == 'agent-host-session-id' and not host['source_read_only']
    assert host['return_condition'] == 'explicit-offline-source-home+intact-state+complete-text-turns'
    assert host['compact_before'] == ['opencode-go']
    into_host = matrix('grok-ide', 'grok-agents')[0]
    assert into_host['target_condition'] == 'explicit-offline-target-home+optional-leading-summary+complete-text-turns'
    assert not any(into_host[k] for k in ('new', 'resume', 'live'))
    assert into_host['compact_before'] == into_host['compact_after'] == ['opencode-go']
    assert matrix('dsh', 'grok-agents')[0]['compact_before'] == ['native', 'opencode-go']
    assert '可带首条摘要' in render([into_host])
    ide = matrix('grok-ide', 'agy-desktop')[0]
    assert ide['return_mode'] == 'append' and ide['new_branch'] == 'projection'
    assert ide['return_condition'] == 'explicit-offline-source-home+intact-state+complete-text-turns'
    inbound = matrix('agy-desktop', 'grok-ide')[0]
    assert inbound['relation'] == 'cross-storage'
    assert inbound['target_condition'] == 'explicit-offline-target-home+registered-project+optional-leading-summary+complete-text-turns'
    assert not inbound['new'] and not inbound['resume'] and not inbound['live']
    assert inbound['compact_before'] == ['agy-acp', 'opencode-go']
    assert inbound['compact_after'] == ['opencode-go']
    assert ide['compact_after'] == ['agy-acp', 'opencode-go']
    assert 'agy ACP' in render([ide])
    with patch('agent_matrix.inventory', return_value={'agy-desktop': {}, 'dsh': {}}):
        assert matrix('dsh', 'agy-desktop', local=True)[0]['compact_after'] == ['opencode-go']
    assert matrix('dsh', 'grok-ide')[0]['compact_before'] == ['native', 'opencode-go']
    assert '可带首条摘要' in render([inbound])
    assert matrix('agy','agy-desktop')[0]['relation'] == 'separate-homes'
    assert matrix('agy','aider')[0]['resume_condition'] == 'history-file-only'
    aider = matrix('agy', 'aider')[0]
    assert not aider['native_resume_by_id']
    assert aider['resume_model_condition'] == 'opencode-go-only'
    cursor = matrix('grok-ide', 'agy')[0]
    assert cursor['source_by_id'] and cursor['source_id_condition'] == 'cursor-composer-id-in-state.vscdb'
    assert matrix('kimi-code', 'codex-desktop')[0]['live_condition'] == 'requires-bound-session'
    assert sum(row['dialogue'] for row in rows) == 2
    assert matrix(source='claude-desktop', target='codex-desktop')[0]['relation'] == 'cross-storage'
    assert matrix(source='codex-desktop', target='claude-desktop')[0]['relation'] == 'cross-storage'
    assert matrix(source='claude-desktop', target='codex-desktop')[0]['live']
    assert not matrix(source='codex-desktop', target='codex')[0]['live']


def test_directional_fields_and_filters():
    rows = matrix(source='opencode', target='codex')
    row = rows[0]
    assert (row['source'], row['target']) == ('opencode', 'codex')
    assert row['return_mode'] == 'opencode:queue'
    assert row['inbox'] and row['source_by_id']
    assert row['source_by_file']
    assert row['native_resume_by_id']
    assert row['transport'] == Runner.DEFAULTS['codex']['transport']
    reverse = matrix(source='codex', target='opencode')[0]
    assert reverse['return_mode'] == 'append'
    assert row['resume'] == ('codex' in Runner.DEFAULTS)
    assert len(matrix(source='codex')) == len(set(PortableMigration.SOURCES) | set(CONTEXT_TARGETS))
    assert len(matrix(target='codex')) == len(set(PortableMigration.SOURCES) | set(CONTEXT_TARGETS))
    rendered = render(rows)
    assert '静态代码能力' in rendered
    assert [cell.strip() for cell in rendered.splitlines()[-1].split('|')][4:8] == ['是', '是', '否', '否']
    assert all(header in rendered for header in ('迁移', '回迁', '新建', '续接', '原位', '双端协作', '后台协议'))
    assert '需绑定' in render(matrix(source='claude-desktop', target='codex-desktop'))
    assert '仅 OpenCode Go' in render(matrix(source='agy', target='aider'))


def test_desktop_replay_is_for_a_specific_direction_and_does_not_enable_live_dispatch():
    rows = [r for r in matrix() if r['desktop_replay']]
    assert {(r['source'], r['target']) for r in rows} == {
        ('dsh', 'void'), ('dsh', 'kimi-desktop'), ('kimi-code', 'dsh-desktop'), ('dsh', 'opencode-desktop'),
        ('dsh', 'grok-app'), ('dsh', 'zcode')}
    zcode = matrix('dsh', 'zcode')[0]
    assert zcode['desktop_registration'] == 'zcode:register-project-and-reopen'
    assert zcode['desktop_replay']['tested_version'] == '4.2.0'
    assert all(r['desktop_visible'] == 'tested-isolated' and not r['live'] for r in rows)
    assert '0.2.3-alpha.2' in render(rows)
    assert matrix('dsh-desktop', 'kimi-desktop')[0]['desktop_visible'] == 'unverified'
    assert matrix('kimi-desktop', 'dsh')[0]['desktop_replay'] is None


def test_delegated_session_visibility_is_target_only_and_separate_from_live_and_import():
    routes = matrix(source='claude-code')
    shown = {r['target']: r for r in routes if r['dispatch_desktop_replay']}
    assert set(shown) == {'dsh-desktop', 'kimi-desktop', 'opencode-desktop', 'zcode', 'grok-app'}
    for row in shown.values():
        evidence = row['dispatch_desktop_replay']
        assert evidence['scope'] == 'target-only' and evidence['same_session']
        assert evidence['inbox_ack'] and evidence['visible_after_open']
        assert row['new'] and row['resume'] and not row['live']
        assert not row['desktop_replay'] and row['desktop_visible'] == 'unverified'
        assert evidence['tested_version'] in render([row])
    assert '委派后可见' in render(routes)
    assert not matrix('dsh', 'void')[0]['dispatch_desktop_replay']
    assert not matrix('dsh', 'workbuddy')[0]['dispatch_desktop_replay']


def test_codex_host_delivery_is_separate_from_migration_and_gui_restart():
    replay = matrix('dsh', 'codex-desktop')[0]
    assert replay['host_replay']['return_original'] and not replay['host_replay']['restart']
    assert not replay['desktop_replay'] and not replay['host_live']
    assert '宿主续聊（未重启）' in render([replay])
    live = matrix('codex-desktop', 'codex-desktop')[0]
    assert live['host_live']['sender'] == 'send_message_to_thread'
    assert not live['host_live']['sends_automatically'] and not live['host_replay']
    assert '宿主投递' in render([live])
    assert not matrix('codex', 'codex-desktop')[0]['host_live']
    returned = matrix('codex-desktop', 'aider')[0]
    assert returned['host_return_replay']['return_branch'] == 'native'
    assert not returned['host_return_replay']['delta_in_turn_list']
    assert not returned['host_replay'] and not returned['desktop_replay']
    assert '回原线程及分支续聊' in render([returned])
    assert not matrix('aider', 'codex-desktop')[0]['host_return_replay']


def test_invalid_aliases_raise_value_error():
    for kwargs in ({'source': 'not-registered'}, {'target': 'not-registered'}):
        try:
            matrix(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f'expected ValueError for {kwargs}')


def test_local_matrix_uses_mock_inventory_only():
    mock_inventory = {
        'codex': {'kind': 'cli'},
        'codex-desktop': {'kind': 'desktop'},
        'grok-ide': {'kind': 'desktop'},
        'workbuddy': {'kind': 'desktop'},
    }
    with patch('agent_matrix.inventory', return_value=mock_inventory) as discover:
        rows = matrix(local=True)
    discover.assert_called_once_with()
    assert len(rows) == 4 ** 2
    workbuddy = next(r for r in rows if r['source'] == r['target'] == 'workbuddy')
    assert workbuddy['documented_history_api'] and workbuddy['documented_send_api']
    assert workbuddy['new'] and workbuddy['resume'] and not workbuddy['live']
    assert workbuddy['source_by_id'] and workbuddy['source_by_file']
    assert workbuddy['compact_before'] == ['native', 'opencode-go']
    assert workbuddy['compact_after'] == ['native', 'opencode-go']
    assert {row['source'] for row in rows} == set(mock_inventory)
    assert {row['target'] for row in rows} == set(mock_inventory)


def test_agy_acp_replay_is_separate_from_desktop_visibility_and_dispatch():
    for source, history in [('dsh', 'after-summary-and-tail'), ('claude-code', 'after-summary-only')]:
        row = matrix(source, 'agy-desktop')[0]
        assert row['acp_store_replay']['history'] == history
        assert row['desktop_visible'] == 'unverified' and row['desktop_replay'] is None
        assert not any(row[k] for k in ('new', 'resume', 'live'))
        assert '桌面窗口显示待验' in render([row])
    assert not matrix('agy', 'agy-desktop')[0]['acp_store_replay']


def test_local_unverified_routes_have_no_transfer_compaction_or_return():
    # Include SOLO, which has no registered source format, and omit Gemini CLI.
    catalog = set(PortableMigration.SOURCES) | set(PortableMigration.TARGETS)
    mock_inventory = {name: {'kind': 'static'} for name in catalog - {'gemini-cli'}}
    mock_inventory.update({'trae-solo': {'kind': 'static'}, 'grok-bot': {'kind': 'static'}})
    with patch('agent_matrix.inventory', return_value=mock_inventory):
        rows = matrix(local=True)

    supported = {name for name in mock_inventory if name in SessionFlow.FORMATS}
    unsupported = set(mock_inventory) - supported
    readonly_targets = (set(READ_ONLY) & set(mock_inventory)) - set(MANUAL_TARGETS)
    unverified_targets = unsupported | readonly_targets
    expected = {
        (source, target)
        for source in mock_inventory
        for target in mock_inventory
        if source in unsupported or target in unverified_targets
    }
    actual_rows = [row for row in rows if row['relation'] == 'unverified']
    actual = {(row['source'], row['target']) for row in actual_rows}

    assert actual == expected
    assert not any(r["transfer_blockers"] for r in rows if r["relation"] != "unverified")
    assert len(actual) == len(unsupported) * len(mock_inventory) + len(supported) * len(unverified_targets)
    materials = [row for row in rows if row['manual_context']]
    assert len(materials) == 69
    assert sum(bool(row['manual_context']['return_mode']) for row in materials) == 20
    assert not any(r['new'] or r['resume'] or r['migration_resume_via'] for r in materials)
    assert all(row['manual_context']['compact_after'] == ['opencode-go'] for row in materials)
    assert matrix('opencode', 'gemini-app')[0]['manual_context']['return_mode'] == 'opencode:queue'
    assert matrix('grok-app', 'gemini-app')[0]['manual_context']['requires_linked_cli']
    assert 'intact-state' in matrix('grok-ide', 'gemini-app')[0]['manual_context']['return_condition']
    assert '--compact-model' in render(matrix('dsh', 'gemini-app'))
    bot = matrix('grok-bot', 'dsh')[0]
    assert bot['source_read_only'] and bot['source_by_id'] and not bot['source_by_file']
    assert not bot['return_mode'] and not bot['new_branch'] and '只读缓存文字' in render([bot])
    assert matrix('grok-bot', 'gemini-app')[0]['manual_context']['return_mode'] is None
    assert '--manual-context' in render(matrix('dsh', 'trae-solo'))
    for row in actual_rows:
        assert row['return_mode'] is None and row['new_branch'] is None
        assert row['compact_before'] == row['compact_after'] == []
        assert row['compact_before_conditions'] == row['compact_after_conditions'] == {}
        assert not row['requires_linked_cli']

    # Delivery and delegation capabilities describe the target itself. A
    # source with unknown storage can still route to a known writable target;
    # the reverse direction cannot inherit that target's capabilities.
    unknown_source_to_codex = next(row for row in rows
                                   if row['source'] == 'trae-solo' and row['target'] == 'codex')
    assert unknown_source_to_codex['relation'] == 'unverified'
    assert unknown_source_to_codex['transfer_blockers'] == ['source-read-unverified']
    assert unknown_source_to_codex['new'] and unknown_source_to_codex['resume']
    assert unknown_source_to_codex['inbox'] and not unknown_source_to_codex['live']
    codex_to_unknown_target = next(row for row in rows
                                   if row['source'] == 'codex' and row['target'] == 'trae-solo')
    assert codex_to_unknown_target['relation'] == 'unverified'
    assert codex_to_unknown_target['transfer_blockers'] == ['target-write-unverified']
    combined = next(r for r in rows if (r['source'], r['target']) == ('trae-solo', 'gemini-app'))
    assert combined['transfer_blockers'] == ['source-read-unverified', 'target-read-only']
    assert '来源读取待验、目标只读' in render([combined])
    assert not codex_to_unknown_target['new'] and not codex_to_unknown_target['resume']
    assert not codex_to_unknown_target['inbox'] and not codex_to_unknown_target['live']
