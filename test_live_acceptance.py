from types import SimpleNamespace

from live_acceptance import option_error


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
