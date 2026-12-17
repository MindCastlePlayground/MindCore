"""Check an installed MindSkiff wheel offline. Run with Python 3.11+ and venv support."""

import argparse
import configparser
import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import tomllib
import urllib.request
import zipfile
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 60


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(args, cwd, env, data=None):
    child = subprocess.run(args, cwd=cwd, env=env, input=data, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=TIMEOUT)
    require(child.returncode == 0, f'{Path(args[0]).name} exited with {child.returncode}')
    return child.stdout.decode('utf-8')


def failure(args, cwd, env, diagnostic):
    child = subprocess.run(args, cwd=cwd, env=env, input=b'', stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=TIMEOUT)
    message = child.stderr.decode('utf-8')
    require(child.returncode != 0 and diagnostic in message and 'Traceback' not in message,
            f'{Path(args[0]).name} did not report expected {diagnostic} error')


def environment(home, scripts):
    env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP')
           if key in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / 'local'),
               APPDATA=str(home / 'roaming'), XDG_CONFIG_HOME=str(home / 'config'),
               XDG_DATA_HOME=str(home / 'data'), PATH=str(scripts) + os.pathsep + os.defpath,
               PYTHONUTF8='1', PYTHONNOUSERSITE='1', PIP_CONFIG_FILE=os.devnull,
               PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_NO_CACHE_DIR='1')
    return env


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.tabs, self.scripts = set(), set(), []
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'id' in attrs:
            self.ids.add(attrs['id'])
        if 'data-tab' in attrs:
            self.tabs.add(attrs['data-tab'])
        if tag == 'script':
            require('src' not in attrs, 'console script is not inline')
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts.append(data)


def check_console(python, cwd, env):
    # Handle a single real request, so the command exits without killing a launcher tree.
    probe = """from http.server import ThreadingHTTPServer
from mindskiff_app import main
ThreadingHTTPServer.daemon_threads = False
ThreadingHTTPServer.serve_forever = ThreadingHTTPServer.handle_request
ThreadingHTTPServer.timeout = 30
raise SystemExit(main())
"""
    with subprocess.Popen([python, '-I', '-c', probe, 'console', '--project', '.', '--port', '0'],
                          cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True).start()
        address = lines.get(timeout=TIMEOUT).decode('utf-8').strip()
        require(re.fullmatch(r'http://127\.0\.0\.1:\d+/', address), 'invalid console address')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(address, timeout=TIMEOUT) as response:
            page = Page()
            html = response.read().decode('utf-8')
            require('<title>MindSkiff' in html, 'unexpected console title')
            require('data:image/svg+xml;base64,' in html and '--ink:' in html, 'console assets missing')
            require(html.count('data:font/woff2;base64,') == 2, 'console fonts missing')
            page.feed(html)
        require(child.wait(timeout=TIMEOUT) == 0, 'console failed to exit')
        require({'heading', 'project', 'refresh'} <= page.ids, 'console elements missing')
        require({'move', 'jobs', 'audit', 'quota', 'matrix'} <= page.tabs, 'console tabs missing')
        script = ''.join(page.scripts)
        require('fetch(' in script and '__NONCE__' not in script, 'console script missing or uninitialized')


def check_errors(cli, mcp, cwd, env):
    failure([cli, 'console', '--port', '-1'], cwd, env, '--port')
    failure([cli, 'console', '--project', 'missing-project'], cwd, env, '--project')
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        failure([cli, 'console', '--port', str(occupied.getsockname()[1])], cwd, env, '--port 0')

    for value in ('invalid', '0'):
        failure([mcp, 'serve'], cwd, {**env, 'MINDSKIFF_MAX_JOBS': value}, 'MINDSKIFF_MAX_JOBS')
    file = cwd / 'file.txt'
    file.touch()
    failure([mcp, 'serve', '--root', str(file)], cwd, env, '--root')
    failure([mcp, 'serve', '--evidence-file', str(cwd)], cwd, env, '--evidence-file')


def release_version():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    config = project['tool']['hatch']['version']
    source = (ROOT / config['path']).read_text(encoding='utf-8')
    match = re.search(config['pattern'], source)
    require(match, 'could not read the source version')
    version = match['version']
    number = r'(?:0|[1-9][0-9]*)'
    require(re.fullmatch(rf'{number}\.{number}\.{number}(?:rc[1-9][0-9]*)?', version),
            'expected X.Y.Z or X.Y.ZrcN without leading zeros')
    ref = os.environ.get('GITHUB_REF', '')
    if ref.startswith('refs/tags/'):
        require(ref == f'refs/tags/v{version}', 'Git tag differs from the source version')
    if 'rc' not in version:
        readme = (ROOT / project['project']['readme']).read_text(encoding='utf-8')
        releases = project['project']['urls']['Homepage'] + '/releases'
        require(f']({releases}/tag/v{version})' in readme, 'README release link differs from the source version')
        for filename in (f'MindSkiff-{version}-windows-x64.zip', f'mindskiff_agent-{version}-py3-none-any.whl'):
            require(f'{releases}/download/v{version}/{filename}' in readme, f'README is missing {filename}')
    return version


