"""Native sessions own their return; unbound URLs must never pick a profile."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from openswap.claude_desktop_links import (
    DesktopSignInLinks, MAX_AGE, OWNERSHIP_CHECK, OWNERSHIP_LOST, PAUSED, RECHECK, SETUP_FAILED, SHARED_PAUSED, RESTORE_TIMEOUT,
    UNKNOWN_OWNER_WAIT,
    claim_outcome, claim_step, link_route, ordinary_link, ownership_lost)
from tests.test_claude_desktop_signin import GOOGLE, MAGIC, SSO

OPENSWAP, CLAUDE = Path('/Applications/OpenSwap.app'), Path('/Applications/Claude.app')
OTHER = Path('/Applications/Existing Router.app')
TAKEN = OWNERSHIP_LOST.format(app='Existing Router')


class Native:
    application = Path('/Applications/OpenSwap.app')
    def __init__(self, receive, launched):
        self.receive, self.launched = receive, launched
        self.owner = Path('/Applications/Claude.app')
        self.saved = self.owner
        self.denied = False
        self.requests = []
        self.forward = Mock()
        self.running = {1}

    def current(self): return self.owner
    def is_claude(self, path): return path is not None and path.name == 'Claude.app'
    def previous(self): return self.saved
    def remember(self, path): self.saved = path
    def paused(self): return self.denied
    def pause(self, value): self.denied = value
    def set_handler(self, path, callback): self.requests.append((path, callback))
    def instances(self): return frozenset(self.running)
    def respond(self, ok):
        path, callback = self.requests[-1]
        if ok: self.owner = path
        callback(ok)


@pytest.fixture
def env(tmp_path):
    now, enabled, needed = [0.0], [True], [True]
    error, received, offers, click = Mock(), Mock(), [], [False]

    def show_error(message, reconnect=None):
        offers.append(reconnect)
        error(message)
        if reconnect and click[0]:
            reconnect()

    router = DesktopSignInLinks(enabled=lambda: enabled[0], needed=lambda: needed[0],
        receive_signin=received, show_error=show_error, native_factory=Native, clock=lambda: now[0])
    # The previous handler must exist on disk for a handback to be attempted.
    claude = tmp_path / 'Claude.app'
    claude.mkdir()
    router.native.owner = router.native.saved = claude
    return SimpleNamespace(router=router, native=router.native, now=now, enabled=enabled,
                           needed=needed, error=error, received=received, offers=offers, click=click)


def claim(e):
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    e.native.respond(True)
    e.router.poll()


def test_register_only_after_launch_and_keep_previous_choice(env):
    e = env
    e.native.owner = Path('/Applications/Existing Router.app')
    e.router.prepare()
    e.router.poll()
    assert e.native.requests == []
    e.now[0] = 3
    e.router.poll()
    assert e.native.saved == Path('/Applications/Existing Router.app')
    assert e.native.requests[0][0] == e.native.application
    assert e.native.paused()  # uncertain/grant pending pauses automatic retries
    e.native.respond(True)
    e.router.poll()
    assert not e.native.paused()
    e.error.assert_not_called()


@pytest.mark.parametrize('condition', ['disabled', 'not_needed', 'paused', 'already_owned'])
def test_no_unnecessary_permission_dialogs(env, condition):
    e = env
    if condition == 'disabled': e.enabled[0] = False
    if condition == 'not_needed': e.needed[0] = False
    if condition == 'paused': e.native.pause(True)
    if condition == 'already_owned': e.native.owner = e.native.application
    e.router.prepare()
    e.now[0] = 3
    e.router.poll()
    assert e.native.requests == []


def test_denied_permission_stays_paused_until_explicit_retry(env):
    e = env
    e.router.prepare()
    e.now[0] = 3
    e.router.poll()
    e.native.respond(False)
    e.router.poll()
    assert e.native.paused()
    for _ in range(3):
        e.router.launched()
        e.now[0] += 3
        e.router.poll()
    assert len(e.native.requests) == 1
    e.router.prepare(retry=True)
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == 2
    assert e.error.call_count == 1


@pytest.mark.parametrize('start', ['claimed', 'already_owned'])
@pytest.mark.parametrize('takeover', ['at_launch', 'later'])
def test_claude_taking_the_handler_is_claimed_back_quietly_at_every_launch(env, start, takeover):
    e = env
    if start == 'claimed':
        claim(e)
    else:
        e.native.owner = e.native.application
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
    for _ in range(3):
        e.native.launched()
        if takeover == 'later':
            e.now[0] += 3
            e.router.poll()
        e.native.owner = e.native.saved
        e.now[0] += 3 if takeover == 'at_launch' else OWNERSHIP_CHECK
        e.router.poll()
        assert e.native.requests[-1][0] == e.native.application
        e.native.respond(True)
        e.router.poll()
        assert not e.native.paused()
    assert len(e.native.requests) == (4 if start == 'claimed' else 3)
    e.error.assert_not_called()


def test_a_second_claude_registering_during_a_claim_back_is_claimed_back_quietly(env):
    e = env
    claim(e)
    e.native.launched()
    e.native.owner = e.native.saved
    e.now[0] += 3
    e.router.poll()
    e.now[0] += 1
    e.native.launched()
    e.native.respond(True)
    e.native.owner = e.native.saved
    e.router.poll()
    assert not e.native.paused()
    e.now[0] += 2
    e.router.poll()
    e.native.respond(True)
    e.router.poll()
    assert [path for path, _ in e.native.requests] == [e.native.application] * 3
    assert e.native.current() == e.native.application
    e.error.assert_not_called()


def test_claude_registering_during_the_last_launch_check_claim_pauses_with_a_notice(env):
    e = env
    claim(e)
    e.native.launched()
    e.now[0] += 3
    e.router.poll()
    e.native.owner = e.native.saved
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()
    e.native.respond(True)
    e.native.owner = e.native.saved
    e.router.poll()
    e.error.assert_called_once_with(PAUSED)
    assert e.native.paused()


@pytest.mark.parametrize('ok, owner, pending, outcome', [
    (False, None, True, 'failed'),
    (False, CLAUDE, True, 'failed'),
    (False, OPENSWAP, False, 'held'),
    (True, OPENSWAP, False, 'held'),
    (True, CLAUDE, True, 'taken'),
    (True, CLAUDE, False, 'failed'),
    (True, OTHER, True, 'failed'),
    (True, None, True, 'failed')])
def test_a_claim_taken_by_claude_in_flight_counts_as_held_only_while_a_launch_check_is_pending(ok, owner, pending, outcome):
    assert claim_outcome(ok=ok, owner=owner, application=OPENSWAP, claude=owner == CLAUDE, pending=pending) == outcome


def test_a_declined_claim_back_from_claude_pauses_through_later_launches(env):
    e = env
    claim(e)
    e.native.launched()
    e.native.owner = e.native.saved
    e.now[0] += 3
    e.router.poll()
    e.native.respond(False)
    e.router.poll()
    e.error.assert_called_once_with(PAUSED)
    assert e.native.paused()
    for _ in range(3):
        e.native.launched()
        e.now[0] += OWNERSHIP_CHECK
        e.router.poll()
    assert len(e.native.requests) == 2
    e.error.assert_called_once()


def test_quitting_restores_previous_before_completion(env):
    e = env
    claim(e)
    done = Mock()
    e.router.restore(done)
    done.assert_not_called()
    assert e.native.requests[-1][0] == e.native.saved
    e.native.respond(True)
    e.router.poll()
    done.assert_called_once()
    assert e.native.current() == e.native.saved


def test_disabling_during_os_prompt_undoes_late_grant(env):
    e = env
    e.router.prepare()
    e.now[0] = 3
    e.router.poll()
    e.enabled[0] = False
    done = Mock()
    e.router.restore(done)
    assert len(e.native.requests) == 1
    e.native.respond(True)
    e.router.poll()
    assert len(e.native.requests) == 2
    done.assert_not_called()
    e.native.respond(True)
    e.router.poll()
    done.assert_called_once()


def test_restore_does_not_overwrite_later_user_choice(env):
    e = env
    claim(e)
    e.native.owner = Path('/Applications/User Choice.app')
    done = Mock()
    e.router.restore(done)
    done.assert_called_once()
    assert len(e.native.requests) == 1


@pytest.mark.parametrize('value', [GOOGLE, MAGIC, SSO])
def test_unbound_callback_asks_without_forwarding_to_default(env, value):
    e = env
    e.native.receive(value)
    e.router.poll()
    assert e.received.call_args.args[0] == value
    assert e.received.call_args.args[1]()
    e.native.forward.assert_not_called()
    e.now[0] += MAX_AGE + 1
    assert not e.received.call_args.args[1]()


def test_queue_drops_duplicates_and_expired_and_does_not_interrupt_work(env):
    e = env
    e.router.receive(GOOGLE)
    e.router.receive(GOOGLE)
    e.router.poll(idle=False)
    e.received.assert_not_called()
    e.router.poll()
    e.router.poll()
    assert e.received.call_count == 1
    e.router.receive(MAGIC)
    e.now[0] = MAX_AGE + 1
    e.router.poll()
    assert e.received.call_count == 1
    assert GOOGLE not in repr(e.router.seen)


def test_queue_is_bounded(env):
    for n in range(100): env.router.receive(GOOGLE + '&n=' + str(n))
    assert env.router.events.qsize() == 8


@pytest.mark.parametrize('link', ['', None, 'https://claude.ai', 'file:///tmp/x', GOOGLE + '\n', GOOGLE + 'a' * 16384])
def test_invalid_inputs_are_dropped_without_logging_or_forwarding(env, link):
    e = env
    e.router.receive(link)
    e.router.poll()
    e.received.assert_not_called()
    e.native.forward.assert_not_called()
    e.error.assert_not_called()


@pytest.mark.parametrize('link', [GOOGLE.replace('&hop_nonce=fixture-nonce', ''),
    'claude://claude.ai/mcp-auth-callback/../login?code=fixture-secret',
    'claude://login/new-auth?code=fixture-secret'])
def test_unknown_auth_routes_never_fall_through_to_default(env, link):
    e = env
    e.router.receive(link)
    e.router.poll()
    e.received.assert_not_called()
    e.native.forward.assert_not_called()
    assert e.error.call_count == 1
    assert 'fixture-secret' not in repr(e.error.call_args)


def test_ordinary_links_go_to_previous_handler_without_scheme_recursion(env):
    env.router.receive('claude://claude.ai/chat/fixture')
    env.router.poll()
    env.native.forward.assert_called_once_with('claude://claude.ai/chat/fixture')
    env.received.assert_not_called()


@pytest.mark.parametrize('link, ordinary', [
    ('claude://claude.ai/chat/fixture', True),
    ('claude://claude.ai/chat/%zz%ff%', True),
    ('claude://login/new-auth?code=fixture-secret', False),
    ('claude://claude.ai/m%61gic-link#fixture:fixture-secret', False),
    ('claude://%6Cogin/new-auth?code=fixture-secret', False),
    ('claude://claude.ai/%4C%4F%47%49%4E/%zz', False)])
def test_auth_routes_are_recognized_after_percent_decoding(link, ordinary):
    assert ordinary_link(link) is ordinary


def test_repeated_ordinary_link_is_forwarded_each_time_but_a_repeated_callback_is_not(env):
    e = env
    for _ in range(2):
        e.router.receive('claude://claude.ai/chat/fixture')
        e.router.poll()
    assert e.native.forward.call_count == 2
    for _ in range(2):
        e.router.receive(SSO)
        e.router.poll()
    assert e.received.call_count == 1


def test_disabled_callback_cannot_modify_default_account(env):
    env.enabled[0] = False
    env.router.receive(MAGIC)
    env.router.poll()
    env.native.forward.assert_not_called()
    env.received.assert_not_called()
    env.error.assert_called_once()


def test_callback_exception_is_sanitized(env, caplog):
    env.received.side_effect = RuntimeError(GOOGLE)
    env.router.receive(GOOGLE)
    env.router.poll()
    assert GOOGLE not in repr(env.error.call_args)
    assert 'callback_dispatch_failed exception=RuntimeError' in caplog.text
    assert 'fixture-' not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_busy_queue_still_discards_expired_credentials(env, caplog):
    caplog.set_level('INFO', logger='openswap')
    env.router.receive(GOOGLE)
    env.now[0] = MAX_AGE + 1
    env.router.poll(idle=False)
    assert env.router.events.empty()
    env.received.assert_not_called()
    assert 'link_expired route=signin' in caplog.text
    assert 'fixture-' not in caplog.text


def test_uninstall_preserves_another_handler(monkeypatch):
    from openswap import claude_desktop_links as links
    native = Mock()
    monkeypatch.setattr(links, 'owns_system_handler', lambda: False)
    monkeypatch.setattr(links, 'MacOSLinks', native)
    assert not links.restore_for_uninstall()
    native.assert_not_called()


@pytest.mark.parametrize('outcome', ['restored', 'denied', 'refused', 'claude_gone'])
def test_uninstall_restores_only_owned_registration_and_reports_denial(monkeypatch, tmp_path, outcome):
    import sys
    from openswap import claude_desktop_links as links
    from openswap.claude_desktop import ClaudeDesktopError
    n = Native(None, None)
    n.owner = n.application
    n.saved = tmp_path / 'Claude.app'
    if outcome != 'claude_gone':
        n.saved.mkdir()
    def set_handler(path, callback):
        if outcome == 'refused':
            raise ClaudeDesktopError('Could not restore Claude links. Open Claude once to restore its link handling, or reinstall Claude.')
        n.owner = path if outcome == 'restored' else n.application
        callback(outcome == 'restored')
    n.set_handler = Mock(side_effect=set_handler)
    monkeypatch.setattr(links, 'owns_system_handler', lambda: True)
    monkeypatch.setattr(links, 'MacOSLinks', lambda *args: n)
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(NSDate=Mock(), NSRunLoop=Mock()))
    if outcome == 'restored':
        assert links.restore_for_uninstall()
        assert n.owner == n.saved
    elif outcome == 'claude_gone':
        assert links.restore_for_uninstall() is False
        n.set_handler.assert_not_called()
    else:
        with pytest.raises(ClaudeDesktopError, match='restore Claude links') as error:
            links.restore_for_uninstall()
        assert ('reinstall Claude' in str(error.value)) is (outcome == 'refused')


@pytest.mark.parametrize('owner', ['self', 'other_copy', 'claude', 'none', 'not_frozen'])
def test_cold_start_handover_guard_uses_exact_registered_bundle(monkeypatch, tmp_path, owner):
    import sys
    from openswap import bundle, claude_desktop_links as links
    app = tmp_path / 'OpenSwap.app'
    monkeypatch.setattr(bundle, 'app_path', lambda: None if owner == 'not_frozen' else app)
    paths = {'self': str(app), 'other_copy': '/other/OpenSwap.app', 'claude': '/Applications/Claude.app'}
    target = None if owner in ('none', 'not_frozen') else SimpleNamespace(path=lambda: paths[owner])
    workspace = SimpleNamespace(URLForApplicationToOpenURL_=lambda url: target)
    monkeypatch.setitem(sys.modules, 'AppKit', SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace)))
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(NSURL=SimpleNamespace(URLWithString_=lambda value: value)))
    assert links.owns_system_handler() is (owner == 'self')


def test_nested_native_event_loop_cannot_open_two_choosers(env):
    e = env
    seen = []
    def receive(value, fresh):
        seen.append(value)
        if len(seen) == 1:
            e.router.receive(MAGIC)
            e.router.poll()
            assert seen == [GOOGLE]
    e.router.receive_signin = receive
    e.router.receive(GOOGLE)
    e.router.poll()
    assert seen == [GOOGLE]
    e.router.poll()
    assert seen == [GOOGLE, MAGIC]


@pytest.mark.parametrize('target', ['eligible', 'openswap', 'claude', 'openswap_unregistered', 'claude_unregistered'])
def test_native_registers_bundle_and_verifies_eligibility_before_request(monkeypatch, target):
    import sys
    from openswap import claude_desktop_links as links
    from openswap.claude_desktop import ClaudeDesktopError
    calls = []
    native = object.__new__(links.MacOSLinks)
    native.application = Path('/Applications/OpenSwap.app').resolve()
    path = Path('/Applications/Claude.app') if target.startswith('claude') else native.application
    url = SimpleNamespace(path=lambda: str(path))
    def candidates(_url):
        calls.append('candidates')
        return [url] if target == 'eligible' else []
    def register(value):
        calls.append(('register', value))
        if target.endswith('unregistered'):
            raise ClaudeDesktopError('macOS could not register OpenSwap for sign-in. Reopen OpenSwap and try again.')
    native.workspace = SimpleNamespace(URLsForApplicationsToOpenURL_=candidates,
        setDefaultApplicationAtURL_toOpenURLsWithScheme_completionHandler_=lambda *args: calls.append('request'))
    monkeypatch.setattr(links, 'register_application', register)
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(NSURL=SimpleNamespace(
        URLWithString_=lambda value: value, fileURLWithPath_=lambda value: value)))
    if target == 'eligible':
        native.set_handler(path, Mock())
        assert calls == [('register', path), 'candidates', 'request']
        return
    remedy = {'openswap': 'Move OpenSwap to Applications', 'openswap_unregistered': 'Reopen OpenSwap'}.get(
        target, 'Open Claude once.*or reinstall Claude')
    with pytest.raises(ClaudeDesktopError, match=remedy) as error:
        native.set_handler(path, Mock())
    assert ('OpenSwap' in str(error.value)) is target.startswith('openswap')
    assert calls == [('register', path)] + ([] if target.endswith('unregistered') else ['candidates'])


@pytest.mark.parametrize('outcome', ['restored', 'denied', 'refused', 'no_answer'])
def test_quit_always_finishes_whatever_the_restore_does(env, outcome):
    from openswap.claude_desktop import ClaudeDesktopError
    e = env
    claim(e)
    if outcome == 'refused':
        e.native.set_handler = Mock(side_effect=ClaudeDesktopError('Could not restore Claude links. Reinstall Claude.'))
    done = Mock()
    e.router.restore(done)
    if outcome == 'refused':
        done.assert_called_once()
        e.error.assert_called_once_with('Could not restore Claude links. Reinstall Claude.')
        assert not e.router.changing
        return
    done.assert_not_called()
    if outcome == 'no_answer':
        e.now[0] += RESTORE_TIMEOUT - 1
        e.router.poll()
        done.assert_not_called()
        e.now[0] += 1
    else:
        e.native.respond(outcome == 'restored')
    e.router.poll()
    done.assert_called_once()
    assert e.error.call_count == (1 if outcome == 'denied' else 0)


def test_quit_during_a_pending_claim_is_bounded_from_the_quit_itself(env):
    e = env
    e.router.prepare()
    e.now[0] = 3
    e.router.poll()
    done = Mock()
    e.router.restore(done)
    e.now[0] = 3 + RESTORE_TIMEOUT - 2
    e.native.respond(True)
    e.router.poll()
    assert e.native.requests[-1][0] == e.native.saved
    done.assert_not_called()
    e.now[0] += 2
    e.router.poll()
    done.assert_called_once()
    e.error.assert_not_called()


def test_failed_restore_leaves_the_coordinator_usable(env):
    e = env
    claim(e)
    e.native.set_handler = Mock(side_effect=RuntimeError('native failure'))
    done = Mock()
    e.router.restore(done)
    done.assert_called_once()
    assert not e.router.changing
    again = Mock()
    e.router.restore(again)
    again.assert_called_once()
    # Stopped by the quit: a Claude launch alone must not claim again.
    e.native.set_handler = Mock()
    e.router.launched()
    e.now[0] += 3
    e.router.poll()
    e.native.set_handler.assert_not_called()
    e.router.prepare()
    e.router.receive(GOOGLE)
    e.now[0] += 3
    e.router.poll()
    e.received.assert_called_once()


def test_handler_returns_when_no_profile_needs_links_and_comes_back_when_one_does(env):
    e = env
    claim(e)
    e.needed[0] = False
    e.router.poll()
    e.now[0] += RECHECK
    e.router.poll()
    assert e.native.requests[-1][0] == e.native.saved
    e.native.respond(True)
    e.router.poll()
    assert e.native.current() == e.native.saved
    e.error.assert_not_called()
    e.needed[0] = True
    e.now[0] += RECHECK
    e.router.poll()
    e.now[0] += 2
    e.router.poll()
    assert e.native.requests[-1][0] == e.native.application
    assert len(e.native.requests) == 3


def test_handler_returns_after_a_claude_launch_reclaims_it_too(env):
    e = env
    claim(e)
    e.needed[0] = False
    e.now[0] += RECHECK
    e.router.poll()
    e.native.respond(True)
    e.router.poll()
    e.needed[0] = True
    e.router.launched()
    e.now[0] += 2
    e.router.poll()
    assert [path for path, _ in e.native.requests] == [e.native.application, e.native.saved, e.native.application]


def test_unknown_profile_state_changes_nothing(env):
    e = env
    claim(e)
    e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    e.now[0] += RECHECK
    e.router.poll()
    e.router.launched()
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == 1
    assert e.native.current() == e.native.application
    e.error.assert_not_called()


def test_a_refused_handback_is_quiet_and_not_retried(env):
    e = env
    claim(e)
    e.needed[0] = False
    e.now[0] += RECHECK
    e.router.poll()
    e.native.respond(False)
    e.router.poll()
    e.error.assert_not_called()
    e.now[0] += RECHECK
    e.router.poll()
    assert len(e.native.requests) == 2


def test_a_background_handback_that_cannot_register_claude_is_quiet(env):
    from openswap.claude_desktop import ClaudeDesktopError
    e = env
    claim(e)
    e.native.set_handler = Mock(side_effect=ClaudeDesktopError('Could not restore Claude links. Reinstall Claude.'))
    e.needed[0] = False
    e.now[0] += RECHECK
    e.router.poll()
    e.error.assert_not_called()
    assert not e.router.changing
    e.now[0] += RECHECK
    e.router.poll()
    assert e.native.set_handler.call_count == 1


def test_an_explicit_restore_waiting_on_a_background_handback_still_alerts(env):
    e = env
    claim(e)
    e.needed[0] = False
    e.now[0] += RECHECK
    e.router.poll()
    done = Mock()
    e.router.restore(done)
    assert len(e.native.requests) == 2
    e.native.respond(False)
    e.router.poll()
    e.error.assert_called_once_with('Could not restore Claude links. Open Claude once before signing in again.')
    done.assert_called_once()


@pytest.mark.parametrize('route', ['background', 'quit', 'disable'])
def test_no_handback_is_attempted_when_the_previous_handler_is_gone(env, tmp_path, route):
    e = env
    claim(e)
    e.native.saved = tmp_path / 'Gone.app'
    done = Mock()
    if route == 'background':
        e.needed[0] = False
        e.now[0] += RECHECK
        e.router.poll()
    elif route == 'quit':
        e.router.restore(done)
        done.assert_called_once()
    else:
        e.router.restore()
    assert len(e.native.requests) == 1
    assert e.native.current() == e.native.application
    e.error.assert_not_called()
    assert not e.router.changing


def test_startup_handback_still_forwards_a_queued_ordinary_link_and_holds_callbacks(env):
    e = env
    e.native.owner = e.native.application
    e.needed[0] = False
    e.router.prepare()
    e.router.receive('claude://claude.ai/chat/fixture')
    e.router.poll()
    assert e.native.requests[-1][0] == e.native.saved
    e.native.forward.assert_called_once_with('claude://claude.ai/chat/fixture')
    e.router.receive(GOOGLE)
    e.now[0] += MAX_AGE + 1
    e.router.receive('claude://claude.ai/chat/later')
    e.router.poll()
    e.received.assert_not_called()
    assert e.native.forward.call_count == 2
    e.native.respond(True)
    e.router.poll()
    e.received.assert_not_called()  # the callback aged out while the sheet waited; nothing stale is sent
    e.router.receive(MAGIC)
    e.router.poll()
    e.received.assert_called_once()
    e.error.assert_not_called()


def test_quit_forwards_queued_ordinary_links_but_drops_callbacks(env):
    e = env
    claim(e)
    e.router.receive('claude://claude.ai/chat/fixture')
    e.router.receive(GOOGLE)
    done = Mock()
    e.router.restore(done)
    e.native.forward.assert_called_once_with('claude://claude.ai/chat/fixture')
    e.native.respond(True)
    e.router.poll()
    done.assert_called_once()
    e.received.assert_not_called()
    assert e.router.events.empty()


@pytest.mark.parametrize('route', ['restored', 'declined', 'raised', 'deadline'])
def test_a_finished_quit_sends_no_second_request_and_no_further_alert(env, route):
    from openswap.claude_desktop import ClaudeDesktopError
    e = env
    claim(e)
    if route == 'raised':
        e.native.set_handler = Mock(side_effect=ClaudeDesktopError('Could not restore Claude links. Reinstall Claude.'))
    # Quitting suspends the Desktop section, which asks for a restore again.
    done = Mock(side_effect=lambda: e.router.restore())
    e.router.restore(done)
    if route == 'deadline':
        e.now[0] += RESTORE_TIMEOUT
        e.router.poll()
    elif route != 'raised':
        e.native.respond(route == 'restored')
        e.router.poll()
    done.assert_called_once()
    requests = len(e.native.requests) if route != 'raised' else e.native.set_handler.call_count
    assert requests == (1 if route == 'raised' else 2)
    alerts = e.error.call_count
    assert alerts == (1 if route in ('declined', 'raised') else 0)
    if route == 'deadline':
        e.native.respond(False)  # the sheet answered after the quit went ahead
    e.now[0] += RECHECK
    e.router.poll()
    e.router.restore()
    assert e.error.call_count == alerts
    assert (len(e.native.requests) if route != 'raised' else e.native.set_handler.call_count) == requests


@pytest.mark.parametrize('reason', ['disabled', 'not_needed'])
def test_startup_returns_a_handler_kept_from_an_earlier_session(env, reason):
    e = env
    e.native.owner = e.native.application
    (e.enabled if reason == 'disabled' else e.needed)[0] = False
    e.router.prepare()
    e.router.poll()
    assert e.native.requests == [(e.native.saved, e.native.requests[0][1])]
    e.native.respond(True)
    e.router.poll()
    e.now[0] += RECHECK
    e.router.poll()
    assert len(e.native.requests) == 1


@pytest.mark.parametrize('reason', ['success', 'native_failure', 'no_url'])
def test_native_registration_releases_cf_url_and_never_changes_default(monkeypatch, reason, caplog):
    import ctypes
    from openswap import claude_desktop_links as links
    from openswap.claude_desktop import ClaudeDesktopError
    cf, ls = Mock(), Mock()
    cf.CFURLCreateFromFileSystemRepresentation.return_value = None if reason == 'no_url' else 123
    ls.LSRegisterURL.return_value = -50 if reason == 'native_failure' else 0
    monkeypatch.setattr(ctypes, 'CDLL', lambda name: cf if 'CoreFoundation' in name else ls)
    if reason == 'success':
        links.register_application(Path('/Applications/OpenSwap.app'))
    else:
        with pytest.raises(ClaudeDesktopError): links.register_application(Path('/Applications/OpenSwap.app'))
    if reason == 'no_url':
        assert 'registration_url_failed' in caplog.text
        cf.CFRelease.assert_not_called()
        ls.LSRegisterURL.assert_not_called()
    else:
        cf.CFRelease.assert_called_once_with(123)
        ls.LSRegisterURL.assert_called_once_with(123, True)
    if reason == 'native_failure':
        assert 'registration_failed osstatus=-50' in caplog.text
    ls.LSSetDefaultHandlerForURLScheme.assert_not_called()


def test_registration_failure_is_explained_without_mislabeling_permission(env):
    from openswap.claude_desktop import ClaudeDesktopError
    e = env
    e.native.set_handler = Mock(side_effect=ClaudeDesktopError('Move OpenSwap to Applications'))
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    e.error.assert_called_once_with('Move OpenSwap to Applications')
    assert e.offers == [None]
    assert not e.router.changing
    assert e.native.paused()
    e.router.poll()
    assert e.native.set_handler.call_count == 1


@pytest.mark.parametrize('stage', ['setup', 'request', 'verification'])
def test_claim_failures_log_the_cause_without_exception_payloads(env, caplog, stage):
    e = env
    e.router.prepare()
    secret = 'fixture-private-token'
    failure = PermissionError(13, GOOGLE + secret, '/private/' + secret)
    if stage == 'setup':
        e.native.current = Mock(side_effect=failure)
    elif stage == 'request':
        e.native.set_handler = Mock(side_effect=failure)
    e.now[0] += 3
    e.router.poll()
    if stage == 'verification':
        e.native.respond(True)
        e.native.current = Mock(side_effect=failure)
    e.router.poll()
    expected = {'setup': 'setup_failed', 'request': 'claim_request_failed',
                'verification': 'claim_verification_failed'}[stage]
    assert f'{expected} exception=PermissionError errno=13' in caplog.text
    assert 'claude_desktop_links.py:' in caplog.text
    assert 'locations=' in caplog.text
    assert secret not in caplog.text and GOOGLE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    e.error.assert_called_once_with(SETUP_FAILED if stage == 'setup' else PAUSED)


def test_profile_read_failure_is_logged_once_until_recovery(env, caplog):
    e = env
    available = e.router.needed
    e.router.needed = Mock(side_effect=OSError(13, GOOGLE))
    e.router.prepare(retry=True)
    for _ in range(3):
        e.now[0] += RECHECK
        e.router.poll()
    assert caplog.text.count('profile_store_unavailable exception=') == 1
    assert 'reconnect_profile_store_unavailable' in caplog.text
    e.error.assert_called_once_with(SETUP_FAILED)
    e.router.needed = available
    e.router.prepare(retry=True)
    e.router.needed = Mock(side_effect=OSError(13, GOOGLE))
    e.router.prepare(retry=True)
    assert caplog.text.count('profile_store_unavailable exception=') == 2
    assert GOOGLE not in caplog.text


@pytest.mark.parametrize('already_owned', [True, False])
def test_reconnect_outcomes_are_logged_even_when_no_permission_prompt_is_needed(env, caplog, already_owned):
    e = env
    caplog.set_level('INFO', logger='openswap')
    if already_owned:
        e.native.owner = e.native.application
    e.router.prepare(retry=True)
    e.now[0] += 3
    e.router.poll()
    assert 'reconnect_requested' in caplog.text
    if already_owned:
        assert e.native.requests == []
        assert 'claim_decision=held reconnect=True' in caplog.text
    else:
        assert 'claim_decision=claim reconnect=True' in caplog.text
        e.native.respond(True)
        e.router.poll()
        assert 'claim_completed success=True' in caplog.text


@pytest.mark.parametrize('domain', ['NSOSStatusErrorDomain', GOOGLE])
def test_native_error_logs_only_known_domain_and_numeric_code(monkeypatch, caplog, domain):
    import sys
    from openswap import claude_desktop_links as links
    native = object.__new__(links.MacOSLinks)
    native.application = OPENSWAP.resolve()
    error = Mock(domain=Mock(return_value=domain), code=Mock(return_value=-10814))
    error.localizedDescription.return_value = GOOGLE
    error.userInfo.return_value = {'callback': GOOGLE}
    native.workspace = Mock()
    native.workspace.URLsForApplicationsToOpenURL_.return_value = [SimpleNamespace(path=lambda: str(OPENSWAP))]
    native.workspace.setDefaultApplicationAtURL_toOpenURLsWithScheme_completionHandler_.side_effect = (
        lambda path, scheme, callback: callback(error))
    monkeypatch.setattr(links, 'register_application', Mock())
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(NSURL=SimpleNamespace(
        URLWithString_=lambda value: value, fileURLWithPath_=lambda value: value)))
    done = Mock()
    native.set_handler(OPENSWAP, done)
    done.assert_called_once_with(False)
    safe_domain = domain if domain == 'NSOSStatusErrorDomain' else 'other'
    assert f'macos_handler_failed restoring=False domain={safe_domain} code=-10814' in caplog.text
    assert GOOGLE not in caplog.text
    error.localizedDescription.assert_not_called()
    error.userInfo.assert_not_called()


def test_setup_failure_reaches_the_normal_log_file(env, tmp_path):
    import logging
    from openswap.logging_config import setup_logging
    logger = logging.getLogger('openswap')
    handlers, level = logger.handlers[:], logger.level
    setup_logging(tmp_path)
    try:
        env.router.prepare()
        env.native.current = Mock(side_effect=OSError(13, GOOGLE))
        env.now[0] += 3
        env.router.poll()
        for handler in logger.handlers:
            handler.flush()
        text = (tmp_path / 'openswap.log').read_text()
        assert 'WARNING - Claude sign-in links: setup_failed exception=PermissionError errno=13' in text
        assert GOOGLE not in text
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers = handlers
        logger.setLevel(level)


def gone():
    raise OSError('Launch Services unavailable')


@pytest.mark.parametrize('held, ended, changing, needed, current, lost', [
    (True, False, False, True, lambda: CLAUDE, True),
    (True, False, False, True, lambda: OPENSWAP, False),
    (True, False, False, True, lambda: None, None),
    (True, False, False, True, gone, None),
    (None, False, False, True, lambda: CLAUDE, False),
    (False, False, False, True, lambda: CLAUDE, False),
    (True, True, False, True, lambda: CLAUDE, False),
    (True, True, True, True, lambda: CLAUDE, False),
    (True, False, True, True, lambda: CLAUDE, None),
    (True, False, False, False, lambda: CLAUDE, False),
    (True, False, False, None, lambda: CLAUDE, None)])
def test_ownership_is_lost_only_when_a_held_handler_is_taken_while_needed(held, ended, changing, needed, current, lost):
    assert ownership_lost(held=held, ended=ended, changing=changing, needed=needed,
                          current=current, application=OPENSWAP, waited=False) is lost


@pytest.mark.parametrize('held, changing, needed, current, lost', [
    (True, False, True, lambda: None, True),
    (True, False, True, gone, True),
    (True, False, True, lambda: OPENSWAP, False),
    (True, False, True, lambda: CLAUDE, True),
    (True, True, True, lambda: None, None),
    (True, False, None, lambda: None, None),
    (False, False, True, lambda: None, False)])
def test_an_owner_macos_cannot_name_counts_as_taken_once_the_wait_is_over(held, changing, needed, current, lost):
    assert ownership_lost(held=held, ended=False, changing=changing, needed=needed,
                          current=current, application=OPENSWAP, waited=True) is lost


@pytest.mark.parametrize('current, held, reconnecting, paused, noticed, shared, step', [
    (OPENSWAP, None, False, False, False, False, 'held'),
    (OPENSWAP, True, True, False, False, False, 'held'),
    (OPENSWAP, None, False, True, False, False, 'held'),
    (OPENSWAP, None, False, True, True, True, 'held'),
    (CLAUDE, None, False, False, False, False, 'claim'),
    (CLAUDE, False, False, False, False, False, 'claim'),
    (CLAUDE, True, True, False, False, False, 'claim'),
    (None, True, True, False, False, False, 'claim'),
    (CLAUDE, True, False, False, False, False, 'claim'),
    (OTHER, None, False, False, False, False, 'claim'),
    (OTHER, True, True, False, False, False, 'claim'),
    (OTHER, True, False, False, False, False, 'lost'),
    (None, True, False, False, False, False, 'wait'),
    (None, None, False, False, False, False, 'claim'),
    (CLAUDE, None, False, True, False, False, 'notice'),
    (None, None, False, True, False, False, 'notice'),
    (CLAUDE, True, True, True, False, False, 'notice'),
    (CLAUDE, None, False, True, True, False, 'paused'),
    (CLAUDE, True, True, True, True, False, 'paused'),
    (CLAUDE, None, False, True, True, True, 'notice'),
    (None, True, True, True, True, True, 'notice')])
def test_a_handler_taken_after_it_was_held_is_claimed_back_only_from_claude_or_on_reconnect(
        current, held, reconnecting, paused, noticed, shared, step):
    assert claim_step(current=current, application=OPENSWAP, claude=current == CLAUDE, held=held,
                      reconnecting=reconnecting, paused=paused, noticed=noticed, shared=shared, pending=True) == step


@pytest.mark.parametrize('current, held, reconnecting, paused, step', [
    (None, True, False, False, 'claim'),
    (OTHER, True, False, False, 'lost'),
    (None, True, True, False, 'claim'),
    (None, True, False, True, 'notice'),
    (None, None, False, False, 'claim'),
    (CLAUDE, True, False, False, 'claim')])
def test_the_last_ownership_check_claims_back_an_unknown_owner_and_reports_another_app(current, held, reconnecting, paused, step):
    assert claim_step(current=current, application=OPENSWAP, claude=current == CLAUDE, held=held,
                      reconnecting=reconnecting, paused=paused, noticed=False, shared=False, pending=False) == step


def take_over(e):
    e.native.owner = OTHER
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()


def relaunch(e):
    e.native.launched()
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()


@pytest.mark.parametrize('start', ['claimed', 'already_owned'])
def test_a_handler_another_app_takes_is_reported_once_and_only_reconnect_claims_it_again(env, start):
    e = env
    if start == 'claimed':
        claim(e)
    else:
        e.native.owner = e.native.application
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
    requests = len(e.native.requests)
    take_over(e)
    e.error.assert_called_once_with(TAKEN)
    for _ in range(3):
        relaunch(e)
    assert len(e.native.requests) == requests
    e.error.assert_called_once()
    e.router.prepare(retry=True)
    e.now[0] += 3
    e.router.poll()
    e.native.respond(True)
    e.router.poll()
    take_over(e)
    assert e.error.call_count == 2


def test_a_kept_handler_is_not_reported(env):
    e = env
    claim(e)
    relaunch(e)
    e.error.assert_not_called()


def test_a_declined_claim_reports_only_the_claim_failure(env):
    e = env
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    e.native.respond(False)
    take_over(e)
    e.error.assert_called_once_with(PAUSED)


@pytest.mark.parametrize('state', ['claim_pending', 'disabled', 'not_needed', 'quitting'])
def test_no_loss_check_while_the_handler_is_in_flux_or_unneeded(env, state):
    e = env
    claim(e)
    e.native.launched()
    if state == 'claim_pending':
        e.native.owner = e.native.saved
        e.router.prepare(retry=True)
        e.now[0] += 3
        e.router.poll()
        assert e.router.changing
    if state == 'disabled': e.enabled[0] = False
    if state == 'not_needed': e.needed[0] = False
    if state == 'quitting': e.router.restore(Mock())
    e.native.owner = OTHER
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()
    assert TAKEN not in [call.args[0] for call in e.error.call_args_list]


def test_a_failed_reconnect_claim_shows_only_its_own_error(env):
    from openswap.claude_desktop import ClaudeDesktopError
    e = env
    claim(e)
    e.native.owner = e.native.saved
    e.native.set_handler = Mock(side_effect=ClaudeDesktopError('Move OpenSwap to Applications'))
    e.router.prepare(retry=True)
    e.now[0] += 3
    e.router.poll()
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()
    e.error.assert_called_once_with('Move OpenSwap to Applications')


@pytest.mark.parametrize('obstacle', ['needed_unknown', 'handler_unreadable'])
def test_a_loss_check_that_cannot_run_yet_waits_and_then_reports(env, obstacle):
    e = env
    claim(e)
    e.native.owner = OTHER
    if obstacle == 'needed_unknown':
        e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    else:
        e.native.current = Mock(side_effect=OSError('Launch Services unavailable'))
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()
    e.router.poll()
    e.error.assert_not_called()
    assert len(e.native.requests) == 1
    assert e.router.verify_at is not None
    if obstacle == 'needed_unknown':
        e.router.needed = lambda: e.needed[0]
    else:
        del e.native.current
    e.router.poll()
    e.error.assert_called_once_with(TAKEN)
    assert len(e.native.requests) == 1


@pytest.mark.parametrize('owner, requests, notice', [
    ('claude', 2, None), ('other', 1, TAKEN), ('openswap', 1, None), ('never', 2, None)])
def test_an_unknown_owner_after_holding_waits_then_is_claimed_back_or_reported(env, owner, requests, notice):
    e = env
    claim(e)
    e.native.owner = None
    e.native.launched()
    e.now[0] += 3
    e.router.poll()
    e.now[0] += OWNERSHIP_CHECK
    e.router.poll()
    assert len(e.native.requests) == 1
    e.error.assert_not_called()
    assert e.router.verify_at is not None
    e.native.owner = {'claude': e.native.saved, 'other': OTHER, 'openswap': e.native.application, 'never': None}[owner]
    if owner == 'never':
        e.now[0] = e.router.verify_at + UNKNOWN_OWNER_WAIT - 1
        e.router.poll()
        e.error.assert_not_called()
        e.now[0] += 1
    e.router.poll()
    assert len(e.native.requests) == requests
    assert e.error.call_args_list == ([call(notice)] if notice else [])
    assert e.router.verify_at is None
    if owner == 'never':
        e.native.respond(True)
        e.router.poll()
        assert e.router.held and not e.native.paused()


@pytest.mark.parametrize('cause, notice', [
    ('taken', TAKEN), ('declined', PAUSED), ('unreadable', SETUP_FAILED), ('paused_earlier', PAUSED),
    ('store_unreadable', SETUP_FAILED)])
def test_reconnect_in_a_notice_claims_the_links_again(env, cause, notice):
    e = env
    e.click[0] = True
    if cause == 'store_unreadable':
        store = e.router.needed
        e.router.needed = Mock(side_effect=OSError('registry unreadable'))
        e.router.prepare(retry=True)
        e.now[0] += RECHECK
        e.router.poll()
        e.router.needed = store
    elif cause == 'taken':
        claim(e)
        take_over(e)
    elif cause == 'paused_earlier':
        e.native.pause(True)
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
    else:
        if cause == 'unreadable':
            e.native.current = Mock(side_effect=OSError('Launch Services unavailable'))
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
        if cause == 'declined':
            e.native.respond(False)
            e.router.poll()
        else:
            del e.native.current
    e.error.assert_called_once_with(notice)
    assert e.offers[0] is not None
    requests = len(e.native.requests)
    e.now[0] += RECHECK
    e.router.poll()
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == requests + 1
    e.native.respond(True)
    e.router.poll()
    assert e.router.held and not e.native.paused()
    e.error.assert_called_once()


def take_over_unnoticed(e):
    claim(e)
    e.native.owner = e.native.saved
    e.router.verify_at = None


@pytest.mark.parametrize('blocked', ['at_the_claim', 'when_chosen'])
def test_a_reconnect_the_profile_store_holds_up_claims_once_the_store_answers(env, blocked):
    e = env
    take_over_unnoticed(e)
    store = e.router.needed
    if blocked == 'when_chosen':
        e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    e.router.prepare(retry=True)
    e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == 1
    e.router.needed = store
    e.now[0] += RECHECK
    e.router.poll()
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == 2
    e.native.respond(True)
    e.router.poll()
    e.error.assert_not_called()


def test_a_reconnect_the_profile_store_never_answers_reports_the_setup_failure(env):
    e = env
    take_over_unnoticed(e)
    e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    e.router.prepare(retry=True)
    for _ in range(3):
        e.now[0] += RECHECK
        e.router.poll()
    e.error.assert_called_once_with(SETUP_FAILED)
    assert len(e.native.requests) == 1


def test_a_pause_after_a_reconnect_cancels_it_with_only_its_own_notice(env):
    e = env
    take_over_unnoticed(e)
    store = e.router.needed
    e.router.needed = Mock(side_effect=OSError('registry unreadable'))
    e.router.prepare(retry=True)
    e.router._lost(OTHER)
    e.router.needed = store
    e.now[0] += RECHECK
    e.router.poll()
    relaunch(e)
    assert len(e.native.requests) == 1
    e.error.assert_called_once_with(TAKEN)


@pytest.mark.parametrize('state, notice', [
    ('taken', True), ('missing', True), ('disabled', False), ('not_needed', False)])
def test_a_pause_from_an_earlier_run_is_explained_once_and_never_claims(env, state, notice):
    e = env
    e.native.pause(True)
    if state == 'missing': e.native.owner = None
    if state == 'disabled': e.enabled[0] = False
    if state == 'not_needed': e.needed[0] = False
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    for _ in range(3):
        relaunch(e)
    assert e.native.requests == []
    assert e.error.call_args_list == ([((PAUSED,),)] if notice else [])


@pytest.mark.parametrize('owner, notices', [('claude', []), ('other', [TAKEN])])
@pytest.mark.parametrize('start', ['paused_in_an_earlier_run', 'claim_reported_failed_but_applied'])
def test_links_openswap_holds_leave_no_pause_so_a_later_takeover_is_handled(env, start, owner, notices):
    e = env
    if start == 'paused_in_an_earlier_run':
        e.native.pause(True)
        e.native.owner = e.native.application
        e.router.prepare()
    else:
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
        e.native.owner = e.native.application
        e.native.respond(False)
    e.now[0] += 3
    e.router.poll()
    assert not e.native.paused()
    requests = len(e.native.requests)
    e.native.launched()
    e.native.owner = e.native.saved if owner == 'claude' else OTHER
    e.now[0] += 3
    e.router.poll()
    assert len(e.native.requests) == requests + (owner == 'claude')
    assert [args[0] for args, _ in e.error.call_args_list] == notices


@pytest.mark.parametrize('start', [{1}, {1, 2}])
def test_a_pause_is_explained_again_only_when_a_second_claude_opens(env, start):
    e = env
    e.native.pause(True)
    e.native.running = start
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    e.native.running = {1, 2}
    relaunch(e)
    # Choosing an open profile, a second check for the same launch, more
    # profiles reopening one by one, and one of them closing.
    for running in ({1, 2}, {1, 2}, {1, 2, 4}, {1, 2, 4, 5}, {1, 4, 5}):
        e.native.running = running
        e.router.prepare()
        e.now[0] += 3
        e.router.poll()
    # Back to one Claude, then a second opens.
    e.native.running = {1, 3}
    relaunch(e)
    assert e.native.requests == []
    first = [PAUSED, SHARED_PAUSED] if len(start) == 1 else [SHARED_PAUSED]
    assert [args[0] for args, _ in e.error.call_args_list] == first + [SHARED_PAUSED]


def test_a_takeover_noticed_at_a_launch_is_not_explained_again_for_the_same_instances(env):
    e = env
    e.native.running = {1, 2}
    claim(e)
    e.native.owner = OTHER
    e.native.launched()
    e.now[0] += 3
    e.router.poll()
    e.router.prepare()
    e.now[0] += 3
    e.router.poll()
    e.error.assert_called_once_with(TAKEN)


@pytest.mark.parametrize(("link", "route"), [
    (GOOGLE, "signin"),
    (MAGIC, "signin"),
    ("claude://claude.ai/mcp-auth-callback/sdk?code=secret&state=s", "connector_sdk"),
    ("claude://claude.ai/mcp-auth-callback/abc-123?step=finish", "connector"),
    ("claude://code/continue?session=local_secret", "code/continue"),
    ("claude://claude.ai/artifact/private-id", "claude.ai/artifact"),
    ("claude://user:secret@claude.ai/new", "claude.ai/new"),
    ("claude://claude.ai/oauth/token=secret", "claude.ai/other"),
    ("claude://claude.ai/secretaccesstoken", "claude.ai/other"),
    ("claude://claude.ai/a%2Fsecret", "claude.ai/other"),
    ("claude://claude.ai/0123456789abcdef", "claude.ai/other"),
    ("claude:SECRETTOKEN", "other"),
    ("claude:///abcdef", "other"),
    ("claude://abcdefsecrettoken1234/x", "other"),
    ("claude://[bad/x", "unparsable"),
])
def test_link_route_names_where_a_link_points_without_its_payload(link, route):
    assert link_route(link) == route
