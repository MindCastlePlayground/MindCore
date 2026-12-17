"""Bundle a MindSkiff wheel with the official Windows x64 embeddable runtime."""

import argparse
import hashlib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


# https://www.python.org/downloads/release/python-31411/
RUNTIME = 'python-3.14.11-embed-amd64.zip'
SHA256 = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'


def build(wheel, runtime):
    with runtime.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != SHA256:
            raise ValueError(f'Expected the verified {RUNTIME} from python.org')
    with ZipFile(wheel) as package, ZipFile(runtime) as python:
        metadata, = (path for path in package.namelist() if path.endswith('.dist-info/METADATA'))
        info = BytesParser().parsebytes(package.read(metadata))
        version = info['Version']
        if info['Name'] != 'mindskiff-agent' or wheel.name != f'mindskiff_agent-{version}-py3-none-any.whl':
            raise ValueError('Expected a MindSkiff wheel')
        name = f'MindSkiff-{version}-windows-x64'
        output = wheel.with_name(name + '.zip')
        with ZipFile(output, 'w', compression=ZIP_DEFLATED) as bundle:
            def write(filename, data):
                bundle.writestr(f'{name}/{filename}', data)

            for filename in python.namelist():
                data = python.read(filename)
                if filename == 'python314._pth':
                    # The embedded interpreter ignores PYTHONPATH and the working directory.
                    data += b'\r\nmindcore_app\r\n'
                write('runtime/' + filename, data)
            for filename in package.namelist():
                if filename.startswith('mindcore_app/'):
                    write('runtime/' + filename, package.read(filename))
            for license_file in ('LICENSE', 'NOTICE'):
                write(license_file, package.read(metadata.removesuffix('METADATA') + 'licenses/' + license_file))
            for entry, script in [('mindskiff', 'mindskiff.py'), ('mindskiff-mcp', 'mindskiff_mcp.py'),
                                  ('mindcore', 'mindcore.py'), ('mindcore-mcp', 'mindcore_mcp.py')]:
                write(entry + '.cmd', '@echo off\r\n'
                      f'"%~dp0runtime\\python.exe" -X utf8 -B "%~dp0runtime\\mindcore_app\\{script}" %*\r\n')
            write('Open Console.cmd', '@echo off\r\n'
                  'call "%~dp0mindskiff.cmd" console --port 0 --open\r\nif errorlevel 1 pause\r\n')
            write('README.txt', (
                f'MindSkiff {version} · Windows x64\r\n\r\n'
                '解压整个文件夹。双击 Open Console.cmd 打开中控台。结束时在终端按 Ctrl+C。\r\n'
                '默认项目为当前工作目录。要操作其他项目，请在该项目内用完整路径调用 mindskiff.cmd console --open。\r\n'
                '在解压目录打开 PowerShell，可先离线检查迁移方向。\r\n\r\n'
                '  .\\mindskiff.cmd matrix --from codex --to claude-code\r\n'
                '  .\\mindskiff.cmd inventory\r\n\r\n'
                '原有的 mindcore.cmd 和 mindcore-mcp.cmd 仍可使用。\r\n'
                '请单独安装所需客户端。任务记录在用户目录的 .mindcore 内，迁移备份默认在工作目录的 .mindcore 内。\r\n'
                '压缩、续聊或委派可能将内容发给选定的模型服务。\r\n'
                'https://github.com/MindCastlePlayground/MindSkiff\r\n\r\n'
                'MindSkiff · Apache-2.0 · LICENSE, NOTICE\r\n'
                'Manrope, Noto Sans SC · SIL OFL 1.1 · runtime/mindcore_app/assets/fonts/\r\n'
                'CPython 3.14.11 · runtime/LICENSE.txt · python314._pth adds the mindcore_app directory.\r\n'
            ).encode('utf-8-sig'))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wheel', type=Path)
    parser.add_argument('--runtime', type=Path, default=Path('build') / RUNTIME)
    arguments = parser.parse_args()
    print(build(arguments.wheel, arguments.runtime))
