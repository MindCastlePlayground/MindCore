"""Bind a background continuation to the exact session named by a transfer or return."""

import hashlib
import json
import os
from pathlib import Path

from agent_matrix import receipt_runners
from agent_runner import AgentError, Runner
from opencode_session import OpenCodeSession
from session_flow import SessionFlow


def _directory(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise AgentError('迁移回执缺少绝对目录')
    directory = Path(value).resolve(strict=True)
    if not directory.is_dir() or directory != Path(value):
        raise AgentError('迁移时的项目或会话目录已改变')
    return directory


def _content_digest(rows):
    # A new native branch assigns different row IDs even when it keeps every turn.
    values = [(row['kind'], row['role'], row['text']) for row in rows]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()


def return_binding(args, source, delta, *, branch=None):
    """Record the original project and store without copying conversation data."""
    provider = source['provider']
    if not args.migration or not receipt_runners(provider):
        return {}
    from session_branch import _branch_home
    kind = SessionFlow.FORMATS[provider]
    locator = json.loads((args.migration / 'target.json').read_bytes())['returnPoint']
    project = branch.get('project') if branch else locator.get('originalProject') or locator.get('project')
    if not project:
        return {}
    rows = source['records'] + delta['records']
    point = {'project': str(project), 'originalSha256': source['raw_sha256'],
             'originalRowCount': len(source['records']), 'rowCount': len(rows),
             'prefixSha256': _content_digest(rows), 'sourceSnapshot': str(args.original.resolve())}
    result = {'sourceProvider': provider, 'provider': provider, 'sourceSessionId': source['native_session_id'],
              'destination': 'new' if branch else 'original',
              'projectMapping': {'primary': str(project)}, 'resumePoint': point}
    if kind == 'codex':
        home = args.codex_home
        point['codexProjection'] = source.get('codex_projection', SessionFlow.CODEX_BEFORE_ABORT_FILTER)
        # The source model is not the one chosen for the intermediate client.
        from codex_lineage import uses_go
        with args.original.with_name(source['raw_file']).open('rb') as stream:
            go = uses_go(next((line for line in stream if line.strip()), b'{}'))
        if go:
            point['codexProvider'] = 'mindcore_go'
    elif kind == 'opencode':
        home = (args.branch_home if branch else None) or args.opencode_home
        if not home:
            database = locator.get('originalOpenCodeDb')
            if not database:
                return {}
            result['database'] = point['targetOpenCodeDb'] = database
        if args.opencode_cli:
            point['opencodeCli'] = str(args.opencode_cli.resolve())
    else:
        try:
            home = _branch_home(args, kind)
        except (ValueError, OSError):
            # Some legacy file-only exports have no discoverable native store.
            return {}
    if home:
        point['targetHome'] = str(home.resolve())
    if kind == 'claude':
        point['claudeProjection'] = SessionFlow.CLAUDE_PROJECTION
    if kind == 'grok-app':
        from grok_app import GrokAppHistory
        sid = branch['sessionId'] if branch else source['native_session_id']
        result['agentSessionId'] = GrokAppHistory.entry(home, sid)['agentSessionId']
    if branch and args.branch_model and kind in ('opencode', 'zcode'):
        result['requestedModel'] = args.branch_model
    return result


class MigrationResume:
    def __init__(self, folder, agent, *, expected=None):
        self.folder = Path(folder).resolve(strict=True)
        raw = (self.folder / 'target.json').read_bytes()
        self.reference = {'directory': str(self.folder), 'sha256': hashlib.sha256(raw).hexdigest()}
        if expected is not None and self.reference != expected:
            raise AgentError('迁移回执与上一次任务不一致')
        try:
            self._read(json.loads(raw), agent)
        except (KeyError, TypeError, AttributeError) as error:
            raise AgentError('迁移回执字段缺失或格式错误') from error

    def _read(self, receipt, agent):
        self.receipt = receipt
        if not isinstance(receipt, dict) or agent not in receipt_runners(receipt.get('provider')):
            raise AgentError('请明确选择与迁入端相符的后台执行端，不能改投其他 Agent')
        self.agent = agent
        self.kind = SessionFlow.FORMATS[agent]
        if receipt.get('modelBindingFailed'):
            raise AgentError('迁入时的原生模型绑定未完成，请先修复模型配置')
        self.point = receipt.get('returnPoint') or receipt.get('resumePoint')
        if not isinstance(self.point, dict) or not self.point.get('prefixSha256'):
            raise AgentError('回执缺少迁入时的历史校验信息，请重新迁移或按已核实的会话 ID 续聊')
        self.project = _directory(self.point['project'])
        if self.project != _directory(receipt['projectMapping']['primary']):
            raise AgentError('迁入项目与回执不一致')
        self.session = receipt['threadId' if self.kind == 'codex' else 'sessionId']
        if not isinstance(self.session, str) or not self.session:
            raise AgentError('回执缺少迁入会话 ID')
        self.returned = receipt.get('destination') in ('original', 'new')
        if self.returned:
            if (receipt['provider'] != receipt['sourceProvider'] or
                    (self.session == receipt['sourceSessionId']) != (receipt['destination'] == 'original')):
                raise AgentError('回迁去向和会话 ID 不一致')
        self.home = None
        self.database = None
        if self.kind == 'opencode' and self.point.get('targetOpenCodeDb'):
            self.database = Path(self.point['targetOpenCodeDb'])
            if (not self.database.is_absolute() or not self.database.is_file()
                    or self.database.resolve() != self.database or self.point.get('targetHome')
                    or str(self.database) != receipt.get('database')):
                raise AgentError('OpenCode 的数据库与回执不一致')
        else:
            self.home = _directory(self.point.get('targetHome'))
            if self.kind == 'opencode' and not (self.home / 'db' / 'opencode.db').is_file():
                raise AgentError('找不到迁入时的 OpenCode 数据库')
            if (self.kind != 'gemini' and receipt.get('path')
                    and not Path(receipt['path']).resolve(strict=True).is_relative_to(self.home)):
                raise AgentError('迁入会话文件不在回执指定的库中')

    def verify(self, profile):
        from mindskiff import PortableMigration
        point = self.point
        snapshot = Path(point['sourceSnapshot']) if self.returned else self.folder / 'source' / 'session.json'
        if not snapshot.is_absolute():
            raise AgentError('回迁回执缺少原始快照路径')
        source = SessionFlow.verify(snapshot)
        if (source['provider'] != self.receipt['sourceProvider']
                or source['native_session_id'] != self.receipt['sourceSessionId']
                or source['raw_sha256'] != point['originalSha256']
                or len(source['records']) != point.get('originalRowCount', point['rowCount'])):
            raise AgentError('原会话快照与迁移回执不一致')
        # Resolve executables only from the active launcher configuration.
        cli = profile['command'] if self.kind == 'opencode' else None
        if cli and point.get('opencodeCli') and Path(cli).resolve() != Path(point['opencodeCli']):
            raise AgentError('当前 OpenCode 启动程序与迁移时不同，请在本地配置中指定同一程序')
        if self.returned and self.kind == 'opencode' and self.receipt['destination'] == 'original':
            rows = self._opencode_return(cli, profile)
        else:
            rows = PortableMigration.target_history(self.receipt, point, 60, opencode_cli=cli, resume_profile=profile)
        if self.returned:
            count = point['rowCount']
            if (type(count) is not int or count <= len(source['records']) or len(rows) < count
                    or _content_digest(rows[:count]) != point['prefixSha256']
                    or _content_digest(rows[:len(source['records'])]) != _content_digest(source['records'])):
                raise AgentError('回迁后的原始历史或新增问答与回执不一致')
        else:
            PortableMigration.verify_prefix(rows, point)

    def _opencode_return(self, cli, profile):
        import re
        if not re.fullmatch(r'ses_[A-Za-z0-9]+', self.session):
            raise AgentError('OpenCode 回迁会话 ID 无效')
        with OpenCodeSession._server(cli, Runner.environment(profile), self.project, 60) as server:
            waiting = OpenCodeSession._request(server, 60, f'/api/session/{self.session}/inbox')
            export = OpenCodeSession._request(server, 60, f'/api/experimental/session/{self.session}/export?sanitize=false')
        info = export['info']
        location = info.get('location') or export.get('location') or {}
        if (info['id'] != self.session or _directory(location.get('directory') or info.get('directory')) != self.project
                or info.get('revert')):
            raise AgentError('OpenCode 回迁项目或会话已改变')
        messages = export['messages']
        settled = {m.get('id') for m in messages}
        for item in waiting:
            if item['id'] in settled:
                continue
            body = item.get('payload', item)
            if item['type'] != 'synthetic' or (body.get('metadata') or {}).get('source') != SessionFlow.OPENCODE_RETURN:
                raise AgentError('OpenCode 原会话另有排队输入，请先核对')
            messages.append({**body, 'type': 'synthetic', 'id': item['id']})
        if not any(m.get('id') == self.receipt['delivery']['messageId'] and m['type'] == 'synthetic' for m in messages):
            raise AgentError('OpenCode 回迁内容已不在原会话或队列中')
        return SessionFlow.opencode(json.dumps(export).encode())[1]

    def profile(self, settings, model=None):
        if settings['transport'] != Runner.DEFAULTS[self.agent]['transport']:
            raise AgentError('当前执行协议与迁入端不符')
        if self.kind in ('agy', 'workbuddy', 'zcode', 'grok-app'):
            if settings.get('home') and Path(settings['home']).expanduser().resolve() != self.home:
                raise AgentError('配置中的会话目录与迁移回执不一致')
            settings = {**settings, 'home': str(self.home)}
        else:
            paths = Runner.store_paths(self.kind, self.home, self.database)
            env = settings.get('env', {})
            for key, value in paths.items():
                if key in settings.get('omit_env', ()) or (
                        key in env and Path(os.path.expandvars(env[key])).resolve() != Path(value)):
                    raise AgentError(f'配置中的 {key} 与迁移回执不一致')
            settings = {**settings, 'env': {**env, **paths}, 'store_paths': paths}
        if self.kind == 'kimi' and not (model or '').startswith(Runner.GO_PREFIX):
            from kimi_session import KimiSession
            alias = model or KimiSession.bound_model(Path(self.receipt['path']))
            _, names = KimiSession.model_env(self.home, alias)
            settings['inherit_env'] = [*settings.get('inherit_env', ()), *names]
        profile = Runner.profile(self.agent, settings)
        self.verify(profile)
        if self.kind == 'zcode':
            from zcode_runner import validate
            validate({'resume_session': self.session, 'model': model, 'cwd': self.project}, self.home)
        return profile

    def model(self, explicit):
        selected = explicit if explicit is not None else self.receipt.get('requestedModel')
        if selected is not None and (not isinstance(selected, str) or not selected.strip()
                                     or selected.startswith('-') or any(c.isspace() for c in selected)):
            raise AgentError('续聊模型 ID 无效')
        go = (selected or '').startswith(Runner.GO_PREFIX)
        if go:
            bare = selected[len(Runner.GO_PREFIX):]
            if not bare or '/' in bare:
                raise AgentError('请指定 opencode-go/<模型 ID>')
            if self.kind not in ('aider', 'codex', 'kimi', 'opencode'):
                raise AgentError('此执行端不支持直接注入 OpenCode Go 续聊')
        requested = self.receipt.get('requestedModel')
        if requested is not None and not isinstance(requested, str):
            raise AgentError('回执中的模型 ID 无效')
        if self.kind == 'codex':
            bound_go = self.point.get('codexProvider') == 'mindcore_go' if self.returned else (
                requested or '').startswith(Runner.GO_PREFIX)
            if go != bound_go:
                raise AgentError('Codex 的续聊提供方须与迁入时一致，请检查 --model')
        if self.kind == 'aider' and not go:
            raise AgentError('Aider 续聊需要 --model opencode-go/<模型 ID>')
        if self.kind in ('zcode', 'workbuddy') and not selected:
            raise AgentError('请用 --model 选择与迁入库匹配的模型')
        if self.kind == 'grok-app' and selected:
            raise AgentError('Grok App 沿用应用内模型，不能指定 --model')
        if self.kind == 'opencode':
            OpenCodeSession.selection(selected)
        return selected
