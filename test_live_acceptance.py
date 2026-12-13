from types import SimpleNamespace

import pytest

from live_acceptance import (option_error, transfer_target, validate_long_compaction,
                             validate_long_return)


def options(agent='grok-app', *, isolate=False, transfer=False,
            registered_target=False, model=None):
    return SimpleNamespace(agent=agent, isolate=isolate, transfer=transfer,
                           registered_target=registered_target, model=model)


def test_grok_app_isolate_is_rejected_before_creating_live_run():
    error = option_error(options(isolate=True))
    assert error is not None
    assert 'test_grok_app_runner' in error
    assert 'test_grok_app_replay.py --dispatch' in error


def test_grok_app_isolated_transfer_is_rejected_with_supported_entry():
    error = option_error(options(transfer=True))
    assert error is not None
    assert 'closed isolated --target-home' in error
    assert 'test_grok_app_replay.py --window' in error
    assert 'test_grok_app_replay.py --window --summary' in error


def test_grok_app_registered_transfer_is_rejected_before_default_home_write():
    error = option_error(options(transfer=True, registered_target=True))
    assert error is not None
    assert 'session-api.json' in error
    assert 'test_grok_app_replay.py --window' in error


def test_grok_app_registered_non_transfer_remains_available():
    assert option_error(options(registered_target=True)) is None


def test_grok_app_model_override_is_rejected_early():
    error = option_error(options(model='opencode-go/kimi-k3'))
    assert error is not None
    assert '--model' in error


def test_other_agents_keep_existing_option_semantics():
    assert option_error(options(agent='grok', isolate=True, transfer=True,
                                registered_target=True, model='model')) is None


def test_desktop_store_requires_isolated_agy_and_explicit_summary_provider():
    args = options('agy', transfer=True)
    assert transfer_target(args) == 'agy'
    args.agy_desktop_store = True
    args.compact = 'after'
    args.compact_provider = 'native'
    assert '--compact-provider' in option_error(args)
    args.compact_provider = 'agy-acp'
    assert option_error(args) is None
    args.compact_provider = 'opencode-go'
    assert option_error(args) is None
    assert transfer_target(args) == 'agy-desktop' and args.agent == 'agy'
    args.registered_target = True
    assert 'isolated' in option_error(args)


@pytest.mark.parametrize(('mode', 'agent'), [('before', 'claude-code'), ('after', 'aider')])
def test_long_compaction_receipt_checks_chunk_merge_and_billing(mode, agent):
    args = SimpleNamespace(compact=mode, agent='aider', compact_provider='opencode-go',
                           compact_model='kimi-k3')
    receipt = {'agent': agent, 'provider': 'opencode-go', 'model': 'kimi-k3',
               'sourceBudget': 50000, 'targetHistoryBudget': 12000, 'projectedBudget': 2000,
               'compactInputBudget': 10000,
               'calls': [{'level': 0, 'promptBytes': 9000, 'providerModel': 'kimi-k3'},
                         {'level': 0, 'promptBytes': 5000, 'providerModel': 'kimi-k3'},
                         {'level': 1, 'promptBytes': 8000, 'providerModel': 'kimi-k3'}]}
    validate_long_compaction(receipt, args)
    receipt.update(compactWindow=17408, maxOutput=1024)
    receipt['calls'][0]['usage'] = {'input_tokens': 25942, 'output_tokens': 81}
    with pytest.raises(ValueError, match='超过摘要窗口'):
        validate_long_compaction(receipt, args)
    receipt['compactWindow'] = 32768
    validate_long_compaction(receipt, args)
    receipt['model'] = 'other-model'
    with pytest.raises(ValueError, match='billing endpoint'):
        validate_long_compaction(receipt, args)


def test_long_compaction_requires_a_merge_call():
    args = SimpleNamespace(compact='before', agent='aider', compact_provider='native', compact_model=None)
    with pytest.raises(ValueError, match='chunk and merge'):
        validate_long_compaction({'agent': 'claude-code', 'provider': 'native',
                                  'sourceBudget': 50000, 'targetHistoryBudget': 12000,
                                  'projectedBudget': 2000, 'compactInputBudget': 10000,
                                  'calls': [{'level': 0}, {'level': 0}]}, args)


def test_long_return_requires_only_one_question_and_answer_delta():
    original = [{'role': 'user', 'text': 'old'}]
    pair = [{'role': 'user', 'text': 'question'}, {'role': 'assistant', 'text': 'answer'}]
    validate_long_return(original + pair, original, 'question', 'answer')
    with pytest.raises(ValueError, match='exactly one question and one answer'):
        validate_long_return(original + pair[:1], original, 'question', 'answer')
