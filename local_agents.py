"""Local endpoints are detected separately from adapters and GUI reachability."""

import os
import re
from pathlib import Path

from agent_runner import AgentError, Runner


DESKTOP = {
    'codex-desktop': ('codex', 'openai.codex'), 'claude-desktop': ('claude', 'claude-3p'),
    'opencode-desktop': ('opencode',), 'kimi-desktop': ('kimi code',), 'dsh-desktop': ('deepseek harness',),
    'agy-desktop': ('antigravity',), 'grok-ide': ('grok build', 'cursor'), 'grok-agents': ('grok build',),
    'zcode': ('zcode',), 'trae-ide': ('trae',), 'trae-solo': ('trae',), 'workbuddy': ('workbuddy',),
    'grok-bot': ('grok bot',), 'gemini-app': ('gemini',), 'grok-app': ('grok',), 'chatgpt': ('chatgpt', 'openai.chatgpt'),
    'void': ('void',),
}


def _web_shortcut(icon):
    return '\\web applications\\_crx_' in str(icon).lower().replace('/', '\\')


def installations():
    if os.name != 'nt':
        return
    import winreg
    uninstall = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
    packages = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages'
    for hive, subkey in ((winreg.HKEY_CURRENT_USER, uninstall), (winreg.HKEY_LOCAL_MACHINE, uninstall),
                         (winreg.HKEY_CURRENT_USER, packages)):
        try:
            with winreg.OpenKey(hive, subkey) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        identifier = winreg.EnumKey(root, i)
                        if subkey == packages:
                            parts = identifier.split('_')
                            if len(parts) >= 2:
                                if not any(parts[0].lower() in names for names in DESKTOP.values()):
                                    continue
                                with winreg.OpenKey(root, identifier) as package:
                                    folder = winreg.QueryValueEx(package, 'PackageRootFolder')[0]
                                if not folder or not Path(folder).is_dir():
                                    continue
                                yield parts[0].lower(), parts[1]
                            continue
                        with winreg.OpenKey(root, identifier) as app:
                            name = winreg.QueryValueEx(app, 'DisplayName')[0].lower()
                            try:
                                if _web_shortcut(winreg.QueryValueEx(app, 'DisplayIcon')[0]):
                                    continue
                            except OSError:
                                pass
                            try:
                                version = winreg.QueryValueEx(app, 'DisplayVersion')[0]
                            except OSError:
                                version = ''
                            yield name.removesuffix(' (user)').removesuffix(' ' + version), version
                    except OSError:
                        continue
        except OSError:
            continue


def inventory():
    products = {}
    def version_key(value):
        return tuple(map(int, re.findall(r'\d+', value)))
    for product, version in installations():
        if product not in products or version_key(version) > version_key(products[product]):
            products[product] = version
    local = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    found = {}
    for name, profile in Runner.DEFAULTS.items():
        if name in DESKTOP:
            continue
        try:
            executable = Runner.profile(name, profile)['command']
        except (AgentError, OSError, ValueError):
            continue
        found[name] = {'kind': 'cli', 'runtime': Path(executable).name}
    for name, aliases in DESKTOP.items():
        product = next((a for a in aliases if a in products), None)
        if not product and name == 'claude-desktop' and (local / 'Claude-3p' / 'claude-code-sessions').is_dir():
            product = 'claude-3p'
        if not product and name == 'codex-desktop' and (local / 'OpenAI' / 'Codex' / 'bin').is_dir():
            product = 'codex'
        if product:
            found[name] = {'kind': 'desktop', 'product': product, 'version': products.get(product, ''),
                           'evidence': 'registration' if product in products else 'local-files'}
    return found
