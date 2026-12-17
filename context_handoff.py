"""Explicit text handoff for clients without an addressable history writer."""

import hashlib
from pathlib import Path
import re
import secrets

from gemini_takeout import GeminiTakeout
from session_flow import SessionFlow


TARGETS = ('gemini-app', 'grok-bot', 'trae-solo')
OPENING = '请把交接材料中的历史仅作为背景，等待我的下一条消息。现在只回复文件末尾的交接码。'
LABELS = {('message', 'user'): '用户', ('message', 'assistant'): '助手', ('compact', None): '摘要'}
LABEL_TYPES = {label: key for key, label in LABELS.items()}
HEADER = re.compile(r'【(用户|助手|摘要) · ([0-9]+)】\n')
END = re.compile(r'交接码 (MC-[0-9A-F]{24})\n')


def heading(target):
    return f'MindSkiff / {target} / 1\n首问 · {OPENING}\n\n'


def encode(target, rows, code):
    # Keep byte-identical text, including embedded newlines, fake delimiters and empty compaction points.
    parts = [heading(target)]
    for row in rows:
        label = LABELS.get((row['kind'], row['role']))
        if not label or not isinstance(row['text'], str):
            raise ValueError('交接材料只支持公开问答和摘要')
        text = row['text']
        parts.append(f'【{label} · {len(text)}】\n{text}\n\n')
    parts.append(f'交接码 {code}\n')
    return ''.join(parts).encode('utf-8')


def overhead(target):
    """Allow for the whole envelope and the question sent alongside it."""
    return len(encode(target, [], 'MC-' + '0' * 24)) + len(OPENING.encode('utf-8'))


def prepare(folder, target, rows, capacity):
    code = 'MC-' + secrets.token_hex(12).upper()
    raw = encode(target, rows, code)
    if not rows or not any(r['text'].strip() for r in rows):
        raise ValueError('没有可交接的公开正文或摘要')
    minimum = len(raw) + len(OPENING.encode('utf-8'))
    if minimum > capacity:
        raise ValueError('交接材料连同首问超过目标预算，请选择压缩或核对接收端预留量')
    limit = 250_000_000 if target == 'grok-bot' else 100_000_000
    if len(raw) > limit:
        raise ValueError('手动交接文件过大，请先压缩')
    path = folder / 'context.txt'
    path.write_bytes(raw)
    receipt = {'delivery': 'manual-context', 'path': str(path), 'openingPrompt': OPENING,
               'contextId': 'sha256:' + hashlib.sha256(raw).hexdigest(),
               'textAndCompactRows': len(rows), 'contextBudget': minimum, 'contextBytes': len(raw)}
    read_context(folder, dict(receipt, provider=target))
    return receipt


def read_context(folder, receipt):
    target = receipt.get('provider')
    path = Path(folder).resolve(strict=True) / 'context.txt'
    if (target not in TARGETS or receipt.get('delivery') != 'manual-context'
            or receipt.get('openingPrompt') != OPENING or path.resolve(strict=True) != path):
        raise ValueError('请核对手动交接文件与回执')
    raw = path.read_bytes()
    if receipt.get('contextId') != 'sha256:' + hashlib.sha256(raw).hexdigest():
        raise ValueError('交接文件与回执不一致')
    text = raw.decode('utf-8')
    title = heading(target)
    if not text.startswith(title):
        raise ValueError('交接目标或材料版本不一致')
    pos = len(title)
    rows = []
    while match := HEADER.match(text, pos):
        kind, role = LABEL_TYPES[match[1]]
        end = match.end() + int(match[2])
        if text[end:end + 2] != '\n\n':
            raise ValueError('交接正文长度不一致')
        rows.append(SessionFlow.row(len(rows), role, text[match.end():end], kind))
        pos = end + 2
    ending = END.fullmatch(text, pos)
    if not ending or not rows or len(rows) != receipt.get('textAndCompactRows'):
        raise ValueError('交接码或正文条数不一致')
    return rows, ending[1]


def takeout_history(folder, receipt, export, chat):
    if receipt.get('provider') != 'gemini-app' or not chat or not export or export.suffix.lower() != '.json':
        raise ValueError('Gemini 回迁需要 --chat-export MyActivity.json 和 --takeout-chat 聊天ID')
    prefix, expected = read_context(folder, receipt)
    selected = GeminiTakeout.select_file(export, chat)
    _, rows, _, _ = GeminiTakeout.parse(selected, 'gemini-takeout:' + chat)
    if rows[0]['text'].strip() != OPENING or rows[1]['text'].strip() != expected:
        raise ValueError('Gemini 首轮提问或交接码不符，不能确认这是接收本次材料的新聊天')
    if any(r['text'].strip() == OPENING for r in rows[2::2]):
        raise ValueError('所选聊天存在多次交接，请核对导出内容')
    # Takeout may change the order of activities in a later export. Keep IDs stable after sorting.
    delta = [SessionFlow.row(f'gemini-{chat}-{i}', r['role'], r['text']) for i, r in enumerate(rows[2:])]
    return prefix + delta, selected


def bind_chat(folder, chat):
    # Claim one selected chat before either branch creation or an in-place write.
    # A second return must use the same ID, even when two chats saw the same file.
    binding = folder / 'gemini-chat.txt'
    expected = (chat + '\n').encode('ascii')
    try:
        with binding.open('xb') as stream:
            stream.write(expected)
    except FileExistsError:
        if binding.is_symlink() or binding.read_bytes() != expected:
            raise ValueError('这份交接材料已绑定其他 Gemini 聊天或绑定记录损坏，请核对聊天 ID') from None
