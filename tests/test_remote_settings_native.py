"""Settings › Remote drawn in the real panel (opt-in: OPENSWAP_NATIVE_UI_TESTS=1 on macOS)."""

import os
import sys

import pytest

if sys.platform != "darwin" or os.environ.get("OPENSWAP_NATIVE_UI_TESTS") != "1":
    pytest.skip("set OPENSWAP_NATIVE_UI_TESTS=1 on macOS", allow_module_level=True)
AppKit = pytest.importorskip("AppKit")

from openswap import menubar_panel
from openswap.menubar import SETTINGS_PAGE, SETTINGS_SECTION_REMOTE, MenuBarSettings

STATUS = {
    "process_state": "running", "provider": {"available": True}, "remote_connectivity": "online",
    "account_picker": {"pinned_account_ref": None, "codex": [], "claude": [], "allowlist": []},
    "folders": [("opensoft", "opensoft", "~/GitHub/opensoft", ""), ("veba", "veba", "~/GitHub/veba", "read only")],
    "folder_notice": "⚠ ~/Desktop: no git repos in it.",
}


def descendants(view):
    yield view
    for child in view.subviews():
        yield from descendants(child)


def make_panel(**status):
    AppKit.NSApplication.sharedApplication()
    panel = menubar_panel.MenuBarPanel(
        on_switch=None, on_rotate=None, on_best=None, on_toggle_auto=None, on_more=None,
        auto_enabled=lambda: False, snapshot=lambda: {"accounts": []}, threshold=lambda: 90,
        settings=MenuBarSettings, worker_enabled=lambda: True, worker_paused=lambda: False,
        worker_status=lambda: {**STATUS, **status}, worker_paired=lambda: True,
    )
    panel._popover = AppKit.NSPopover.alloc().init()
    panel._page = SETTINGS_PAGE
    panel._settings_section = SETTINGS_SECTION_REMOTE
    panel.reload()
    return panel


@pytest.fixture
def panel():
    panel = make_panel()
    yield panel
    panel.close()


def _labels(root):
    return {str(v.stringValue()): v for v in descendants(root)
            if isinstance(v, AppKit.NSTextField) and not v.isEditable() and v.stringValue()}


def test_remote_labels_fit_and_sections_are_drawn(panel):
    labels = _labels(panel._controller.view())
    for text in ("Remote tasks", "Account", "Folders", "Status", "Local worker", "Pause new tasks", "Setup",
                 "Tasks use", "Also allow", "opensoft", "Active job"):
        field = labels[text]
        needed = field.cell().cellSizeForBounds_(AppKit.NSMakeRect(0, 0, 10000, 100)).width
        assert needed <= field.frame().size.width + 0.5, text
    assert labels["~/GitHub/veba · read only"].toolTip() == "veba · ~/GitHub/veba · read only"
    assert labels["Running · online · idle"].accessibilityLabel() == "Status: Running · online · idle"
    assert labels["Folders"].frame().origin.y - labels["Also allow"].frame().origin.y > 40


def test_details_expand_to_the_full_status_fields(panel):
    root = panel._controller.view()
    details = next(v for v in descendants(root) if isinstance(v, AppKit.NSButton) and "Details" in str(v.title()))
    assert details.accessibilityValue() == "Collapsed"
    details.performClick_(None)
    assert any("provider available" in text for text in _labels(panel._controller.view()))


def test_a_long_remote_page_scrolls_within_the_screen():
    folders = [(f"org{n}", f"org{n}", f"~/GitHub/org{n}", "") for n in range(16)]
    panel = make_panel(folders=folders)
    try:
        panel._available_panel_height = lambda: 460
        panel.reload()
        assert panel._settings_scroll is not None
        assert panel._controller.view().frame().size.height <= 460
    finally:
        panel.close()


def test_live_tasks_and_the_task_limit_are_drawn():
    view = {"supported": True, "accounts": 1, "ready": True, "claude_version": "2.1.285", "claude_update": "2.1.300",
            "checking": False}
    panel = make_panel(live_setup=view, permission_override="no-shell")
    try:
        root = panel._controller.view()
        labels = _labels(root)
        for text in ("Live tasks", "Task limit"):
            field = labels[text]
            assert field.cell().cellSizeForBounds_(AppKit.NSMakeRect(0, 0, 10000, 100)).width <= (
                field.frame().size.width + 0.5), text
        assert any("on · Claude Code 2.1.285" in text for text in labels)
        assert any(text.startswith("Claude Code was updated to 2.1.300.") for text in labels)
        assert any(isinstance(v, AppKit.NSButton) and str(v.title()) == "Check Again…" for v in descendants(root))
    finally:
        panel.close()


def test_an_info_button_opens_its_switch_help_under_the_row():
    panel = make_panel(attention={"notices": True, "slack_replies": True, "launcher": "openswap claude"})
    try:
        root = panel._controller.view()
        before = root.frame().size.height
        assert not any("allow commands from Slack" in text for text in _labels(root))
        info = next(v for v in descendants(root) if isinstance(v, AppKit.NSButton)
                    and v.accessibilityLabel() == "About Replies from Slack")
        assert "allow commands from Slack" in info.toolTip()
        info.performClick_(None)
        root = panel._controller.view()
        (help_text,) = [v for text, v in _labels(root).items() if "allow commands from Slack" in text]
        needed = help_text.cell().cellSizeForBounds_(
            AppKit.NSMakeRect(0, 0, help_text.frame().size.width, 1000)).height
        assert needed <= help_text.frame().size.height + 0.5
        assert root.frame().size.height > before or panel._settings_scroll is not None
    finally:
        panel.close()
