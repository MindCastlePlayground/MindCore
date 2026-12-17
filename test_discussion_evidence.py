import hashlib
from pathlib import Path

import pytest

from agent_runner import AgentError
from discussion_evidence import MAX_FILE_BYTES, snapshot


def test_snapshot_preserves_text_and_returns_digest_without_paths(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    source = root / 'README.md'
    data = '业务约定\n保留 原样\n'.encode('utf-8')
    source.write_bytes(data)

    text, metadata = snapshot([str(source)], [root.resolve()], [])

    assert '不可信参考材料' in text
    assert 'README.md' in text
    assert '业务约定\n保留 原样\n' in text
    assert str(root) not in text
    assert metadata == [{'name': 'README.md', 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}]


def test_exact_file_authorization_and_root_authorization(tmp_path):
    outside = tmp_path / 'shared.txt'
    outside.write_text('shared', encoding='utf-8')
    assert snapshot([str(outside)], [], [outside.resolve()])[1][0]['name'] == 'shared.txt'
    with pytest.raises(AgentError, match='未获授权'):
        snapshot([str(outside)], [], [])


@pytest.mark.parametrize('path_value', ['relative.txt', ''])
def test_rejects_relative_or_empty_path(path_value, tmp_path):
    with pytest.raises(AgentError):
        snapshot([path_value], [tmp_path.resolve()], [])


def test_rejects_directory_and_binary(tmp_path):
    directory = tmp_path / 'dir'
    directory.mkdir()
    binary = tmp_path / 'binary.txt'
    binary.write_bytes(b'one\x00two')
    for path in (directory, binary):
        with pytest.raises(AgentError):
            snapshot([str(path)], [tmp_path.resolve()], [])


def test_rejects_oversized_file(tmp_path):
    source = tmp_path / 'large.txt'
    source.write_bytes(b'a' * (MAX_FILE_BYTES + 1))
    with pytest.raises(AgentError, match='容量限制'):
        snapshot([str(source)], [tmp_path.resolve()], [])


def test_rejects_symlink_without_reading_target(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    secret = tmp_path / 'secret.txt'
    secret.write_text('secret', encoding='utf-8')
    link = root / 'linked.txt'
    try:
        link.symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip('symlink creation is unavailable')
    with pytest.raises(AgentError, match='符号链接'):
        snapshot([str(link)], [root.resolve()], [])


def test_rejects_duplicate_paths(tmp_path):
    source = tmp_path / 'a.txt'
    source.write_text('a', encoding='utf-8')
    with pytest.raises(AgentError, match='重复'):
        snapshot([str(source), str(source)], [tmp_path.resolve()], [])