def check(wheel, temp, version):
    with zipfile.ZipFile(wheel) as archive:
        for license_file in ('Manrope-OFL.txt', 'NotoSansSC-OFL.txt'):
            require(f'mindskiff_app/assets/fonts/{license_file}' in archive.namelist(),
                    f'missing font license {license_file}')
        metadata = [name for name in archive.namelist() if name.endswith('.dist-info/METADATA')]
        require(len(metadata) == 1, 'expected one wheel metadata file')
        info = BytesParser().parsebytes(archive.read(metadata[0]))
        dist_info = metadata[0].removesuffix('METADATA')
        require(all(name.startswith(('mindskiff_app/', dist_info)) for name in archive.namelist()),
                'unexpected top-level package in wheel')
        entries = configparser.ConfigParser()
        entries.read_string(archive.read(dist_info + 'entry_points.txt').decode('utf-8'))
        require(dict(entries['console_scripts']) == {
            'mindskiff': 'mindskiff_app:main', 'mindskiff-mcp': 'mindskiff_app:mcp',
        }, 'unexpected console scripts')
    require(info['Name'].lower().replace('_', '-') == 'mindskiff-agent', 'unexpected package name')
    require(info['Version'] == version, 'wheel metadata differs from the source version')

    home, cwd, venv = temp / 'home', temp / 'project', temp / 'venv'
    home.mkdir()
    cwd.mkdir()
    scripts = venv / ('Scripts' if os.name == 'nt' else 'bin')
    env = environment(home, scripts)
    print('Installing wheel in a temporary environment', flush=True)
    run([sys.executable, '-m', 'venv', str(venv)], cwd, env)
    python = scripts / ('python.exe' if os.name == 'nt' else 'python')
    run([str(python), '-m', 'pip', 'install', '--no-index', '--no-deps', str(wheel)], cwd, env)
    suffix = '.exe' if os.name == 'nt' else ''
    cli, mcp = (str(scripts / (name + suffix)) for name in ('mindskiff', 'mindskiff-mcp'))
    print('Checking CLI, MCP and console', flush=True)
    for entry in (cli, mcp):
        require(run([entry, '--version'], cwd, env).strip() == f'MindSkiff {version}', 'version mismatch')
    rows = json.loads(run([cli, 'matrix', '--from', 'codex', '--to', 'claude-code', '--json'], cwd, env))
    require(isinstance(rows, list) and len(rows) == 1 and rows[0]['source'] == 'codex'
            and rows[0]['target'] == 'claude-code', 'unexpected matrix result')

    requests = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'wheel-check', 'version': '1'}}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
    ]
    wire = ''.join(json.dumps(request) + '\n' for request in requests).encode()
    replies = [json.loads(line) for line in run([mcp, 'serve'], cwd, env, wire).splitlines()]
    require(len(replies) == 2 and [r.get('id') for r in replies] == [1, 2]
            and all(r.get('jsonrpc') == '2.0' and 'result' in r for r in replies), 'invalid MCP replies')
    init, tools = (r['result'] for r in replies)
    require(init['protocolVersion'] == '2025-11-25' and init['serverInfo']['name'] == 'mindskiff'
            and init['serverInfo']['version'] == version
            and 'tools' in init['capabilities'], 'invalid MCP initialization')
    require({'matrix', 'dispatch', 'status'} <= {tool['name'] for tool in tools['tools']}, 'MCP tools missing')
    require((home / '.mindskiff' / 'jobs.sqlite').is_file(), 'default state database missing')
    check_console(python, cwd, env)
    check_errors(cli, mcp, cwd, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wheel', nargs='?', type=Path)
    args = parser.parse_args()
    try:
        version = release_version()
        name = f'mindskiff_agent-{version}-py3-none-any.whl'
        wheel = args.wheel or ROOT / 'dist' / name
        require(wheel.name == name, f'expected {name}')
        require(wheel.is_file(), f'missing {name}')
        wheel = wheel.resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix='mindskiff-wheel-') as folder:
            temp = Path(folder).resolve()
            require(not temp.is_relative_to(ROOT), 'temporary directory must be outside the repository')
            check(wheel, temp, version)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, queue.Empty, zipfile.BadZipFile) as error:
        # Responses and subprocess output can contain private data.
        print(f'Wheel check failed ({type(error).__name__})', file=sys.stderr)
        if isinstance(error, ValueError) and type(error) is ValueError:
            print(str(error), file=sys.stderr)
        return 1
    print('Wheel offline smoke check passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
