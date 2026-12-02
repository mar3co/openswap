"""Organizations a signed-in Desktop email can use that Claude Code has no login for."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openswap import menubar
from openswap.claude_desktop import ClaudeDesktopError, DesktopProfiles
from openswap.claude_desktop_code import SIGN_IN_OPEN
from openswap.claude_desktop_menu import SWITCH_OPEN, ClaudeDesktopMenu
from openswap.exceptions import ClaudeSwitchError
from openswap.menubar_display import (
    SETTINGS_SECTION_GENERAL,
    MenuBarSettings,
    NotificationCopy,
    claude_add_organization_opened_message,
    missing_organizations,
    missing_organizations_line,
    missing_organizations_menu,
    organization_suggestion_key,
    settings_page_rows,
    shows_organization_suggestions,
)
from tests.menubar_harness import extract_class

PERSONAL = "22222222-2222-4222-8222-222222222222"
TEAM = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"
OWNER, SECOND = "Owner@example.test", "second@example.test"
DETECTED = [
    ("p1", (OWNER, ((PERSONAL, "Personal"), (TEAM, "Acme")))),
    ("p2", (OWNER, ((TEAM, "Acme"),))),  # a second profile signed in to the same email
    ("p3", (SECOND, ((OTHER, "Acme"),))),
]


def saved(email):
    return {PERSONAL: "Personal"} if email == OWNER else {}


def test_saved_and_dismissed_organizations_are_not_suggested():
    rows = missing_organizations(DETECTED, saved)
    assert [(row["profile"], row["email"], row["uuid"], row["name"]) for row in rows] == [
        ("p1", OWNER, TEAM, "Acme"), ("p3", SECOND, OTHER, "Acme")]
    assert rows[0]["key"] == organization_suggestion_key(OWNER, TEAM) == f"owner@example.test/{TEAM}"

    assert missing_organizations(DETECTED, saved, hidden=[rows[0]["key"]]) == rows[1:]
    assert missing_organizations(DETECTED, lambda _email: {PERSONAL: "", TEAM: "", OTHER: ""}) == []


def test_the_line_names_a_single_organization_and_counts_several():
    rows = missing_organizations(DETECTED, saved)
    assert missing_organizations_line([]) == ""
    assert missing_organizations_line(rows[:1]) == "1 organization not added: Acme"
    assert missing_organizations_line(rows) == "2 organizations not added"
    rows = missing_organizations(DETECTED, saved, adding=(SECOND.upper(), OTHER.upper(), "Acme"))
    assert missing_organizations_line(rows) == "Finish the Acme sign-in in your browser"


def test_the_menu_adds_or_dismisses_each_organization_by_its_email():
    row = missing_organizations(DETECTED, saved)[0]
    assert missing_organizations_menu([row]) == [
        ("Add Acme (Owner@example.test)", "add", row["key"]),
        None,
        ("Don’t suggest Acme (Owner@example.test)", "hide", row["key"]),
    ]
    row = missing_organizations(DETECTED, saved, adding=(OWNER, TEAM, "Acme"))[0]
    assert missing_organizations_menu([row])[0] == ("Cancel sign-in to Acme (Owner@example.test)", "cancel", row["key"])


@pytest.mark.parametrize("provider, state, cards, shown", [
    ("claude", "ready", True, True),
    ("claude", "ready", False, True),  # no saved account yet: every organization is still one to add
    ("claude", "loading", False, False),
    ("claude", "error", False, False),
    ("chatgpt", "ready", True, False),
])
def test_suggestions_show_for_a_readable_claude_roster_even_when_it_is_empty(provider, state, cards, shown):
    assert shows_organization_suggestions(provider, state, cards) is shown


@pytest.mark.parametrize("detected, hidden", [
    (DETECTED, [organization_suggestion_key(OWNER, TEAM)]),  # dismissed while its browser was open
    ([], []),  # its Desktop profile signed out
])
def test_the_sign_in_in_progress_keeps_its_row_so_it_can_be_canceled(detected, hidden):
    rows = missing_organizations(detected, saved, hidden, adding=(OWNER, TEAM, "Acme"))
    assert [(row["email"], row["uuid"], row["name"]) for row in rows if row["adding"]] == [(OWNER, TEAM, "Acme")]
    assert ("Cancel sign-in to Acme (Owner@example.test)", "cancel", rows[-1]["key"]) in missing_organizations_menu(rows)


@pytest.mark.parametrize("stored, loaded", [(["a/b", 3, None], ["a/b"]), ("a/b", [])])
def test_dismissals_load_as_text_keys_only(tmp_path, stored, loaded):
    path = tmp_path / "menubar_settings.json"
    path.write_text(json.dumps({"hidden_organization_suggestions": stored}))
    assert MenuBarSettings.load(path).hidden_organization_suggestions == loaded


@pytest.mark.parametrize("desktop, hidden, shown", [(True, ["a/b"], True), (True, [], False), (False, ["a/b"], False)])
def test_settings_offers_to_show_dismissed_suggestions_again(desktop, hidden, shown):
    settings = MenuBarSettings(desktop_features_enabled=desktop, hidden_organization_suggestions=hidden)
    rows = settings_page_rows(settings, strategy="balanced", threshold=90, section=SETTINGS_SECTION_GENERAL)
    assert any(row["id"] == "organization_suggestions_reset" for row in rows) is shown


@pytest.fixture
def app(tmp_path):
    methods = {"_missing_claude_organizations", "_on_organization_suggestion",
               "_set_hidden_organization_suggestions", "_on_setting"}
    scope = {"missing_organizations": missing_organizations, "ClaudeSwitchError": ClaudeSwitchError,
             "NotificationCopy": NotificationCopy, "settings_path": tmp_path / "menubar_settings.json",
             "claude_add_organization_opened_message": claude_add_organization_opened_message}
    app = extract_class(menubar.__file__, "MenuBarApp", methods, scope)()
    app.settings = MenuBarSettings(desktop_features_enabled=True)
    app.switcher = SimpleNamespace(saved_organizations=saved)
    app.started, app.notified, app.errors = [], [], []
    app.opens = True
    app._claude_desktop_profiles = SimpleNamespace(
        monitor=SimpleNamespace(organizations=dict(DETECTED)),
        code=SimpleNamespace(adding=None, cancel_organization=Mock()),
        add_organization=lambda *wanted: app.started.append(wanted) or app.opens,
    )
    app._panel = None
    app._notify = app.notified.append
    app._show_error = app.errors.append
    app.settings_path = scope["settings_path"]
    return app


def test_suggestions_need_desktop_features_and_a_readable_roster(app):
    assert len(app._missing_claude_organizations()) == 2

    def unreadable(_email):
        raise ClaudeSwitchError("torn roster")

    app.switcher.saved_organizations = unreadable
    assert app._missing_claude_organizations() == []
    app.switcher.saved_organizations = saved
    app.settings.desktop_features_enabled = False
    assert app._missing_claude_organizations() == []


def test_adding_a_suggestion_opens_the_background_sign_in_and_names_the_organization(app):
    row = app._missing_claude_organizations()[0]
    app._on_organization_suggestion("add", row)
    assert app.started == [("p1", OWNER, TEAM, "Acme")]
    assert app.notified[0].title == "Sign in to Acme" and "choose Acme" in app.notified[0].body
    assert "stays on the account" in app.notified[0].body

    app.opens = False  # the sign-in could not start; the reason was already shown
    app._on_organization_suggestion("add", row)
    assert len(app.started) == 2 and len(app.notified) == 1


def test_the_open_sign_in_is_marked_and_can_be_canceled(app):
    code = app._claude_desktop_profiles.code
    code.adding = (OWNER, TEAM, "Acme")
    row = app._missing_claude_organizations()[0]
    assert row["adding"]
    app._on_organization_suggestion("cancel", row)
    code.cancel_organization.assert_called_once_with()
    assert app.started == [] and app.notified == []


@pytest.mark.parametrize("state, error", [
    ({}, None),
    ({"enabled": False}, ""),
    ({"busy": True}, SWITCH_OPEN),
    ({"blocked": True}, SWITCH_OPEN),
    ({"updating": True}, "Choose Resume update or Cancel update before managing Claude profiles."),
    ({"login_open": True}, SIGN_IN_OPEN),
    ({"refused": ClaudeDesktopError("The Desktop account changed. Try again.")},
     "The Desktop account changed. Try again."),
])
def test_the_sign_in_opens_only_when_the_profile_actions_would(tmp_path, state, error):
    connector = Mock()
    connector.add_organization.side_effect = state.get("refused")
    menu = ClaudeDesktopMenu(
        store=DesktopProfiles(tmp_path / "desktop"), prompt=Mock(), show_error=Mock(), changed=Mock(), notify=Mock(),
        enabled=lambda: state.get("enabled", True), code_connector=connector,
        blocked=lambda: state.get("blocked", False),
        code_login_allowed=lambda: not state.get("login_open"),
        updater=SimpleNamespace(pending=lambda: state.get("updating", False)))
    menu.busy = state.get("busy", False)
    assert menu.add_organization("p1", OWNER, TEAM, "Acme") is (error is None)
    assert connector.add_organization.called is (error is None or "refused" in state)
    assert [call.args[0] for call in menu.show_error.call_args_list] == ([error] if error else [])


def test_a_dismissal_is_saved_and_settings_can_bring_it_back(app):
    first, second = app._missing_claude_organizations()
    app._on_organization_suggestion("hide", first)
    app._on_organization_suggestion("hide", first)  # still listed while its sign-in is open
    assert app._missing_claude_organizations() == [second] and app.started == []
    assert MenuBarSettings.load(app.settings_path).hidden_organization_suggestions == [first["key"]]

    app._on_setting("organization_suggestions_reset", None)
    assert app._missing_claude_organizations() == [first, second]
    assert MenuBarSettings.load(app.settings_path).hidden_organization_suggestions == []


def test_a_dismissal_that_cannot_be_saved_is_not_applied(app, monkeypatch):
    def refuse(self, path):
        raise OSError("read-only")

    monkeypatch.setattr(MenuBarSettings, "save", refuse)
    app._on_organization_suggestion("hide", app._missing_claude_organizations()[0])
    assert len(app._missing_claude_organizations()) == 2 and len(app.errors) == 1
