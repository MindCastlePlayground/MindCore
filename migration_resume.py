"""Bind a background continuation to the receiving side of a local transfer."""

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
        from mindcore import PortableMigration
        source = SessionFlow.verify(self.folder / 'source' / 'session.json')
        point = self.point
        if (source['provider'] != self.receipt['sourceProvider']
                or source['native_session_id'] != self.receipt['sourceSessionId']
                or source['raw_sha256'] != point['originalSha256']
                or len(source['records']) != point.get('originalRowCount', point['rowCount'])):
            raise AgentError('原会话快照与迁移回执不一致')
        # Resolve executables only from the active launcher configuration.
        cli = profile['command'] if self.kind == 'opencode' else None
        if cli and point.get('opencodeCli') and Path(cli).resolve() != Path(point['opencodeCli']):
            raise AgentError('当前 OpenCode 启动程序与迁移时不同，请在本地配置中指定同一程序')
        rows = PortableMigration.target_history(self.receipt, point, 60, opencode_cli=cli, resume_profile=profile)
        PortableMigration.verify_prefix(rows, point)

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
        if self.kind == 'codex' and go != (requested or '').startswith(Runner.GO_PREFIX):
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
