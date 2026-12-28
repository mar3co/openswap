"""Click popover for the macOS menu bar — drawn usage bars, not a text menu.

Imported only from ``menubar.run`` after rumps/AppKit are available. The
status item stays a short title; this panel is what opens on click.
"""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from pathlib import Path

import objc
from AppKit import (
    NSApp,
    NSAppearance,
    NSAppearanceNameAqua,
    NSAppearanceNameDarkAqua,
    NSApplication,
    NSBezierPath,
    NSButton,
    NSButtonTypePushOnPushOff,
    NSButtonTypeSwitch,
    NSColor,
    NSControlSizeSmall,
    NSEvent,
    NSEventMaskLeftMouseDown,
    NSFont,
    NSFontAttributeName,
    NSFontWeightMedium,
    NSFontWeightRegular,
    NSFontWeightSemibold,
    NSGraphicsContext,
    NSImage,
    NSImageLeft,
    NSImageOnly,
    NSImageScaleProportionallyUpOrDown,
    NSImageView,
    NSLineBreakByTruncatingMiddle,
    NSLineBreakByTruncatingTail,
    NSLineBreakByWordWrapping,
    NSMenu,
    NSMenuItem,
    NSNoImage,
    NSPasteboard,
    NSPasteboardTypeString,
    NSPopUpButton,
    NSPopover,
    NSPopoverBehaviorApplicationDefined,
    NSRectEdgeMinY,
    NSScrollerStyleOverlay,
    NSScrollView,
    NSSecureTextField,
    NSTextField,
    NSTrackingArea,
    NSTrackingActiveAlways,
    NSTrackingInVisibleRect,
    NSTrackingMouseEnteredAndExited,
    NSView,
    NSViewController,
    NSVariableStatusItemLength,
    NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialMenu,
    NSVisualEffectStateActive,
    NSVisualEffectView,
    NSWorkspace,
)
try:
    from AppKit import NSSwitch
except ImportError:  # macOS 14 and older
    NSSwitch = None
try:
    from AppKit import NSImageSymbolConfiguration
except ImportError:  # macOS 10.15 and older
    NSImageSymbolConfiguration = None
from Foundation import (
    NSAffineTransform,
    NSAttributedString,
    NSDistributedNotificationCenter,
    NSMakeRect,
    NSNotificationSuspensionBehaviorDeliverImmediately,
    NSObject,
    NSPointInRect,
    NSRunLoop,
    NSRunLoopCommonModes,
    NSTimer,
    NSUserDefaults,
    NSURL,
)

from openswap.menubar_dialog import forward_edit_shortcut
from openswap.brand_motion import (
    BRAND_MOTION_DURATION,
    SWAP_MOTION_DURATION,
    brand_mark_centers,
    brand_motion_progress,
    swap_motion_separation,
    swap_motion_width,
)
from openswap.menubar import (
    HEADER_LABEL_CAP_MID,
    HEADER_TITLE_H,
    MAIN_PAGE,
    MenuBarSettings,
    PANEL_SCREEN_MARGIN,
    PANEL_WIDTH,
    POPOVER_AUTO_CLOSE_S,
    SETTINGS_PAGE,
    SETTINGS_POPUP_W,
    SETTINGS_SECTION_AUTOMATION,
    SETTINGS_SECTION_DESKTOP,
    SETTINGS_SECTION_GENERAL,
    SETTINGS_SECTION_REMOTE,
    SETTINGS_SECTIONS,
    settings_sections,
    TOKEN_PAGE,
    apply_chatgpt_activation,
    DesktopCapability,
    panel_accounts,
    provider_cards,
    provider_empty_state,
    login_panel_state,
    missing_organizations_line,
    shows_organization_suggestions,
    missing_organizations_menu,
    provider_shared_copy,
    provider_tab_name,
    provider_tab_title,
    provider_tabs,
    claude_desktop_profile_rows,
    desktop_profile_usage,
    desktop_profile_actions,
    desktop_profile_height,
    resolve_popover_theme,
    card_badge_text,
    card_list_height,
    kept_card_list_offset,
    card_menu_items,
    card_title_suffix,
    chatgpt_tab_desktop,
    settings_header_frames,
    settings_page_rows,
    STALE_PARENT,
    TOKEN_CREDIT_HINT,
    parent_link_choice,
    token_entry_state,
    window_suffix,
    trailing_header_frames,
    trailing_row_frames,
)
from openswap.theme import (
    ACCENT,
    ACCENT_LIGHT,
    CRIT_PCT,
    FOREGROUND,
    FOREGROUND_LIGHT,
    MUTED,
    MUTED_LIGHT,
    SEV_CRIT,
    SEV_CRIT_LIGHT,
    SEV_OK,
    SEV_OK_LIGHT,
    SEV_WARN,
    SEV_WARN_LIGHT,
    TRACK,
    TRACK_LIGHT,
    WARN_PCT,
)

STATUS_AUTOSAVE_NAME = "com.opensoft.openswap.menubar"


def pin_status_item(nsstatusitem) -> None:
    """Remember Cmd-drag order across launches.

    macOS has no API to sit next to another app's extra (e.g. Claude). Setting
    an autosave name is what makes a user-placed position actually stick.
    """
    nsstatusitem.setAutosaveName_(STATUS_AUTOSAVE_NAME)


def fit_status_item(nsstatusitem, *, title: str | None = None) -> None:
    """Keep the brand visible, with optional account text sized by AppKit.

    rumps writes ``NSStatusItem.setTitle_`` (deprecated). The visible extra
    is the button, so we set that too. A separate image keeps logo-only states
    visible without adding a text glyph or a display preference.
    """
    button = nsstatusitem.button()
    if button is None:
        return
    shown = str(button.title() or "") if title is None else title
    button.setTitle_(shown)
    brand = _brand_image()
    if brand is not None:
        # Copy so sizing the menu-bar image does not change the header asset.
        icon = brand.copy()
        icon.setSize_((16, 16))
        button.setImage_(icon)
        button.setImagePosition_(NSImageLeft if shown else NSImageOnly)
    else:
        button.setImage_(None)
        button.setImagePosition_(NSNoImage)
        shown = shown or "OpenSwap"
        button.setTitle_(shown)
    button.setAccessibilityLabel_(f"OpenSwap, {shown}" if shown else "OpenSwap")
    nsstatusitem.setLength_(NSVariableStatusItemLength)


PAD = 12.0
HEADER_H = 36.0
HOLD_LINE_H = 16.0
RUNNING_LINE_H = 16.0
SUGGESTION_LINE_H = 20.0
FOOTER_H = 38.0
SETTINGS_TOGGLE_H = 30.0
SETTINGS_GROUP_H = 22.0
SETTINGS_CHOICE_LABEL_H = 16.0
SETTINGS_BTN_H = 22.0
SETTINGS_BTN_GAP_X = 6.0
SETTINGS_BTN_GAP_Y = 4.0
SETTINGS_ROW_GAP = 6.0
# Extra room above a section header that follows other rows.
SETTINGS_SECTION_GAP = 10.0
SETTINGS_POPUP_H = 24.0
# Room left for a short label ("Also allow") beside a full-width popup.
SETTINGS_WIDE_POPUP_LABEL_W = 92.0
SETTINGS_BACK_W = 64.0
SETTINGS_BACK_H = 22.0
SETTINGS_TABS_H = 40.0
# Header gear / ellipsis: a 28pt hit target around a 15pt symbol (~16pt of
# ink). OUTSET lets the button padding reach into the margin so the glyph's
# right edge mirrors the brand mark's inset on the left.
HEADER_ICON_SIZE = 28.0
HEADER_ICON_POINT = 15.0
HEADER_ICON_GAP = 0.0
HEADER_ICON_OUTSET = 3.0
CARD_MENU_W = 24.0
CARD_MENU_H = 20.0
FOOTER_BTN_H = 22.0
FOOTER_GAP = 8.0
CARD_GAP = 8.0
CARD_PAD = 11.0
CARD_RADIUS = 10.0
TITLE_H = 18.0
SUBTITLE_H = 14.0
ROW_H = 22.0
BAR_H = 6.0
BAR_MAX_W = 80.0
LABEL_W = 44.0
PCT_W = 48.0
COUNT_W = 60.0
COL_GAP = 8.0
TAB_H = 40.0
TAB_GAP = 6.0
INFO_LINE_H = 16.0
LOGIN_BRAND_SIZE = 56.0
LOGIN_BRAND_SPACE = 68.0


def _card_height(card) -> float:
    n = len(card.get("windows") or [])
    if card.get("note"):
        n += 1
    n = max(n, 1)
    sub = SUBTITLE_H if card.get("subtitle") else 0.0
    return CARD_PAD * 2 + TITLE_H + sub + 6 + n * ROW_H


def _hex(color: str, alpha: float = 1.0):
    h = color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha)


# Dynamic NSColor providers are ObjC blocks over Python callables; keep them
# rooted so the GC cannot collect a provider the catalog still calls.
_DYNAMIC_PROVIDERS: list = []
_PALETTE = None
_BRAND_IMAGE = None


def _dynamic(light_hex, dark_hex, light_alpha=1.0, dark_alpha=1.0, *, name=None):
    def provider(appearance):
        match = appearance.bestMatchFromAppearancesWithNames_(
            [NSAppearanceNameDarkAqua, NSAppearanceNameAqua]
        )
        if match == NSAppearanceNameDarkAqua:
            return _hex(dark_hex, dark_alpha)
        return _hex(light_hex, light_alpha)

    _DYNAMIC_PROVIDERS.append(provider)
    return NSColor.colorWithName_dynamicProvider_(name, provider)


def _colors() -> dict:
    """Light/dark tokens that resolve against the drawing appearance."""
    global _PALETTE
    if _PALETTE is None:
        _PALETTE = {
            "fg": _dynamic(FOREGROUND_LIGHT, FOREGROUND, name="openswap.fg"),
            "muted": _dynamic(MUTED_LIGHT, MUTED, name="openswap.muted"),
            "accent": _dynamic(ACCENT_LIGHT, ACCENT, name="openswap.accent"),
            "card": _dynamic("#000000", "#ffffff", 0.04, 0.06, name="openswap.card"),
            "card_hover": _dynamic(
                "#000000", "#ffffff", 0.07, 0.10, name="openswap.cardHover"
            ),
            "card_active": _dynamic(
                "#000000", "#ffffff", 0.06, 0.09, name="openswap.cardActive"
            ),
            "ok": _dynamic(SEV_OK_LIGHT, SEV_OK, name="openswap.ok"),
            "warn": _dynamic(SEV_WARN_LIGHT, SEV_WARN, name="openswap.warn"),
            "crit": _dynamic(SEV_CRIT_LIGHT, SEV_CRIT, name="openswap.crit"),
            "track": _dynamic(TRACK_LIGHT, TRACK, name="openswap.track"),
            "hairline": _dynamic(
                "#000000", "#ffffff", 0.08, 0.08, name="openswap.hairline"
            ),
        }
    return _PALETTE


def _brand_image():
    """Shared template image; callers must copy before changing its size."""
    global _BRAND_IMAGE
    if _BRAND_IMAGE is None:
        path = Path(__file__).with_name("assets") / "opensoft-symbol-64.png"
        _BRAND_IMAGE = NSImage.alloc().initWithContentsOfFile_(str(path))
        if _BRAND_IMAGE is not None:
            _BRAND_IMAGE.setTemplate_(True)
    return _BRAND_IMAGE


def _brand_half_path(bounds, center_y: float, *, right: bool):
    side = min(bounds.size.width, bounds.size.height)
    scale = side / 32.0
    origin_x = (bounds.size.width - side) / 2.0
    origin_y = (bounds.size.height - side) / 2.0

    def point(x, y):
        return (origin_x + x * scale, origin_y + y * scale)

    radius = 8.0
    control = radius * 0.5522847498
    direction = 1.0 if right else -1.0
    path = NSBezierPath.bezierPath()
    path.moveToPoint_(point(16.0, center_y - radius))
    path.curveToPoint_controlPoint1_controlPoint2_(
        point(16.0 + direction * radius, center_y),
        point(16.0 + direction * control, center_y - radius),
        point(16.0 + direction * radius, center_y - control),
    )
    path.curveToPoint_controlPoint1_controlPoint2_(
        point(16.0, center_y + radius),
        point(16.0 + direction * radius, center_y + control),
        point(16.0 + direction * control, center_y + radius),
    )
    path.setLineWidth_(4.0 * scale)
    return path


_SWAP_FRAME_COUNT = round(SWAP_MOTION_DURATION * 60)


@lru_cache(maxsize=_SWAP_FRAME_COUNT + 1)
def _swap_icon_frame(frame: int):
    fraction = frame / _SWAP_FRAME_COUNT
    scale_x = swap_motion_width(fraction)
    separation = swap_motion_separation(fraction)

    def draw(bounds):
        NSGraphicsContext.saveGraphicsState()
        try:
            transform = NSAffineTransform.transform()
            transform.translateXBy_yBy_(bounds.size.width / 2, bounds.size.height / 2)
            transform.scaleXBy_yBy_(scale_x, 1.0)
            transform.translateXBy_yBy_(-bounds.size.width / 2, -bounds.size.height / 2)
            transform.concat()
            left_y, right_y = brand_mark_centers(separation)
            NSColor.blackColor().setStroke()
            _brand_half_path(bounds, left_y, right=False).stroke()
            _brand_half_path(bounds, right_y, right=True).stroke()
        finally:
            NSGraphicsContext.restoreGraphicsState()
        return True

    icon = NSImage.imageWithSize_flipped_drawingHandler_((16, 16), True, draw)
    icon.setTemplate_(True)
    return icon


class StatusIconAnimator:
    """Main-thread, one-shot feedback that preserves the native status button."""

    def __init__(self, nsstatusitem):
        self._button = nsstatusitem.button()
        self._timer = None
        self._target = _Trampoline.alloc().initWithCallback_(self._tick)
        self._image = None
        self._resting_image = None

    def play(self):
        if self._button is None:
            return
        if NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion():
            self.stop()
            return
        # Coalesce switches drained together; never stack timers or snap back
        # to the first frame while a flip is already visible.
        if self._timer is not None or self._button.image() is None:
            return
        self._resting_image = self._button.image()
        self._started_at = time.monotonic()
        self._timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0 / 60.0, self._target, "act:", None, True
        )
        # Continue animating while the user is tracking the overflow menu.
        NSRunLoop.mainRunLoop().addTimer_forMode_(self._timer, NSRunLoopCommonModes)

    def _tick(self, _timer):
        fraction = (time.monotonic() - self._started_at) / SWAP_MOTION_DURATION
        if fraction >= 1.0 or NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion():
            self.stop()
            return
        self._image = _swap_icon_frame(round(max(0.0, fraction) * _SWAP_FRAME_COUNT))
        self._button.setImage_(self._image)

    def reapply(self):
        """Keep a title refresh from replacing an animation frame with the logo."""
        if self._timer is not None:
            self._resting_image = self._button.image()
            if self._image is not None:
                self._button.setImage_(self._image)

    def stop(self):
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None
            self._button.setImage_(self._resting_image)
        self._image = None
        self._resting_image = None


def _brand_mark(frame, tint):
    """OpenSoft monogram from the packaged brand asset, tinted like text."""
    brand = _brand_image()
    if brand is None:
        return None
    view = NSImageView.alloc().initWithFrame_(frame)
    view.setImage_(brand)
    view.setImageScaling_(NSImageScaleProportionallyUpOrDown)
    try:
        view.setContentTintColor_(tint)
    except Exception:
        pass
    return view


def _system_popover_appearance():
    """Named Aqua/DarkAqua for the popover, matching System Settings."""
    try:
        app_name = NSApplication.sharedApplication().effectiveAppearance().name()
    except Exception:
        app_name = None
    try:
        style = NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle")
    except Exception:
        style = None
    theme = resolve_popover_theme(
        app_appearance_name=app_name, interface_style=style
    )
    key = NSAppearanceNameDarkAqua if theme == "dark" else NSAppearanceNameAqua
    return NSAppearance.appearanceNamed_(key)


def _sev(pct: float, pal: dict):
    if pct >= CRIT_PCT:
        return pal["crit"]
    if pct >= WARN_PCT:
        return pal["warn"]
    return pal["ok"]


def _button_width(title, font) -> float:
    """Width a rounded small button needs to show ``title`` untruncated."""
    btn = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 0, SETTINGS_BTN_H))
    btn.setTitle_(title)
    btn.setBezelStyle_(1)
    btn.setControlSize_(1)
    btn.setFont_(font)
    btn.sizeToFit()
    return btn.frame().size.width


def _measure_text(text, font) -> float:
    return (
        NSAttributedString.alloc()
        .initWithString_attributes_(text or "", {NSFontAttributeName: font})
        .size()
        .width
    )


def _label(text, font, color, frame, align="left"):
    field = NSTextField.alloc().initWithFrame_(frame)
    field.setStringValue_(text or "")
    field.setBezeled_(False)
    field.setBordered_(False)
    field.setDrawsBackground_(False)
    field.setEditable_(False)
    field.setSelectable_(False)
    field.setFont_(font)
    field.setTextColor_(color)
    field.setLineBreakMode_(NSLineBreakByTruncatingTail)
    if align == "right":
        field.setAlignment_(2)  # NSTextAlignmentRight
    elif align == "center":
        field.setAlignment_(1)
    return field


def _wrap(label):
    cell = label.cell()
    cell.setUsesSingleLineMode_(False)
    cell.setScrollable_(False)
    cell.setWraps_(True)
    cell.setLineBreakMode_(NSLineBreakByWordWrapping)


def _wrapped_label(text, font, color, x, y, width):
    """A wrapping label sized to its text; returns (label, height)."""
    label = _label(text, font, color, NSMakeRect(x, y, width, 10000))
    _wrap(label)
    height = float(int(label.cell().cellSizeForBounds_(NSMakeRect(0, 0, width, 10000)).height + 1))
    label.setFrame_(NSMakeRect(x, y, width, height))
    return label, height


class _PopupButton(NSPopUpButton):
    """Time popup whose menu keeps the popover from auto-closing."""

    def initWithPanel_frame_(self, panel, frame):
        self = objc.super(_PopupButton, self).initWithFrame_pullsDown_(frame, False)
        if self is None:
            return None
        self._panel = panel
        return self

    def mouseDown_(self, event):
        panel = getattr(self, "_panel", None)
        if panel is not None:
            panel._hold_overflow(True)
        try:
            objc.super(_PopupButton, self).mouseDown_(event)
        finally:
            if panel is not None:
                panel._hold_overflow(False)


class _Trampoline(NSObject):
    """ObjC target that forwards ``act:`` to a Python callable."""

    def initWithCallback_(self, callback):
        self = objc.super(_Trampoline, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def act_(self, sender):
        cb = getattr(self, "_callback", None)
        if cb:
            cb(sender)


def observe_show_requests(name: str, callback):
    """Call ``callback()`` on the main thread whenever another copy posts the
    distributed notification ``name``. Keep the returned observer alive."""
    observer = _Trampoline.alloc().initWithCallback_(lambda _note: callback())
    # DeliverImmediately: an accessory app is never active, and AppKit would
    # otherwise hold the request until it was.
    NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_suspensionBehavior_(
        observer, "act:", name, None, NSNotificationSuspensionBehaviorDeliverImmediately
    )
    return observer


def handle_reopen(delegate_class, callback) -> None:
    """Give rumps' app delegate ``applicationShouldHandleReopen:hasVisibleWindows:``.

    LaunchServices sends a running app a reopen event when it is opened again
    from Finder, Spotlight or ``open -a``. rumps' delegate does not handle it,
    so nothing visible happened. Added before ``App.run`` sets the delegate,
    because NSApplication reads which methods its delegate has at that point.
    """

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
        callback()
        return False  # handled: no default window to restore

    objc.classAddMethods(delegate_class, [objc.selector(
        applicationShouldHandleReopen_hasVisibleWindows_,
        selector=b"applicationShouldHandleReopen:hasVisibleWindows:",
        signature=b"Z@:@Z",
    )])


class _TokenField(NSTextField):
    """Text field that takes Cmd+A/C/X/V/Z in the accessory app's popover."""

    def performKeyEquivalent_(self, event):
        if forward_edit_shortcut(event, self):
            return True
        return objc.super(_TokenField, self).performKeyEquivalent_(event)


class _SecureTokenField(NSSecureTextField):
    """Secure variant of ``_TokenField``."""

    def performKeyEquivalent_(self, event):
        if forward_edit_shortcut(event, self):
            return True
        return objc.super(_SecureTokenField, self).performKeyEquivalent_(event)


class _TextWatcher(NSObject):
    """NSTextField delegate that forwards edits to a Python callable."""

    def initWithCallback_(self, callback):
        self = objc.super(_TextWatcher, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def controlTextDidChange_(self, _notification):
        self._callback()

    def control_textView_doCommandBySelector_(self, _control, _text_view, selector):
        cancel = getattr(self, "_cancel", None)
        if selector != "cancelOperation:" or cancel is None:
            return False
        cancel()
        return True


class _AppearanceObserver(NSObject):
    """KVO + distributed-notification shim so the popover tracks Dark Mode."""

    def initWithCallback_(self, callback):
        self = objc.super(_AppearanceObserver, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def observeValueForKeyPath_ofObject_change_context_(self, keyPath, obj, change, context):
        cb = getattr(self, "_callback", None)
        if cb:
            cb()

    def themeChanged_(self, _note):
        cb = getattr(self, "_callback", None)
        if cb:
            cb()


class _FillView(NSView):
    """1px hairline (or other strip) that re-resolves its fill on appearance changes."""

    def initWithColor_(self, color):
        self = objc.super(_FillView, self).initWithFrame_(NSMakeRect(0, 0, 1, 1))
        if self is None:
            return None
        self._fill = color
        return self

    def isFlipped(self):
        return True

    def viewDidChangeEffectiveAppearance(self):
        objc.super(_FillView, self).viewDidChangeEffectiveAppearance()
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        self._fill.setFill()
        NSBezierPath.bezierPathWithRect_(self.bounds()).fill()


class _BrandMotionView(NSView):
    """One-shot native rendering of the OpenSoft ring-to-mark motion."""

    def initWithFrame_tint_elapsed_(self, frame, tint, elapsed):
        self = objc.super(_BrandMotionView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._tint = tint
        self._elapsed = max(0.0, float(elapsed))
        self._started_at = None
        self._timer = None
        fraction = min(self._elapsed / BRAND_MOTION_DURATION, 1.0)
        self._progress = brand_motion_progress(fraction)
        try:
            self.setAccessibilityElement_(False)
        except Exception:
            pass
        return self

    def isFlipped(self):
        return True

    def _reduce_motion(self) -> bool:
        try:
            return bool(
                NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion()
            )
        except Exception:
            return False

    def _stop_timer(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.invalidate()

    def viewDidMoveToWindow(self):
        objc.super(_BrandMotionView, self).viewDidMoveToWindow()
        if self.window() is None:
            self._stop_timer()
            return
        if self._reduce_motion() or self._elapsed >= BRAND_MOTION_DURATION:
            self._progress = 1.0
            self.setNeedsDisplay_(True)
            return
        if self._timer is None:
            self._started_at = time.monotonic() - self._elapsed
            self._timer = (
                NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                    1.0 / 60.0, self, "tick:", None, True
                )
            )

    def tick_(self, _timer):
        elapsed = time.monotonic() - self._started_at
        fraction = min(elapsed / BRAND_MOTION_DURATION, 1.0)
        self._progress = brand_motion_progress(fraction)
        if fraction >= 1.0:
            self._progress = 1.0
            self._stop_timer()
        self.setNeedsDisplay_(True)

    def viewDidChangeEffectiveAppearance(self):
        objc.super(_BrandMotionView, self).viewDidChangeEffectiveAppearance()
        self.setNeedsDisplay_(True)

    def _half_path(self, center_y: float, *, right: bool):
        return _brand_half_path(self.bounds(), center_y, right=right)

    def drawRect_(self, _rect):
        left_y, right_y = brand_mark_centers(self._progress)
        self._tint.setStroke()
        self._half_path(left_y, right=False).stroke()
        self._half_path(right_y, right=True).stroke()


class _BarView(NSView):
    def initWithPct_threshold_stale_(self, pct, threshold, stale):
        self = objc.super(_BarView, self).initWithFrame_(NSMakeRect(0, 0, 100, BAR_H))
        if self is None:
            return None
        self.pct = max(0.0, min(float(pct), 100.0))
        self.threshold = threshold
        self.stale = bool(stale)
        return self

    def isFlipped(self):
        return True

    def viewDidChangeEffectiveAppearance(self):
        objc.super(_BarView, self).viewDidChangeEffectiveAppearance()
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        pal = _colors()
        bounds = self.bounds()
        radius = bounds.size.height / 2.0
        track = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            bounds, radius, radius
        )
        pal["track"].setFill()
        track.fill()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            bounds, radius, radius
        ).addClip()
        if self.pct > 0:
            width = max(bounds.size.height, bounds.size.width * self.pct / 100.0)
            fill_rect = NSMakeRect(0, 0, width, bounds.size.height)
            fill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                fill_rect, radius, radius
            )
            if self.stale:
                pal["muted"].colorWithAlphaComponent_(0.45).setFill()
            else:
                _sev(self.pct, pal).setFill()
            fill.fill()
        if self.threshold and not self.stale:
            x = bounds.size.width * max(0.0, min(float(self.threshold), 100.0)) / 100.0
            pal["warn"].colorWithAlphaComponent_(0.7).setFill()
            NSBezierPath.bezierPathWithRect_(
                NSMakeRect(x - 0.5, 0, 1.0, bounds.size.height)
            ).fill()


class _CardView(NSView):
    def initWithCard_onSwitch_(self, card, on_switch):
        self = objc.super(_CardView, self).initWithFrame_(NSMakeRect(0, 0, 100, 40))
        if self is None:
            return None
        self.card = card
        self.on_switch = on_switch
        self._hover = False
        self.menu_button = None
        return self

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, _event):
        # Accessory popover is often not key; without this the first click
        # focuses the window and the second click actually switches.
        return True

    def acceptsFirstResponder(self):
        return True

    def canBecomeKeyView(self):
        return True

    def viewDidChangeEffectiveAppearance(self):
        objc.super(_CardView, self).viewDidChangeEffectiveAppearance()
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        pal = _colors()
        if self._hover:
            color = pal["card_hover"]
        elif self.card.get("active") or self.card.get("action_required"):
            color = pal["card_active"]
        else:
            color = pal["card"]
        bounds = self.bounds()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            bounds, CARD_RADIUS, CARD_RADIUS
        )
        color.setFill()
        path.fill()
        if self.card.get("active") or self.card.get("action_required"):
            NSGraphicsContext.saveGraphicsState()
            path.addClip()
            stripe = pal["warn"] if self.card.get("action_required") else pal["accent"]
            stripe.setFill()
            NSBezierPath.bezierPathWithRect_(
                NSMakeRect(0, 0, 3, bounds.size.height)
            ).fill()
            NSGraphicsContext.restoreGraphicsState()

    def updateTrackingAreas(self):
        areas = list(self.trackingAreas() or [])
        for area in areas:
            self.removeTrackingArea_(area)
        options = NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways | NSTrackingInVisibleRect
        area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), options, self, None
        )
        self.addTrackingArea_(area)
        objc.super(_CardView, self).updateTrackingAreas()

    def mouseEntered_(self, _event):
        self._hover = True
        self.setNeedsDisplay_(True)

    def mouseExited_(self, _event):
        self._hover = False
        self.setNeedsDisplay_(True)

    def hitTest_(self, point):
        # Labels sit on top of the card; route every hit to the card so a
        # click anywhere on the row switches. The ··· button is the one
        # exception: it opens the account menu instead of switching.
        hit = objc.super(_CardView, self).hitTest_(point)
        if hit is None:
            return None
        menu_button = getattr(self, "menu_button", None)
        if menu_button is not None and (hit is menu_button or hit.isDescendantOf_(menu_button)):
            return hit
        return self

    def mouseUp_(self, event):
        if event.clickCount() > 1:
            return
        loc = self.convertPoint_fromView_(event.locationInWindow(), None)
        if not NSPointInRect(loc, self.bounds()):
            return
        self._activate_card()

    def keyDown_(self, event):
        chars = str(event.characters() or "")
        if chars in ("\r", "\n", " "):
            self._activate_card()
            return
        objc.super(_CardView, self).keyDown_(event)

    def isAccessibilityElement(self):
        return True

    def accessibilityRole(self):
        return "AXButton"

    def accessibilityLabel(self):
        return str(self.card.get("title") or "Account")

    def accessibilityPerformPress(self):
        self._activate_card()
        return True

    def _activate_card(self):
        if (
            self.on_switch
            and not self.card.get("disabled")
            and not self.card.get("activation_disabled")
        ):
            self.on_switch(self.card["num"])


class _FlippedView(NSView):
    """Holds a scrolling card list, top-down like the rest of the panel."""

    def isFlipped(self):
        return True


def _overlay_scroll(root, frame, width, height):
    """A transparent overlay-scroller list inside ``root``: ``(scroll, document view)``."""
    scroll = NSScrollView.alloc().initWithFrame_(frame)
    scroll.setDrawsBackground_(False)
    scroll.setHasVerticalScroller_(True)
    scroll.setAutohidesScrollers_(True)
    scroll.setScrollerStyle_(NSScrollerStyleOverlay)
    content = _FlippedView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
    scroll.setDocumentView_(content)
    root.addSubview_(scroll)
    return scroll, content


class _ProfileGroupView(_FlippedView):
    def drawRect_(self, _rect):
        pal = _colors()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(self.bounds(), 8, 8)
        pal["card"].setFill()
        path.fill()


class _RootView(NSVisualEffectView):
    """Flipped popover chrome; reports pointer enter/leave for auto-close."""

    def initWithHover_(self, hover):
        self = objc.super(_RootView, self).initWithFrame_(NSMakeRect(0, 0, 1, 1))
        if self is None:
            return None
        self._hover = hover
        return self

    def isFlipped(self):
        return True

    def updateTrackingAreas(self):
        for area in list(self.trackingAreas() or []):
            self.removeTrackingArea_(area)
        options = NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways
        area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), options, self, None
        )
        self.addTrackingArea_(area)
        objc.super(_RootView, self).updateTrackingAreas()

    def mouseEntered_(self, _event):
        cb = getattr(self, "_hover", None)
        if cb:
            cb(True)

    def mouseExited_(self, _event):
        cb = getattr(self, "_hover", None)
        if cb:
            cb(False)

    def cancelOperation_(self, sender):
        cb = getattr(self, "_cancel", None)
        if cb:
            cb()
            return
        nxt = self.nextResponder()
        if nxt is not None:
            nxt.tryToPerform_with_("cancelOperation:", sender)


class _PanelController(NSViewController):
    pass


class MenuBarPanel:
    """Status-item click target: transient popover with account usage bars."""

    def __init__(
        self,
        *,
        on_switch,
        on_rotate,
        on_best,
        on_toggle_auto,
        on_more,
        auto_enabled,
        snapshot,
        threshold,
        on_toggle_chatgpt_auto=None,
        on_review_chatgpt_switch=None,
        chatgpt_switch_pending=None,
        on_setting=None,
        settings=None,
        strategy=None,
        has_codex=None,
        codex_enabled=None,
        desktop_status=None,
        chatgpt_capability=None,
        on_chatgpt_view_active=None,
        account_state=None,
        on_empty_action=None,
        login_state=None,
        on_login_action=None,
        on_add_token=None,
        worker_enabled=None,
        worker_paused=None,
        worker_status=None,
        on_worker_view_active=None,
        worker_paired=None,
        login_item=None,
        on_add_claude=None,
        claude_desktop_state=None,
        on_claude_desktop_check=None,
        on_claude_desktop_action=None,
        on_card_menu=None,
        on_toggle_codex_auto=None,
        status_line=None,
        bundled_widget=None,
        reset_events=None,
        missing_organizations=None,
        on_organization_suggestion=None,
    ):
        self._on_switch = on_switch
        self._missing_organizations = missing_organizations or (lambda: [])
        self._on_organization_suggestion = on_organization_suggestion
        self._on_card_menu = on_card_menu
        self._on_toggle_codex_auto = on_toggle_codex_auto
        self._on_rotate = on_rotate
        self._on_best = on_best
        self._on_add_claude = on_add_claude
        self._claude_desktop_state = claude_desktop_state or (lambda: {})
        self._on_claude_desktop_check = on_claude_desktop_check
        self._on_claude_desktop_action = on_claude_desktop_action
        self._on_toggle_auto = on_toggle_auto
        self._on_toggle_chatgpt_auto = on_toggle_chatgpt_auto
        self._on_review_chatgpt_switch = on_review_chatgpt_switch
        self._chatgpt_switch_pending = chatgpt_switch_pending or (lambda: False)
        self._on_more = on_more
        self._on_setting = on_setting
        self._auto_enabled = auto_enabled
        self._snapshot = snapshot
        self._threshold = threshold
        self._settings = settings
        self._strategy = strategy
        self._has_codex = has_codex
        self._codex_enabled = codex_enabled
        self._desktop_status = desktop_status or (lambda: "Switching reopens ChatGPT")
        self._chatgpt_capability = chatgpt_capability
        self._on_chatgpt_view_active = on_chatgpt_view_active
        self._account_state = account_state or (lambda _provider: "ready")
        self._on_empty_action = on_empty_action
        self._login_state = login_state or (lambda: {"stage": "idle"})
        self._on_login_action = on_login_action
        self._on_add_token = on_add_token
        self._token_error = ""
        self._token_watcher = None
        self._token_fields = ()
        self._token_refresh = None
        self._token_notice = ""
        self._worker_enabled = worker_enabled or (lambda: False)
        self._worker_paused = worker_paused or (lambda: False)
        self._worker_status = worker_status or (lambda: {})
        self._worker_paired = worker_paired or (lambda: False)
        self._login_item = login_item
        self._status_line = status_line or (lambda: "off")  # "on" | "other" | "off"
        self._bundled_widget = bundled_widget or (lambda: False)
        self._reset_events = reset_events or (lambda: None)
        self._on_worker_view_active = on_worker_view_active
        self._login_alias = ""
        self._login_alias_field = None
        self._login_brand_started_at = None
        # Deliberately kept outside close()/reload(): users can inspect a
        # second provider without losing their place when the popover closes.
        self._selected_provider = "claude"
        self._settings_section = SETTINGS_SECTION_GENERAL
        self._desktop_settings_app = "claude"
        self._settings_disclosures = set()
        self._settings_scroll = None
        self._settings_scroll_key = None
        self._profiles_scroll = None
        self._page = MAIN_PAGE
        self._item = None
        self._popover = None
        self._controller = None
        self._card_scroll = None
        self._card_scroll_provider = None
        self._reloads = 0
        self._tramps: list = []
        self._toggle_tramp = None
        self._appearance_obs = None
        self._close_timer = None
        self._close_tramp = None
        self._click_monitor = None
        self._click_handler = None
        self._menu_open = False

    def attach(self, nsstatusitem) -> None:
        self._item = nsstatusitem
        nsstatusitem.setMenu_(None)
        button = nsstatusitem.button()
        if button is None:
            return
        self._toggle_tramp = _Trampoline.alloc().initWithCallback_(self.toggle)
        button.setTarget_(self._toggle_tramp)
        button.setAction_("act:")
        self._popover = NSPopover.alloc().init()
        # ApplicationDefined: Transient closes the popover when More opens an
        # NSMenu (the extra is an accessory app and never becomes key).
        self._popover.setBehavior_(NSPopoverBehaviorApplicationDefined)
        self._popover.setAnimates_(True)
        self._sync_popover_appearance()
        self._watch_appearance()

    def _watch_appearance(self) -> None:
        if self._appearance_obs is not None:
            return
        obs = _AppearanceObserver.alloc().initWithCallback_(self._on_system_appearance)
        self._appearance_obs = obs
        try:
            NSApp.addObserver_forKeyPath_options_context_(
                obs, "effectiveAppearance", 1, None
            )
        except Exception:
            pass
        try:
            NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                obs,
                "themeChanged:",
                "AppleInterfaceThemeChangedNotification",
                None,
            )
        except Exception:
            pass

    def _sync_popover_appearance(self) -> None:
        if self._popover is None:
            return
        try:
            self._popover.setAppearance_(_system_popover_appearance())
        except Exception:
            pass

    def _on_system_appearance(self) -> None:
        self._sync_popover_appearance()
        if self.is_shown() and self._page != TOKEN_PAGE:
            self.reload()

    def is_shown(self) -> bool:
        return bool(self._popover is not None and self._popover.isShown())

    def popover_window(self):
        """The popover's window while shown, else None."""
        if not self.is_shown():
            return None
        try:
            return self._popover.contentViewController().view().window()
        except AttributeError:  # no controller or view yet
            return None

    def close(self) -> None:
        self._page = MAIN_PAGE
        self._token_notice = ""
        self._release_token_field()
        self._clear_dismiss_watchers()
        if self._popover is not None and self._popover.isShown():
            self._popover.performClose_(None)

    def toggle(self, _sender=None) -> None:
        if self._popover is None or self._item is None:
            return
        if self._popover.isShown():
            self.close()
            return
        self._sync_popover_appearance()
        self.reload()
        self._refresh_active_provider()
        button = self._item.button()
        if button is None:
            return
        self._popover.showRelativeToRect_ofView_preferredEdge_(
            button.bounds(), button, NSRectEdgeMinY
        )
        self._focus_token_field()
        self._arm_auto_close()

    def reload(self) -> None:
        if self._popover is None:
            return
        self._reloads += 1
        scroll_key = self._settings_scroll_key
        view = self._build()
        controller = _PanelController.alloc().init()
        controller.setView_(view)
        self._controller = controller
        self._popover.setContentSize_(view.frame().size)
        self._popover.setContentViewController_(controller)
        if self._popover.isShown():
            if self._settings_scroll is not None and self._settings_scroll_key != scroll_key:
                # Overlay scrollers stay hidden until used: show that this Settings tab goes on below.
                self._settings_scroll.flashScrollers()
            self._focus_token_field()
            self._arm_auto_close()

    def _focus_token_field(self) -> None:
        if self._page == TOKEN_PAGE and self._token_fields:
            field = self._token_fields[0]
            if field.window() is not None:
                field.window().makeFirstResponder_(field)

    def _cancel_close_timer(self) -> None:
        timer = self._close_timer
        self._close_timer = None
        if timer is not None:
            try:
                timer.invalidate()
            except Exception:
                pass

    def _reset_close_timer(self) -> None:
        self._cancel_close_timer()
        if not self.is_shown() or self._page == TOKEN_PAGE:
            return
        if self._close_tramp is None:
            self._close_tramp = _Trampoline.alloc().initWithCallback_(
                lambda *_a: self.close()
            )
        self._close_timer = (
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                POPOVER_AUTO_CLOSE_S, self._close_tramp, "act:", None, False
            )
        )

    def _mouse_in_popover(self) -> bool:
        try:
            vc = self._popover.contentViewController() if self._popover else None
            view = vc.view() if vc is not None else None
            win = view.window() if view is not None else None
            if win is None:
                return False
            return bool(NSPointInRect(NSEvent.mouseLocation(), win.frame()))
        except Exception:
            return False

    def _status_item_screen_rect(self):
        try:
            button = self._item.button() if self._item is not None else None
            if button is None:
                return None
            bwin = button.window()
            if bwin is None:
                return None
            return bwin.convertRectToScreen_(
                button.convertRect_toView_(button.bounds(), None)
            )
        except Exception:
            return None

    def _available_panel_height(self) -> float | None:
        button = self._item.button() if self._item is not None else None
        window = button.window() if button is not None else None
        screen = window.screen() if window is not None else None
        if screen is None:
            return None
        return screen.visibleFrame().size.height - PANEL_SCREEN_MARGIN

    def _take_card_list_offset(self, provider: str) -> float:
        """Where the open popover's card list was scrolled, to keep it there."""
        scroll, self._card_scroll = self._card_scroll, None
        return kept_card_list_offset(
            scroll.contentView().bounds().origin.y if scroll is not None else None,
            same_provider=provider == self._card_scroll_provider,
            shown=self.is_shown(),
        )

    def _pointer_over_status_item(self) -> bool:
        rect = self._status_item_screen_rect()
        if rect is None:
            return False
        try:
            return bool(NSPointInRect(NSEvent.mouseLocation(), rect))
        except Exception:
            return False

    def _pointer_over_ui(self) -> bool:
        return self._mouse_in_popover() or self._pointer_over_status_item()

    def _on_hover(self, inside: bool) -> None:
        if self._menu_open:
            return
        if inside or self._pointer_over_status_item():
            self._cancel_close_timer()
        else:
            self._reset_close_timer()

    def _on_global_click(self, event) -> None:
        # Getting a credential requires another app. Keep this form and its
        # draft open until Back, Escape, or the status item explicitly closes it.
        if not self.is_shown() or self._menu_open or self._page == TOKEN_PAGE:
            return
        try:
            pt = event.locationInWindow()
            vc = self._popover.contentViewController()
            view = vc.view() if vc is not None else None
            win = view.window() if view is not None else None
            if win is not None and NSPointInRect(pt, win.frame()):
                return
            rect = self._status_item_screen_rect()
            if rect is not None and NSPointInRect(pt, rect):
                return
        except Exception:
            pass
        self.close()

    def _ensure_dismiss_watchers(self) -> None:
        if self._click_monitor is not None:
            return
        self._click_handler = self._on_global_click
        try:
            self._click_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskLeftMouseDown, self._click_handler
            )
        except Exception:
            self._click_monitor = None
            self._click_handler = None

    def _clear_dismiss_watchers(self) -> None:
        self._cancel_close_timer()
        monitor = self._click_monitor
        self._click_monitor = None
        self._click_handler = None
        if monitor is not None:
            try:
                NSEvent.removeMonitor_(monitor)
            except Exception:
                pass

    def _arm_auto_close(self) -> None:
        self._ensure_dismiss_watchers()
        # Open from the extra leaves the pointer on the status item, not in the
        # popover. Do not start a leave timer until mouseExited actually fires.
        if self._menu_open or self._pointer_over_ui():
            self._cancel_close_timer()

    def _hold_overflow(self, holding: bool) -> None:
        """Pause leave-delay close while an NSMenu (More, time popup) is up."""
        self._menu_open = bool(holding)
        if holding:
            self._cancel_close_timer()
            return
        if self.is_shown():
            if self._pointer_over_ui():
                self._cancel_close_timer()
            else:
                self._reset_close_timer()

    def _more(self, sender):
        self._hold_overflow(True)
        try:
            self._on_more(sender)
        finally:
            self._hold_overflow(False)

    def _card_menu(self, card, sender):
        """Pop the per-account menu (Rename / Disable / Remove) under its ··· button."""
        if self._on_card_menu is None:
            return
        self._hold_overflow(True)
        try:
            self._on_card_menu(card, sender)
        finally:
            self._hold_overflow(False)

    def _select_provider(self, provider: str) -> None:
        settings = self._settings() if callable(self._settings) else MenuBarSettings()
        if provider not in provider_tabs(settings):
            return
        if provider != self._selected_provider:
            # A new tab starts at the top, also when the previous page did not
            # rebuild the list whose scroll position is kept.
            self._card_scroll = self._profiles_scroll = None
        self._selected_provider = provider
        self._reload_after(self._refresh_active_provider)

    def _reload_after(self, action) -> None:
        """Reload the shown popover once; ``action`` may already have reloaded it through the controller."""
        reloads = self._reloads
        action()
        if self.is_shown() and self._reloads == reloads:
            self.reload()

    def _refresh_active_provider(self):
        if self._selected_provider == "chatgpt" and self._on_chatgpt_view_active is not None:
            self._on_chatgpt_view_active()
        elif self._selected_provider == "claude_desktop":
            settings = self._settings() if callable(self._settings) else MenuBarSettings()
            if settings.desktop_features_enabled and self._on_claude_desktop_check is not None:
                self._on_claude_desktop_check()

    def show_login(self) -> None:
        """Open the ChatGPT onboarding surface in the current popover."""
        self._selected_provider = "chatgpt"
        self._page = MAIN_PAGE
        self.reload()

    def show_token_page(self) -> None:
        """Open the Add-from-token page in the current popover."""
        self._selected_provider = "claude"
        self._token_error = ""
        self._token_notice = ""
        self._page = TOKEN_PAGE
        self.reload()

    def _show_claude_desktop_settings(self, _sender=None):
        if not self._settings().desktop_features_enabled:
            return
        self._desktop_settings_app = "claude"
        self._page = SETTINGS_PAGE
        self._select_settings_section(SETTINGS_SECTION_DESKTOP)

    def _desktop_profile_action(self, action, identifier=None):
        if self._on_claude_desktop_action is None or not self._settings().desktop_features_enabled:
            return
        self._hold_overflow(True)
        try:
            self._on_claude_desktop_action(action, identifier)
        finally:
            self._hold_overflow(False)
            if self.is_shown():
                self.reload()

    def _desktop_profile_menu(self, identifier, actions, sender):
        if not self._settings().desktop_features_enabled:
            return
        menu = NSMenu.alloc().initWithTitle_("Profile actions")
        menu.setAutoenablesItems_(False)
        selected = []
        # Dispatch after the native menu closes so dialogs and reloads cannot
        # replace its anchor or deallocate callbacks during menu tracking.
        tramps = []
        for title, action in actions:
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "act:", "")
            tramp = _Trampoline.alloc().initWithCallback_(lambda _, a=action: selected.append(a))
            tramps.append(tramp)
            item.setTarget_(tramp)
            menu.addItem_(item)
        self._hold_overflow(True)
        try:
            menu.popUpMenuPositioningItem_atLocation_inView_(None, (0, sender.bounds().size.height), sender)
        finally:
            self._hold_overflow(False)
        if selected:
            self._desktop_profile_action(selected[0], identifier)
        elif self.is_shown():
            self.reload()

    def _organization_suggestions_menu(self, missing, sender):
        menu = NSMenu.alloc().initWithTitle_("Organizations not added")
        menu.setAutoenablesItems_(False)
        selected = []
        # Dispatch after the native menu closes, as the profile menu does.
        tramps = []
        for row in missing_organizations_menu(missing):
            if row is None:
                menu.addItem_(NSMenuItem.separatorItem())
                continue
            title, action, key = row
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "act:", "")
            tramp = _Trampoline.alloc().initWithCallback_(lambda _, a=action, k=key: selected.append((a, k)))
            tramps.append(tramp)
            item.setTarget_(tramp)
            menu.addItem_(item)
        self._hold_overflow(True)
        try:
            menu.popUpMenuPositioningItem_atLocation_inView_(None, (0, sender.bounds().size.height), sender)
        finally:
            self._hold_overflow(False)
        if selected:
            action, key = selected[0]
            self._hold_overflow(True)
            try:
                self._on_organization_suggestion(action, next(m for m in missing if m["key"] == key))
            finally:
                self._hold_overflow(False)
        if self.is_shown():
            self.reload()

    def _login_action(self, action: str, alias: str | None = None) -> None:
        if self._on_login_action is not None:
            self._on_login_action(action, alias=alias)

    def _save_login(self, field) -> None:
        try:
            self._login_alias = field.stringValue().strip()
        except Exception:
            self._login_alias = ""
        self._login_action("save", self._login_alias or None)

    def _login_state_model(self) -> dict:
        try:
            return login_panel_state(self._login_state())
        except Exception:
            return login_panel_state({"stage": "error", "message": "Sign-in is unavailable."})

    def _login_brand_elapsed(self, stage: str) -> float:
        if stage not in {"starting", "waiting"}:
            self._login_brand_started_at = None
            return 0.0
        now = time.monotonic()
        if self._login_brand_started_at is None:
            self._login_brand_started_at = now
        return max(0.0, now - self._login_brand_started_at)

    def _empty_action(self, provider, action):
        if self._on_empty_action is not None:
            self._on_empty_action(provider, action)

    def _tramp(self, fn) -> _Trampoline:
        t = _Trampoline.alloc().initWithCallback_(fn)
        self._tramps.append(t)
        return t

    def _show_settings(self, _sender=None):
        settings = self._settings() if callable(self._settings) else MenuBarSettings()
        if self._selected_provider == "claude_desktop" and settings.desktop_features_enabled:
            self._show_claude_desktop_settings()
            return
        self._settings_section = ((SETTINGS_SECTION_DESKTOP if chatgpt_tab_desktop(settings) else SETTINGS_SECTION_AUTOMATION)
                                  if self._selected_provider == "chatgpt" else SETTINGS_SECTION_GENERAL)
        self._page = SETTINGS_PAGE
        if self._settings_section == SETTINGS_SECTION_DESKTOP:
            self._desktop_settings_app = "chatgpt"
        self.reload()

    def _show_main(self, _sender=None):
        self._page = MAIN_PAGE
        self._token_error = ""
        self._refresh_active_provider()
        self.reload()

    def _select_settings_section(self, section: str) -> None:
        settings = self._settings() if callable(self._settings) else MenuBarSettings()
        if section not in {value for value, _label in settings_sections(settings)}:
            return
        self._settings_section = section
        if section == SETTINGS_SECTION_REMOTE and self._on_worker_view_active is not None:
            self._on_worker_view_active()
        self._reload_after(self._check_desktop_settings_app if section == SETTINGS_SECTION_DESKTOP else lambda: None)

    def _emit_setting(self, row_id, value):
        if row_id in {"claude_desktop_update", "claude_desktop_cancel_update"}:
            self._desktop_profile_action("update" if row_id == "claude_desktop_update" else "cancel_update")
            return
        if row_id.endswith("_help") or row_id in {"claude_desktop_archived", "remote_tasks_details"}:
            if row_id in self._settings_disclosures:
                self._settings_disclosures.remove(row_id)
            else:
                self._settings_disclosures.add(row_id)
            self.reload()
            return
        if row_id in {"claude_desktop_add", "claude_desktop_storage_error"}:
            self._desktop_profile_action("add" if row_id == "claude_desktop_add" else "storage_error")
            return
        if row_id == "desktop_app":
            if value not in {"claude", "chatgpt"} or not self._settings().desktop_features_enabled:
                return
            self._desktop_settings_app = value
            self._reload_after(self._check_desktop_settings_app)
            return
        cb = self._on_setting
        if cb is not None:
            cb(row_id, value)

    def _check_desktop_settings_app(self):
        if self._desktop_settings_app == "claude" and self._on_claude_desktop_check is not None:
            self._on_claude_desktop_check()
        elif self._desktop_settings_app == "chatgpt" and self._on_chatgpt_view_active is not None:
            self._on_chatgpt_view_active()

    def _add_popup(self, root, options, current, frame, row_id, font):
        btn = _PopupButton.alloc().initWithPanel_frame_(self, frame)
        btn.setControlSize_(NSControlSizeSmall)
        btn.setFont_(font)
        btn.removeAllItems()
        selected = 0
        # Options are (value, label) or (value, label, {"disabled": True}).
        if any(len(option) > 2 for option in options or []):
            btn.setAutoenablesItems_(False)
        for i, option in enumerate(options or []):
            value, lab = option[0], option[1]
            btn.addItemWithTitle_(lab)
            item = btn.lastItem()
            if item is not None:
                item.setRepresentedObject_(value)
                if len(option) > 2 and (option[2] or {}).get("disabled"):
                    item.setEnabled_(False)
            if value == current:
                selected = i
        if btn.numberOfItems() > 0:
            btn.selectItemAtIndex_(selected)
        menu = btn.menu()
        if menu is not None:
            try:
                menu.setMinimumWidth_(frame.size.width)
            except Exception:
                pass
        btn.setTarget_(
            self._tramp(lambda sender, rid=row_id: self._on_popup(rid, sender))
        )
        btn.setAction_("act:")
        root.addSubview_(btn)
        return btn

    def _on_popup(self, row_id, sender):
        item = sender.selectedItem() if sender is not None else None
        value = item.representedObject() if item is not None else None
        self._emit_setting(row_id, value)

    def _add_button(self, root, title, frame, cb, font):
        btn = NSButton.alloc().initWithFrame_(frame)
        btn.setTitle_(title)
        btn.setBezelStyle_(1)  # rounded
        btn.setControlSize_(1)  # small
        btn.setFont_(font)
        btn.setTarget_(self._tramp(cb))
        btn.setAction_("act:")
        root.addSubview_(btn)
        return btn

    def _add_disclosure(self, root, row, y, width, font):
        expanded = bool(row.get("value"))
        button = self._add_button(root, ("▾ " if expanded else "▸ ") + row["label"], NSMakeRect(PAD, y + 2, width, 26),
                                  lambda _, rid=row["id"]: self._emit_setting(rid, None), font)
        button.setBordered_(False)
        button.setAlignment_(0)
        button.setAccessibilityLabel_(row["label"])
        button.setAccessibilityValue_("Expanded" if expanded else "Collapsed")
        return button

    def _add_icon_button(
        self, root, symbol, fallback, frame, cb, tooltip, *, bordered=False, point_size=None,
    ):
        """A bezel-less SF Symbol button (gear, ellipsis); text fallback pre-11.

        ``point_size`` sizes the symbol explicitly; without it the symbol takes
        the small control size's default (~12pt of ink).
        """
        btn = NSButton.alloc().initWithFrame_(frame)
        image = None
        try:
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, tooltip)
        except Exception:
            image = None
        if image is not None and point_size is not None and NSImageSymbolConfiguration is not None:
            try:
                config = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
                    point_size, NSFontWeightRegular
                )
                image = image.imageWithSymbolConfiguration_(config) or image
            except Exception:
                pass
        if image is not None:
            btn.setImage_(image)
            btn.setImagePosition_(NSImageOnly)
            btn.setTitle_("")
        else:
            btn.setTitle_(fallback)
            btn.setImagePosition_(NSNoImage)
        btn.setBezelStyle_(1)
        btn.setBordered_(bordered)
        btn.setControlSize_(1)
        btn.setToolTip_(tooltip)
        try:
            btn.setContentTintColor_(_colors()["muted"])
        except Exception:
            pass
        btn.setAccessibilityLabel_(tooltip)
        btn.setTarget_(self._tramp(cb))
        btn.setAction_("act:")
        root.addSubview_(btn)
        return btn

    def _alloc_switch(self, on: bool, callback):
        if NSSwitch is not None:
            ctl = NSSwitch.alloc().initWithFrame_(NSMakeRect(0, 0, 54, 24))
            try:
                ctl.setControlSize_(NSControlSizeSmall)
            except Exception:
                pass
        else:
            ctl = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 40, 16))
            ctl.setButtonType_(NSButtonTypeSwitch)
            ctl.setTitle_("")
        ctl.sizeToFit()
        ctl.setState_(1 if on else 0)
        ctl.setTarget_(self._tramp(callback))
        ctl.setAction_("act:")
        return ctl

    def _release_token_field(self) -> None:
        fields = self._token_fields
        self._token_fields = ()
        self._token_watcher = None
        self._token_refresh = None
        for field in fields:
            field.setDelegate_(None)
        window = fields[0].window() if fields else None
        if window is not None:
            window.makeFirstResponder_(None)
        for field in fields:
            field.setStringValue_("")

    def _build(self):
        self._tramps = []
        self._release_token_field()
        settings = self._settings() if callable(self._settings) else MenuBarSettings()
        if self._selected_provider not in provider_tabs(settings):
            self._selected_provider = "claude"
        if self._page == SETTINGS_PAGE:
            return self._build_settings()
        if self._page == TOKEN_PAGE:
            return self._build_token_page()
        snap = self._snapshot()
        all_cards = panel_accounts(snap)
        provider = self._selected_provider
        if provider == "claude_desktop":
            return self._build_desktop_profiles(settings, all_cards)
        list_offset = self._take_card_list_offset(provider)
        # Codex keeps a stable tab name; this setting adds ChatGPT restarting
        # to its existing activation and suggestion behavior.
        desktop_tab = chatgpt_tab_desktop(settings)
        cards = provider_cards(all_cards, provider, desktop=desktop_tab)
        if provider == "chatgpt":
            cap = self._chatgpt_capability() if callable(self._chatgpt_capability) else None
            if cap is None:
                cap = DesktopCapability("checking", "checking")
            cards = apply_chatgpt_activation(
                cards, settings, cap, now=time.monotonic(),
            )
        current_login_model = self._login_state_model()
        login_model = current_login_model if provider == "chatgpt" else login_panel_state(None)
        login_view = provider == "chatgpt" and login_model["stage"] != "idle"
        branded_login = login_view and login_model["stage"] in {"starting", "waiting"}
        brand_elapsed = self._login_brand_elapsed(current_login_model["stage"])
        if current_login_model["stage"] == "ready" and self._login_alias_field is not None:
            try:
                self._login_alias = self._login_alias_field.stringValue().strip()
            except Exception:
                pass
        elif current_login_model["stage"] != "ready":
            self._login_alias = ""
        self._login_alias_field = None
        account_state = self._account_state(provider)
        empty = provider_empty_state(provider, account_state, desktop=desktop_tab) if not cards else None
        if login_view:
            empty = None
        shared_copy = provider_shared_copy(provider, desktop=desktop_tab)
        hold_line = snap.get("hold_line") or ""
        if provider != "claude" or not self._auto_enabled():
            hold_line = ""
        running_line = (snap.get("running_line") or "") if provider == "claude" else ""
        codex_running_line = (snap.get("codex_running_line") or "") if provider == "chatgpt" else ""
        desktop_status = str(self._desktop_status() or "") if (provider == "chatgpt" and desktop_tab) else ""
        missing = self._missing_organizations() if (
            self._on_organization_suggestion is not None
            and shows_organization_suggestions(provider, account_state, bool(cards))
        ) else []
        if empty or login_view:
            shared_copy = hold_line = running_line = codex_running_line = desktop_status = ""
        pal = _colors()

        body_h = 0.0
        if login_view:
            body_h = 220.0 if login_model["stage"] == "ready" else (230.0 if len(login_model.get("actions") or []) > 2 else 184.0)
            if branded_login:
                body_h += LOGIN_BRAND_SPACE
        elif not cards:
            body_h = 184.0
        else:
            for card in cards:
                body_h += _card_height(card)
            body_h += CARD_GAP * (len(cards) - 1)

        hold_h = HOLD_LINE_H if hold_line else 0.0
        info_h = INFO_LINE_H if shared_copy else 0.0
        n_running = (1 if running_line else 0) + (1 if codex_running_line else 0)
        running_h = RUNNING_LINE_H * n_running
        token_notice = self._token_notice if provider == "claude" else ""
        notice_h = 26.0 if token_notice else 0.0
        # Settings / More live in the header, so an empty roster needs no
        # footer row at all.
        show_footer = bool(cards)
        footer_h = FOOTER_H if show_footer else 0.0
        # With no footer under it, the hint takes the empty state's inset and a bottom margin.
        hint_inset, hint_margin = (2.0, 0.0) if show_footer else (12.0, 8.0)
        status_h = RUNNING_LINE_H if desktop_status else (SUGGESTION_LINE_H + hint_margin if missing else 0.0)
        chrome_h = PAD + HEADER_H + TAB_H + hold_h + info_h + notice_h + 4 + PAD + running_h + status_h + footer_h
        content_h = body_h
        scrolls = False
        if cards and not login_view:
            body_h, scrolls = card_list_height(content_h, chrome_h, self._available_panel_height())
        height = chrome_h + body_h
        root = _RootView.alloc().initWithHover_(self._on_hover)
        root.setFrame_(NSMakeRect(0, 0, PANEL_WIDTH, height))
        root.setMaterial_(NSVisualEffectMaterialMenu)
        root.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        root.setState_(NSVisualEffectStateActive)

        font_title = NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold)
        font_body = NSFont.systemFontOfSize_weight_(12, NSFontWeightRegular)
        font_small = NSFont.systemFontOfSize_weight_(11, NSFontWeightRegular)
        font_digits = NSFont.monospacedDigitSystemFontOfSize_weight_(11, NSFontWeightMedium)
        font_label = NSFont.monospacedDigitSystemFontOfSize_weight_(11, NSFontWeightRegular)

        self._add_main_header(root, pal)

        # Auto-switch lives in the footer next to Rotate / Best, the actions it
        # governs. Built here so the footer only has to place it.
        if provider == "chatgpt" and desktop_tab:
            # Desktop-app tab: the toggle is ChatGPT switch suggestions.
            auto_text = "Suggest switches"
            auto_on = bool(getattr(settings, "chatgpt_auto_enabled", False))
            auto_cb = self._on_toggle_chatgpt_auto
        elif provider == "chatgpt":
            # Codex tab: live Codex CLI rotation, the same meaning as Claude's.
            # Like the Settings row, it exists only while the Claude auto-switch
            # master is on: the Codex engine rides on that parent engine, so
            # without it the stored codexEnabled flag runs nothing.
            auto_text = "Auto-switch"
            master = bool(self._auto_enabled())
            auto_on = master and (bool(self._codex_enabled()) if callable(self._codex_enabled) else False)
            auto_cb = self._on_toggle_codex_auto if master else None
        else:
            auto_text = "Auto-switch"
            auto_on = bool(self._auto_enabled())
            auto_cb = self._on_toggle_auto
        auto_label = _label(auto_text, font_small, pal["muted"], NSMakeRect(0, 0, 110, 18))
        auto_label.sizeToFit()
        auto = self._alloc_switch(auto_on, auto_cb)
        show_auto = bool(cards) and auto_cb is not None

        inner_w = PANEL_WIDTH - PAD * 2
        self._add_provider_tabs(root, settings, all_cards)
        y = PAD + HEADER_H + TAB_H
        if token_notice:
            root.addSubview_(_label(token_notice, font_small, pal["ok"], NSMakeRect(PAD, y + 4, inner_w, 18)))
            y += notice_h
        if hold_line:
            root.addSubview_(
                _label(
                    hold_line,
                    font_small,
                    pal["muted"],
                    NSMakeRect(PAD, y, inner_w, HOLD_LINE_H),
                )
            )
            y += HOLD_LINE_H
        if shared_copy:
            root.addSubview_(_label(shared_copy, font_small, pal["muted"], NSMakeRect(PAD, y, inner_w, INFO_LINE_H)))
            y += INFO_LINE_H
        y += 4

        if login_view:
            # Login state is intentionally a compact, replace-in-place panel:
            # the roster never appears alongside an in-flight attempt.
            title_y = y + 14
            body_y = y + 44
            title_align = "left"
            if branded_login:
                brand = _BrandMotionView.alloc().initWithFrame_tint_elapsed_(
                    NSMakeRect(
                        PAD + (inner_w - LOGIN_BRAND_SIZE) / 2.0,
                        y + 10,
                        LOGIN_BRAND_SIZE,
                        LOGIN_BRAND_SIZE,
                    ),
                    pal["fg"],
                    brand_elapsed,
                )
                root.addSubview_(brand)
                title_y = y + 76
                body_y = y + 104
                title_align = "center"
            root.addSubview_(
                _label(
                    login_model["title"],
                    font_title,
                    pal["fg"],
                    NSMakeRect(PAD + 12, title_y, inner_w - 24, 22),
                    align=title_align,
                )
            )
            body = login_model.get("body") or ""
            body_height = 70 if login_model["stage"] == "error" else 34
            if body:
                label = _label(
                    body,
                    font_body,
                    pal["muted"],
                    NSMakeRect(PAD + 12, body_y, inner_w - 24, body_height),
                    align="center" if branded_login else "left",
                )
                _wrap(label)
                root.addSubview_(label)
            row_y = body_y + body_height if body else (y + 104 if branded_login else y + 48)
            if login_model.get("email"):
                root.addSubview_(_label(login_model["email"], font_body, pal["fg"], NSMakeRect(PAD + 12, row_y, inner_w - 24, 20)))
                row_y += 22
            if login_model.get("plan"):
                root.addSubview_(_label(login_model["plan"], font_small, pal["muted"], NSMakeRect(PAD + 12, row_y, inner_w - 24, 18)))
                row_y += 24
            workspace_id = login_model.get("workspace_id") or login_model.get("account_id")
            if workspace_id:
                workspace = _label(f"Workspace · {workspace_id}", font_small, pal["muted"], NSMakeRect(PAD + 12, row_y, inner_w - 24, 18))
                workspace.setToolTip_("Workspace identifier")
                root.addSubview_(workspace)
                row_y += 22
            if login_model["stage"] == "ready":
                alias_field = NSTextField.alloc().initWithFrame_(NSMakeRect(PAD + 12, row_y, inner_w - 24, 28))
                alias_field.setPlaceholderString_("Nickname (optional)")
                alias_field.setStringValue_(self._login_alias)
                alias_field.setFont_(font_body)
                alias_field.cell().setUsesSingleLineMode_(True)
                alias_field.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
                root.addSubview_(alias_field)
                self._login_alias_field = alias_field
                row_y += 36
                button_w = (inner_w - 24 - 6) / 2
                save = self._add_button(root, "Save account", NSMakeRect(PAD + 12, row_y, button_w, 40), lambda _s, f=alias_field: self._save_login(f), font_body)
                save.setEnabled_(self._on_login_action is not None)
                cancel = self._add_button(root, "Cancel", NSMakeRect(PAD + 12 + button_w + 6, row_y, button_w, 40), lambda _s: self._login_action("cancel"), font_body)
                cancel.setEnabled_(self._on_login_action is not None)
            else:
                if login_model.get("device_code"):
                    code = _label(login_model["device_code"], font_digits, pal["fg"], NSMakeRect(PAD + 12, row_y, inner_w - 24, 24), align="center")
                    root.addSubview_(code)
                    row_y += 30
                actions = login_model.get("actions") or []
                labels = {"cancel": "Cancel", "copy_link": "Copy link", "retry": "Try again", "device": "Use a code", "open_browser": "Open browser", "copy_code": "Copy code", "start": "Sign in with ChatGPT", "dismiss": "Done"}
                enabled_actions = [a for a in actions if a in labels]
                for index, action in enumerate(enabled_actions):
                    width = (inner_w - 24 - 6) / 2 if len(enabled_actions) > 1 else inner_w - 24
                    x = PAD + 12 + (width + 6) * (index % 2)
                    yy = row_y + (46 * (index // 2))
                    btn = self._add_button(root, labels[action], NSMakeRect(x, yy, width, 40), lambda _s, a=action: self._login_action(a), font_body)
                    if action == "copy_link":
                        btn.setToolTip_("Open this link in another browser profile to use a different account.")
                    elif action == "device":
                        btn.setToolTip_("Device sign-in must be enabled by your account or workspace.")
                    btn.setEnabled_(self._on_login_action is not None)
                if login_model.get("hint"):
                    root.addSubview_(_label(login_model["hint"], font_small, pal["muted"], NSMakeRect(PAD + 12, y + body_h - 22, inner_w - 24, 18)))
        elif not cards:
            root.addSubview_(
                _label(
                    empty["title"], font_title, pal["fg"],
                    NSMakeRect(PAD + 12, y + 14, inner_w - 24, 22),
                )
            )
            for text, offset, h, font in ((empty["body"], 42, 54, font_body),
                                          (empty["hint"], 144, 32, font_small)):
                label = _label(text, font, pal["muted"], NSMakeRect(PAD + 12, y + offset, inner_w - 24, h))
                _wrap(label)
                root.addSubview_(label)
            if empty["action"]:
                button = self._add_button(
                    root, empty["button"], NSMakeRect(PAD + 12, y + 98, inner_w - 24, 40),
                    lambda _sender, p=provider, a=empty["action"]: self._empty_action(p, a), font_body,
                )
                button.setEnabled_(self._on_empty_action is not None)
                secondary = empty.get("secondary_action")
                if secondary:
                    secondary_btn = self._add_button(
                        root, empty.get("secondary_button", "Save current login"),
                        NSMakeRect(PAD + 12, y + 144, inner_w - 24, 40),
                        lambda _sender, p=provider, a=secondary: self._empty_action(p, a), font_body,
                    )
                    secondary_btn.setEnabled_(self._on_empty_action is not None)
        else:
            list_view, card_x = root, PAD
            if scrolls:
                # The list reaches into the right margin so the overlay
                # scroller clears the cards' ··· buttons.
                scroll, list_view = _overlay_scroll(root, NSMakeRect(PAD, y, inner_w + PAD, body_h), inner_w + PAD, content_h)
                self._card_scroll = scroll
                self._card_scroll_provider = provider
                card_x, y = 0.0, 0.0
            for card in cards:
                card_h = _card_height(card)
                card_view = _CardView.alloc().initWithCard_onSwitch_(
                    card, self._on_switch
                )
                card_view.setFrame_(NSMakeRect(card_x, y, inner_w, card_h))
                if card.get("disabled") or card.get("activation_disabled"):
                    card_view.setAlphaValue_(0.45)

                title = card["title"]
                suffix = card_title_suffix(card, provider, desktop=desktop_tab)
                if suffix:
                    title = f"{title}  ({suffix})"
                action_required = bool(card.get("action_required"))
                badge_text = card_badge_text(card, provider, desktop=desktop_tab)
                badge_w = (
                    86 if action_required else (58 if provider == "chatgpt" else 48)
                )
                title_w = inner_w - CARD_PAD * 2 - 8
                trailing_x = inner_w - CARD_PAD
                if self._on_card_menu is not None:
                    menu_btn = self._add_icon_button(
                        card_view, "ellipsis", "···",
                        NSMakeRect(trailing_x - CARD_MENU_W + 4, CARD_PAD - 1, CARD_MENU_W, CARD_MENU_H),
                        lambda _s, c=card: self._card_menu(c, _s),
                        f"Account actions for {card['title']}",
                    )
                    card_view.menu_button = menu_btn
                    trailing_x -= CARD_MENU_W + 4
                    title_w -= CARD_MENU_W + 4
                if badge_text:
                    title_w -= badge_w + 8
                card_view.addSubview_(
                    _label(
                        title,
                        font_title,
                        pal["fg"],
                        NSMakeRect(CARD_PAD + 6, CARD_PAD, title_w, TITLE_H),
                    )
                )
                if badge_text:
                    badge = _label(
                        badge_text,
                        font_small,
                        pal["warn"] if action_required else pal["accent"],
                        NSMakeRect(trailing_x - badge_w, CARD_PAD + 1, badge_w, TITLE_H),
                        align="right",
                    )
                    if action_required:
                        badge.setToolTip_(card.get("note") or "OAuth sign-in required.")
                    elif provider == "chatgpt" and desktop_tab:
                        badge.setToolTip_(
                            "Selected in the shared credential file. Verify the account in ChatGPT after switching."
                        )
                    elif provider == "chatgpt":
                        badge.setToolTip_("Selected in the shared Codex credential file.")
                    card_view.addSubview_(badge)

                subtitle = card.get("subtitle") or ""
                row_y = CARD_PAD + TITLE_H
                if subtitle:
                    card_view.addSubview_(
                        _label(
                            subtitle,
                            font_small,
                            pal["muted"],
                            NSMakeRect(
                                CARD_PAD + 6, row_y, inner_w - CARD_PAD * 2 - 8, SUBTITLE_H
                            ),
                        )
                    )
                    row_y += SUBTITLE_H
                row_y += 6
                if card["windows"]:
                    stale = bool(card.get("stale"))
                    label_x = CARD_PAD + 6
                    count_x = inner_w - CARD_PAD - COUNT_W
                    pct_x = count_x - COL_GAP - PCT_W
                    bar_x = label_x + LABEL_W
                    bar_w = min(BAR_MAX_W, max(24.0, pct_x - COL_GAP - bar_x))
                    for win in card["windows"]:
                        card_view.addSubview_(
                            _label(
                                win["label"],
                                font_label,
                                pal["muted"],
                                NSMakeRect(label_x, row_y - 2, LABEL_W - 4, ROW_H),
                            )
                        )
                        bar = _BarView.alloc().initWithPct_threshold_stale_(
                            win["pct"],
                            0 if stale else self._threshold(),
                            stale,
                        )
                        bar.setFrame_(
                            NSMakeRect(bar_x, row_y + (ROW_H - BAR_H) / 2 - 2, bar_w, BAR_H)
                        )
                        card_view.addSubview_(bar)
                        pct_color = pal["muted"] if stale else _sev(win["pct"], pal)
                        card_view.addSubview_(
                            _label(
                                f"{win['pct']:.0f}%",
                                font_digits,
                                pct_color,
                                NSMakeRect(pct_x, row_y - 2, PCT_W, ROW_H),
                                align="right",
                            )
                        )
                        suffix = window_suffix(win, stale=stale)
                        card_view.addSubview_(
                            _label(
                                suffix,
                                font_small,
                                pal["muted"],
                                NSMakeRect(count_x, row_y - 2, COUNT_W, ROW_H),
                                align="right",
                            )
                        )
                        row_y += ROW_H
                if card.get("note"):
                    note_color = pal["warn"] if (
                        card.get("action_required") or card.get("stale")
                    ) else pal["muted"]
                    card_view.addSubview_(
                        _label(
                            card["note"],
                            font_small,
                            note_color,
                            NSMakeRect(CARD_PAD + 6, row_y, inner_w - CARD_PAD * 2 - 8, ROW_H),
                        )
                    )
                    row_y += ROW_H

                list_view.addSubview_(card_view)
                y += card_h + CARD_GAP
            if scrolls:
                list_view.scrollPoint_((0, list_offset))

        # Footer
        fy = height - footer_h
        extra = RUNNING_LINE_H if (running_line and codex_running_line) else 0.0
        if running_line:
            root.addSubview_(
                _label(
                    running_line,
                    font_small,
                    pal["muted"],
                    NSMakeRect(PAD, fy - RUNNING_LINE_H - extra, inner_w, RUNNING_LINE_H),
                )
            )
        if codex_running_line:
            root.addSubview_(
                _label(
                    codex_running_line,
                    font_small,
                    pal["muted"],
                    NSMakeRect(PAD, fy - RUNNING_LINE_H, inner_w, RUNNING_LINE_H),
                )
            )
        if desktop_status and not show_footer:
            root.addSubview_(_label(desktop_status, font_small, pal["muted"], NSMakeRect(PAD, fy - running_h - RUNNING_LINE_H, inner_w, RUNNING_LINE_H)))
        if missing:
            line = missing_organizations_line(missing)
            hint = self._add_button(
                root, f"{line} ▾",
                NSMakeRect(PAD + hint_inset, fy - running_h - SUGGESTION_LINE_H - hint_margin,
                           inner_w - hint_inset, SUGGESTION_LINE_H),
                lambda sender: self._organization_suggestions_menu(missing, sender), font_small,
            )
            hint.setBordered_(False)
            hint.setAlignment_(0)
            hint.setAccessibilityLabel_(line)
        if not show_footer:
            return root
        hairline = _FillView.alloc().initWithColor_(pal["hairline"])
        hairline.setFrame_(NSMakeRect(PAD, fy, inner_w, 1))
        root.addSubview_(hairline)

        # Footer row: Rotate / Best lead on the left; Auto-switch and the
        # provider's add / review buttons pack against the right edge.
        row_y = fy + (FOOTER_H - FOOTER_BTN_H) / 2.0
        trailing: list = []
        if provider == "claude" and cards:
            self._add_button(
                root, "Rotate", NSMakeRect(PAD, row_y, 62, FOOTER_BTN_H), self._on_rotate, font_small
            )
            self._add_button(
                root, "Best", NSMakeRect(PAD + 70, row_y, 54, FOOTER_BTN_H), self._on_best, font_small
            )
            add = self._add_button(
                root, "Add account", NSMakeRect(0, row_y, 90, FOOTER_BTN_H),
                lambda _s: self._on_add_claude(), font_small,
            )
            add.setEnabled_(self._on_add_claude is not None)
            trailing.append(add)
        else:
            if desktop_status:
                root.addSubview_(_label(desktop_status, font_small, pal["muted"], NSMakeRect(PAD, fy - running_h - RUNNING_LINE_H, inner_w, RUNNING_LINE_H)))
            if provider == "chatgpt" and cards:
                if self._chatgpt_switch_pending() and self._on_review_chatgpt_switch is not None:
                    trailing.append(self._add_button(
                        root, "Review switch", NSMakeRect(0, row_y, 100, FOOTER_BTN_H),
                        self._on_review_chatgpt_switch, font_small,
                    ))
                add = self._add_button(root, "Add account", NSMakeRect(0, row_y, 90, FOOTER_BTN_H), lambda _s: self._login_action("start"), font_small)
                add.setEnabled_(self._on_login_action is not None)
                trailing.append(add)
        controls = ([auto_label, auto] if show_auto else []) + trailing
        frames = trailing_row_frames(
            PANEL_WIDTH, PAD,
            [(v.frame().size.width, v.frame().size.height) for v in controls],
            row_y=fy, row_h=FOOTER_H, gap=FOOTER_GAP,
        )
        for view, frame in zip(controls, frames):
            view.setFrame_(NSMakeRect(*frame))
            if view.superview() is None:
                root.addSubview_(view)

        return root

    def _add_main_header(self, root, pal):
        font = NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold)
        mark = _brand_mark(NSMakeRect(PAD, PAD + 1, 18, 18), pal["fg"])
        if mark is not None:
            root.addSubview_(mark)
        root.addSubview_(_label("OpenSwap", font, pal["fg"],
                               NSMakeRect(PAD + (24 if mark is not None else 0),
                                          PAD + HEADER_TITLE_H / 2.0 - HEADER_LABEL_CAP_MID, 86, 20)))
        gear_f, more_f = trailing_header_frames(
            PANEL_WIDTH, PAD, (HEADER_ICON_SIZE, HEADER_ICON_SIZE), (HEADER_ICON_SIZE, HEADER_ICON_SIZE),
            gap=HEADER_ICON_GAP, outset=HEADER_ICON_OUTSET,
        )
        self._add_icon_button(root, "gearshape", "⚙", NSMakeRect(*gear_f), self._show_settings, "Settings", point_size=HEADER_ICON_POINT)
        self._add_icon_button(root, "ellipsis.circle", "…", NSMakeRect(*more_f), self._more, "More", point_size=HEADER_ICON_POINT)

    def _add_provider_tabs(self, root, settings, all_cards):
        providers = provider_tabs(settings)
        width = (PANEL_WIDTH - PAD * 2 - TAB_GAP * (len(providers) - 1)) / len(providers)
        font = NSFont.systemFontOfSize_weight_(11, NSFontWeightRegular)
        desktop_tab = chatgpt_tab_desktop(settings)
        for index, provider in enumerate(providers):
            name = provider_tab_name(provider)
            detail = provider_tab_title(all_cards, provider, desktop=desktop_tab)
            # Keep action-required accounts discoverable without squeezing a
            # long status sentence into the three-tab navigation.
            title = name + (" •" if detail != name else "")
            tab = self._add_button(root, title, NSMakeRect(PAD + index * (width + TAB_GAP), PAD + HEADER_H, width, TAB_H),
                                   lambda _, p=provider: self._select_provider(p), font)
            selected = provider == self._selected_provider
            tab.setButtonType_(NSButtonTypePushOnPushOff)
            tab.setState_(1 if selected else 0)
            if selected:
                tab.setFont_(NSFont.systemFontOfSize_weight_(11, NSFontWeightSemibold))
            else:
                tab.setAlphaValue_(0.68)
            tab.setAccessibilityLabel_(detail)
            if detail != name:
                tab.setToolTip_(detail)

    def _build_desktop_profiles(self, settings, all_cards):
        pal = _colors()
        font_title = NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold)
        font_body = NSFont.systemFontOfSize_weight_(12, NSFontWeightRegular)
        font_small = NSFont.systemFontOfSize_weight_(11, NSFontWeightRegular)
        inner_w = PANEL_WIDTH - PAD * 2
        state = self._claude_desktop_state()
        state = {**state, "items": [{**p, "code_usage": desktop_profile_usage(p, all_cards)} for p in state.get("items", [])]}
        rows = claude_desktop_profile_rows(state, expanded=self._settings_disclosures)

        def row_height(row):
            if row["kind"] == "profiles":
                return sum(desktop_profile_height(p) for p in row["items"]) if row["items"] else 88.0
            if row["kind"] == "group":
                return 34.0 + 14.0 * max(0, row.get("lines", 2) - 2)
            return 30.0

        body_h = sum(row_height(row) + SETTINGS_ROW_GAP for row in rows)
        chrome_h = PAD + HEADER_H + TAB_H + PAD
        visible_h = min(body_h, max(120, (self._available_panel_height() or 640) - chrome_h))
        root = _RootView.alloc().initWithHover_(self._on_hover)
        root.setFrame_(NSMakeRect(0, 0, PANEL_WIDTH, chrome_h + visible_h))
        root.setMaterial_(NSVisualEffectMaterialMenu)
        root.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        root.setState_(NSVisualEffectStateActive)
        self._add_main_header(root, pal)
        self._add_provider_tabs(root, settings, all_cards)
        offset = self._profiles_scroll.contentView().bounds().origin.y if self._profiles_scroll is not None and self.is_shown() else 0
        self._profiles_scroll = None
        content, y = root, PAD + HEADER_H + TAB_H
        if visible_h < body_h:
            self._profiles_scroll, content = _overlay_scroll(root, NSMakeRect(0, y, PANEL_WIDTH, visible_h), PANEL_WIDTH, body_h)
            y = 0
        for row in rows:
            kind, h = row["kind"], row_height(row)
            if kind == "profiles":
                self._add_desktop_profiles(content, row, NSMakeRect(PAD, y, inner_w, h), pal, font_body, font_small)
            elif kind == "profiles_header":
                content.addSubview_(_label("Profiles", font_title, pal["fg"], NSMakeRect(PAD, y + 5, 100, 20)))
                if row["title"]:
                    button = self._add_button(content, row["title"], NSMakeRect(PANEL_WIDTH - PAD - 100, y + 2, 100, 26),
                                              lambda _: self._desktop_profile_action("add"), font_small)
                    button.setEnabled_(not row.get("disabled") and self._on_claude_desktop_action is not None)
            elif kind == "group":
                label = _label(row["label"], font_small, pal["muted"], NSMakeRect(PAD, y + 2, inner_w, h - 4))
                _wrap(label)
                content.addSubview_(label)
            elif kind == "disclosure":
                self._add_disclosure(content, row, y, inner_w, font_small)
            elif kind == "button":
                width = max(70.0, _button_width(row["title"], font_small))
                content.addSubview_(_label(row["label"], font_body, pal["fg"], NSMakeRect(PAD, y + 5, inner_w - width - 8, 20)))
                button = self._add_button(content, row["title"], NSMakeRect(PANEL_WIDTH - PAD - width, y + 2, width, 26),
                                          lambda _, rid=row["id"]: self._emit_setting(rid, None), font_small)
                button.setEnabled_(not row.get("disabled"))
            y += h + SETTINGS_ROW_GAP
        if self._profiles_scroll is not None:
            content.scrollPoint_((0, min(offset, body_h - visible_h)))
        return root

    def _add_desktop_profiles(self, root, row, frame, pal, font_body, font_small):
        from openswap.claude_desktop import BADGE_COLORS

        group = _ProfileGroupView.alloc().initWithFrame_(frame)
        root.addSubview_(group)
        width = frame.size.width
        enabled = not row.get("disabled") and self._on_claude_desktop_action is not None
        items = row.get("items") or []
        if not items:
            label = _label("No profiles yet", font_small, pal["muted"], NSMakeRect(12, 15, width - 24, 20))
            label.setAlignment_(1)
            group.addSubview_(label)
            button = self._add_button(group, "Add profile", NSMakeRect((width - 110) / 2, 43, 110, 28),
                                      lambda _: self._desktop_profile_action("add"), font_body)
            button.setEnabled_(enabled)
            return
        icon = NSWorkspace.sharedWorkspace().iconForFile_("/Applications/Claude.app")
        y = 0.0
        for index, profile in enumerate(items):
            detail = " · ".join(x for x in (profile.get("email"), profile.get("organization")) if x)
            base_h = 76.0 if detail else 58.0
            row_h = desktop_profile_height(profile)
            if index:
                line = _FillView.alloc().initWithColor_(pal["hairline"])
                line.setFrame_(NSMakeRect(12, y, width - 24, 1))
                group.addSubview_(line)
            image = NSImageView.alloc().initWithFrame_(NSMakeRect(10, y + 12, 34, 34))
            image.setImage_(icon)
            image.setImageScaling_(NSImageScaleProportionallyUpOrDown)
            group.addSubview_(image)
            badge = profile.get("badge") or ""
            if badge:
                badge_w = max(20, len(badge) * 8 + 8)
                label = _label(badge, font_small, NSColor.whiteColor(), NSMakeRect(45 - badge_w, y + 7, badge_w, 16))
                label.setDrawsBackground_(True)
                label.setBackgroundColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(*BADGE_COLORS.get(profile.get("color"), BADGE_COLORS["orange"]), 1))
                label.setAlignment_(1)
                label.setWantsLayer_(True)
                label.layer().setCornerRadius_(8)
                label.layer().setMasksToBounds_(True)
                group.addSubview_(label)
            archived = profile.get("archived", False)
            actions = desktop_profile_actions(profile)
            action_w = 72.0 if archived else 54.0
            action_x = width - 12 - action_w - (32 if actions else 0)
            name = _label(profile["name"], font_body, pal["fg"], NSMakeRect(54, y + 10, action_x - 62, 19))
            name.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
            name.setToolTip_(profile["name"] + (" · Existing Claude profile on this Mac" if profile.get("kind") == "default" else ""))
            group.addSubview_(name)
            if detail:
                label = _label(detail, font_small, pal["muted"], NSMakeRect(54, y + 30, action_x - 62, 16))
                label.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
                source = ("Last detected " + profile["detected_at"]) if profile.get("detected_at") else "Entered by you"
                label.setToolTip_(f"{detail}\n{source}. Check the current account inside Claude.")
                group.addSubview_(label)
            status = "Archived" if archived else profile.get("status") or "Status not checked"
            if not archived and profile.get("account_status"):
                status = profile["account_status"]
            label = _label(status, font_small, pal["muted"], NSMakeRect(54, y + (48 if detail else 30), action_x - 62, 16))
            label.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
            checked = profile.get("checked_at")
            label.setToolTip_(f"{status}" + (f" · Checked {checked}" if checked else "") + ". Sign-in must be checked inside Claude.")
            group.addSubview_(label)
            button = self._add_button(group, "Restore" if archived else "Open", NSMakeRect(action_x, y + (base_h - 26) / 2, action_w, 26),
                                      lambda _, p=profile: self._desktop_profile_action("restore" if p.get("archived") else "open", p["id"]), font_small)
            button.setAccessibilityLabel_(f"{'Restore' if archived else 'Open'} {profile['name']}")
            button.setEnabled_(enabled)
            if actions:
                more = self._add_icon_button(group, "ellipsis", "•••", NSMakeRect(width - 39, y + (base_h - 26) / 2, 27, 26),
                                             lambda sender, pid=profile["id"], a=actions: self._desktop_profile_menu(pid, a, sender),
                                             f"Actions for {profile['name']}", bordered=True)
                more.setEnabled_(enabled)
            if not archived:
                extra_y = y + base_h - 4
                if profile.get("account_action") == "retry_detection":
                    button = self._add_button(group, "Retry detection", NSMakeRect(54, extra_y, 116, 24),
                                              lambda _, p=profile: self._desktop_profile_action("retry_detection", p["id"]), font_small)
                    button.setEnabled_(enabled)
                    button.setAccessibilityLabel_(f"Retry account detection for {profile['name']}")
                    button.setToolTip_("Allow Keychain access to read this account's email and organization. Your Claude sign-in stays unchanged.")
                    extra_y += 28
                if profile.get("code_status"):
                    action = profile.get("code_action")
                    label = _label(profile["code_status"], font_small, pal["muted"],
                                   NSMakeRect(54, extra_y, width - 66 - (102 if action else 0), 18))
                    label.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
                    label.setToolTip_(profile["code_status"])
                    group.addSubview_(label)
                    if action:
                        button = self._add_button(group, "Cancel" if action == "cancel_code" else "Continue setup",
                                                  NSMakeRect(width - 110, extra_y - 3, 98, 22),
                                                  lambda _, p=profile, a=action: self._desktop_profile_action(a, p["id"]), font_small)
                        button.setEnabled_(enabled)
                    extra_y += 22
                if profile.get("code_usage"):
                    label = _label(profile["code_usage"], font_small, pal["muted"], NSMakeRect(54, extra_y, width - 66, 18))
                    label.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
                    label.setToolTip_(profile["code_usage"])
                    group.addSubview_(label)
            y += row_h

    def _build_settings(self):
        pal = _colors()
        font_title = NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold)
        font_body = NSFont.systemFontOfSize_weight_(12, NSFontWeightRegular)
        font_small = NSFont.systemFontOfSize_weight_(11, NSFontWeightRegular)
        font_group = NSFont.systemFontOfSize_weight_(11, NSFontWeightSemibold)
        inner_w = PANEL_WIDTH - PAD * 2
        settings = self._settings() if callable(self._settings) else MenuBarSettings()
        sections = settings_sections(settings)
        if self._settings_section not in {key for key, _label in sections}:
            self._settings_section = SETTINGS_SECTION_GENERAL
        strategy = self._strategy() if callable(self._strategy) else "best"
        try:
            threshold = float(self._threshold())
        except Exception:
            threshold = 0.0
        try:
            has_codex = bool(self._has_codex()) if callable(self._has_codex) else False
        except Exception:
            has_codex = False
        try:
            codex_enabled = (
                bool(self._codex_enabled()) if callable(self._codex_enabled) else True
            )
        except Exception:
            codex_enabled = True
        try:
            worker_enabled = bool(self._worker_enabled())
            worker_paused = bool(self._worker_paused())
            worker_status = self._worker_status()
            if not isinstance(worker_status, dict):
                worker_status = {}
        except Exception:
            worker_enabled, worker_paused, worker_status = False, False, {}
        try:
            worker_paired = bool(self._worker_paired())
        except Exception:
            worker_paired = False
        try:
            login_item = self._login_item() if callable(self._login_item) else None
        except Exception:
            login_item = None
        try:
            status_line = self._status_line()
        except Exception:
            status_line = "off"
        try:
            bundled_widget = bool(self._bundled_widget())
        except Exception:
            bundled_widget = False
        try:
            reset_events = self._reset_events()
        except Exception as e:
            logging.getLogger("openswap").warning("reset events settings failed", exc_info=True)
            reset_events = {"unavailable": f"{type(e).__name__}: {e}"}
        rows = settings_page_rows(
            settings,
            strategy=strategy,
            threshold=threshold,
            has_codex=has_codex,
            codex_enabled=codex_enabled,
            worker_enabled=worker_enabled,
            worker_paused=worker_paused,
            worker_status=worker_status,
            worker_paired=worker_paired,
            login_item=login_item,
            status_line=status_line == "on",
            status_line_other=status_line == "other",
            bundled_widget=bundled_widget,
            claude_desktop=self._claude_desktop_state() if self._settings_section == SETTINGS_SECTION_DESKTOP else None,
            desktop_app=self._desktop_settings_app,
            expanded_sections=self._settings_disclosures,
            section=self._settings_section,
            reset_events=reset_events,
        )

        def _choice_lines(row):
            lines = []
            line = []
            x = 0.0
            current = row.get("value")
            for value, lab in row.get("options") or []:
                title = f"✓ {lab}" if value == current else lab
                w = min(inner_w, max(52.0, _button_width(title, font_small)))
                if line and x + w > inner_w:
                    lines.append(line)
                    line = []
                    x = 0.0
                line.append((title, value, w))
                x += w + SETTINGS_BTN_GAP_X
            if line:
                lines.append(line)
            return lines

        def _gap_above(row) -> bool:
            return row.get("style") == "section" and row is not rows[0]

        def _row_height(row) -> float:
            kind = row.get("kind")
            if kind == "app_check":
                width = inner_w - max(70, _button_width(row["title"], font_small)) - 8
                label = _label(row["label"], font_small, pal["muted"], NSMakeRect(0, 0, width, 1000))
                _wrap(label)
                return max(38.0, label.cell().cellSizeForBounds_(label.frame()).height + 12)
            if kind == "group":
                if row.get("style") == "hint":
                    label = _label(row.get("label") or "", font_small, pal["muted"], NSMakeRect(0, 0, inner_w, 1000))
                    _wrap(label)
                    return float(int(label.cell().cellSizeForBounds_(label.frame()).height + 1)) + 6
                return SETTINGS_GROUP_H + (SETTINGS_SECTION_GAP if _gap_above(row) else 0.0)
            if kind == "status":
                return SETTINGS_TOGGLE_H
            if kind == "toggle":
                return SETTINGS_TOGGLE_H
            if kind == "popup":
                return SETTINGS_TOGGLE_H
            if kind == "choice":
                n = max(len(_choice_lines(row)), 1)
                return SETTINGS_CHOICE_LABEL_H + n * (SETTINGS_BTN_H + SETTINGS_BTN_GAP_Y)
            return SETTINGS_TOGGLE_H

        body_h = 0.0
        for row in rows:
            body_h += _row_height(row) + SETTINGS_ROW_GAP
        chrome_h = PAD + HEADER_H + SETTINGS_TABS_H + PAD
        visible_body_h = min(body_h, max(120, (self._available_panel_height() or 640) - chrome_h))
        height = chrome_h + visible_body_h
        root = _RootView.alloc().initWithHover_(self._on_hover)
        root.setFrame_(NSMakeRect(0, 0, PANEL_WIDTH, height))
        root.setMaterial_(NSVisualEffectMaterialMenu)
        root.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        root.setState_(NSVisualEffectStateActive)

        title = _label("Settings", font_title, pal["fg"], NSMakeRect(0, 0, 80, 20))
        title.sizeToFit()
        ts = title.frame().size
        back_f, title_f = settings_header_frames(
            PAD, (SETTINGS_BACK_W, SETTINGS_BACK_H), (ts.width, ts.height)
        )
        self._add_button(root, "Back", NSMakeRect(*back_f), self._show_main, font_small)
        title.setFrame_(NSMakeRect(*title_f))
        root.addSubview_(title)
        hairline = _FillView.alloc().initWithColor_(pal["hairline"])
        hairline.setFrame_(NSMakeRect(PAD, PAD + HEADER_H - 4, inner_w, 1))
        root.addSubview_(hairline)

        y = PAD + HEADER_H
        tab_w = (inner_w - TAB_GAP * (len(sections) - 1)) / len(sections)
        for index, (section, label) in enumerate(sections):
            tab = self._add_button(
                root,
                label,
                NSMakeRect(PAD + index * (tab_w + TAB_GAP), y, tab_w, SETTINGS_TABS_H),
                lambda _sender, value=section: self._select_settings_section(value),
                font_small,
            )
            tab.setButtonType_(NSButtonTypePushOnPushOff)
            selected = section == self._settings_section
            tab.setState_(1 if selected else 0)
            if selected:
                tab.setFont_(font_group)
            else:
                tab.setAlphaValue_(0.68)
        y += SETTINGS_TABS_H

        content = root
        scroll_key = (self._settings_section, self._desktop_settings_app)
        offset = (self._settings_scroll.contentView().bounds().origin.y
                  if self._settings_scroll is not None and self._settings_scroll_key == scroll_key and self.is_shown() else 0)
        self._settings_scroll = None
        self._settings_scroll_key = scroll_key
        if visible_body_h < body_h:
            self._settings_scroll, content = _overlay_scroll(root, NSMakeRect(0, y, PANEL_WIDTH, visible_body_h), PANEL_WIDTH, body_h)
            y = 0

        for row in rows:
            kind = row.get("kind")
            h = _row_height(row)
            if kind == "disclosure":
                self._add_disclosure(content, row, y, inner_w, font_small)
            elif kind == "app_check":
                button_w = max(70.0, _button_width(row["title"], font_small))
                label = _label(row["label"], font_small, pal["muted"], NSMakeRect(PAD, y + 6, inner_w - button_w - 8, h - 12))
                _wrap(label)
                content.addSubview_(label)
                button = self._add_button(content, row["title"], NSMakeRect(PANEL_WIDTH - PAD - button_w, y + 4, button_w, 26),
                                          lambda _: self._emit_setting("claude_desktop_check", None), font_small)
                button.setEnabled_(not row.get("disabled"))
            elif kind == "group":
                is_hint = row.get("style") == "hint"
                gap = SETTINGS_SECTION_GAP if not is_hint and _gap_above(row) else 0.0
                label = _label(
                    row.get("label") or "",
                    font_small if is_hint else font_group,
                    (pal["warn"] if row.get("tone") == "warning" else pal["muted"]) if is_hint else pal["fg"],
                    NSMakeRect(PAD, y + gap + (2 if is_hint else 4), inner_w, h - gap - 4),
                )
                if is_hint:
                    _wrap(label)
                content.addSubview_(label)
            elif kind == "toggle":
                content.addSubview_(
                    _label(
                        row.get("label") or "",
                        font_body,
                        pal["fg"],
                        NSMakeRect(PAD, y + 5, inner_w - 70, 20),
                    )
                )
                info = row.get("help")
                if info:
                    # The ⓘ right after the label: hover shows the help, a click opens it under the row.
                    text_w = min(_measure_text(row["label"], font_body), inner_w - 70 - 26)
                    button = self._add_icon_button(
                        content, "info.circle", "ⓘ", NSMakeRect(PAD + text_w + 4, y + 2, 24, 24),
                        lambda _s, rid=info["id"]: self._emit_setting(rid, None), info["text"], point_size=12,
                    )
                    button.setAccessibilityLabel_(f"About {row['label']}")
                    button.setAccessibilityValue_("Expanded" if info["expanded"] else "Collapsed")
                sw = self._alloc_switch(
                    bool(row.get("value")),
                    lambda _s, rid=row["id"]: self._emit_setting(rid, None),
                )
                sw.setEnabled_(not bool(row.get("disabled")))
                cs = sw.frame().size
                sw.setFrame_(
                    NSMakeRect(
                        PANEL_WIDTH - PAD - cs.width,
                        y + (h - cs.height) / 2,
                        cs.width,
                        cs.height,
                    )
                )
                content.addSubview_(sw)
            elif kind == "popup":
                popup_w = (
                    max(SETTINGS_POPUP_W, inner_w - SETTINGS_WIDE_POPUP_LABEL_W)
                    if row.get("wide") else SETTINGS_POPUP_W
                )
                content.addSubview_(
                    _label(
                        row.get("label") or "",
                        font_body,
                        pal["fg"],
                        NSMakeRect(PAD, y + 5, inner_w - popup_w - 8, 20),
                    )
                )
                popup = self._add_popup(
                    content,
                    row.get("options") or [],
                    row.get("value"),
                    NSMakeRect(
                        PANEL_WIDTH - PAD - popup_w,
                        y + (h - SETTINGS_POPUP_H) / 2,
                        popup_w,
                        SETTINGS_POPUP_H,
                    ),
                    row["id"],
                    font_small,
                )
                popup.setEnabled_(not bool(row.get("disabled")))
            elif kind == "status":
                dot = _label("●", font_small, pal.get(row.get("tone"), pal["muted"]), NSMakeRect(PAD, y + 7, 14, 16))
                dot.setAccessibilityElement_(False)
                content.addSubview_(dot)
                value_label = _label(row.get("value") or "Worker status unavailable", font_body, pal["fg"],
                                     NSMakeRect(PAD + 16, y + 5, inner_w - 16, 20))
                value_label.setAccessibilityLabel_(f"{row.get('label') or 'Status'}: {value_label.stringValue()}")
                content.addSubview_(value_label)
            elif kind == "button":
                title = row.get("title") or "Action"
                button_w = max(70.0, _button_width(title, font_small))
                text_w = inner_w - button_w - 8
                label = _label(
                    row.get("label") or "",
                    font_body,
                    pal["fg"],
                    NSMakeRect(PAD, y + 5, text_w, 20),
                )
                if row.get("full_label"):
                    label.setToolTip_(row["full_label"])
                    label.setAccessibilityLabel_(row["full_label"])
                content.addSubview_(label)
                if row.get("detail"):
                    name_w = min(_measure_text(row.get("label"), font_body) + 6, text_w * 0.5) if row.get("label") else 0
                    label.setFrame_(NSMakeRect(PAD, y + 5, name_w, 20))
                    detail = _label(row["detail"], font_small, pal["muted"],
                                    NSMakeRect(PAD + name_w + 6, y + 7, text_w - name_w - 6, 16))
                    detail.setLineBreakMode_(NSLineBreakByTruncatingMiddle)
                    if row.get("full_label"):
                        detail.setToolTip_(row["full_label"])
                        detail.setAccessibilityElement_(False)
                    content.addSubview_(detail)
                button = self._add_button(
                    content,
                    title,
                    NSMakeRect(PANEL_WIDTH - PAD - button_w, y + 2, button_w, 26),
                    lambda _s, rid=row["id"], v=row.get("value"): self._emit_setting(rid, v),
                    font_small,
                )
                button.setEnabled_(not bool(row.get("disabled")))
            elif kind == "choice":
                content.addSubview_(
                    _label(
                        row.get("label") or "",
                        font_small,
                        pal["muted"],
                        NSMakeRect(PAD, y, inner_w, SETTINGS_CHOICE_LABEL_H),
                    )
                )
                by = y + SETTINGS_CHOICE_LABEL_H
                rid = row["id"]
                for line in _choice_lines(row):
                    x = PAD
                    for title, value, w in line:
                        self._add_button(
                            content,
                            title,
                            NSMakeRect(x, by, w, SETTINGS_BTN_H),
                            lambda _s, i=rid, v=value: self._emit_setting(i, v),
                            font_small,
                        )
                        x += w + SETTINGS_BTN_GAP_X
                    by += SETTINGS_BTN_H + SETTINGS_BTN_GAP_Y
            y += h + SETTINGS_ROW_GAP

        if self._settings_scroll is not None:
            content.scrollPoint_((0, min(offset, body_h - visible_body_h)))
        return root

    def _build_token_page(self):
        pal = _colors()
        font_title = NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold)
        font_body = NSFont.systemFontOfSize_weight_(12, NSFontWeightRegular)
        font_small = NSFont.systemFontOfSize_weight_(11, NSFontWeightRegular)
        inner_w = PANEL_WIDTH - PAD * 2
        x, field_w = PAD + 12, inner_w - 24
        snap = self._snapshot()
        rows, kinds = snap.get("accounts") or [], snap.get("kinds") or {}
        state = token_entry_state("", rows, kinds)
        expanded = {"help": False, "email": False}
        last_kind = None

        root = _RootView.alloc().initWithHover_(self._on_hover)
        root._cancel = self._show_main
        root.setMaterial_(NSVisualEffectMaterialMenu)
        root.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        root.setState_(NSVisualEffectStateActive)

        title = _label("Add from token", font_title, pal["fg"], NSMakeRect(0, 0, 160, 20))
        title.sizeToFit()
        ts = title.frame().size
        back_f, title_f = settings_header_frames(
            PAD, (SETTINGS_BACK_W, SETTINGS_BACK_H), (ts.width, ts.height)
        )
        self._add_button(root, "Back", NSMakeRect(*back_f), self._show_main, font_small)
        title.setFrame_(NSMakeRect(*title_f))
        root.addSubview_(title)
        hairline = _FillView.alloc().initWithColor_(pal["hairline"])
        hairline.setFrame_(NSMakeRect(PAD, PAD + HEADER_H - 4, inner_w, 1))
        root.addSubview_(hairline)

        # Reflow existing controls in place. Rebuilding on each keystroke loses
        # the field editor, selection, and draft. Only the body scrolls on small screens.
        scroll, body = _overlay_scroll(root, NSMakeRect(0, PAD + HEADER_H, PANEL_WIDTH, 1), PANEL_WIDTH, 1)

        def label(text, font=font_small, color=None):
            view = _label(text, font, color or pal["muted"], NSMakeRect(x, 0, field_w, 1))
            _wrap(view)
            body.addSubview_(view)
            return view

        intro = label("Connect Claude Code", NSFont.systemFontOfSize_weight_(17, NSFontWeightSemibold), pal["fg"])
        scope_hint = label("For Claude Code only")
        subtitle = label("Use purchased Claude Console credits with Claude Code, or connect with a setup token.", font_body)
        token_label = label("API key or setup token", font_title, pal["fg"])
        token_field = _SecureTokenField.alloc().initWithFrame_(NSMakeRect(x, 0, field_w - 64, 30))
        token_field.setPlaceholderString_("Paste your key or token")
        token_field.setAccessibilityLabel_("API key or setup token")
        token_field.setFont_(font_body)
        token_field.cell().setUsesSingleLineMode_(True)
        body.addSubview_(token_field)
        detect = label("")

        def paste(_sender):
            value = NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
            if value is None or not str(value).strip():
                self._show_token_error(error, add, "No text to paste. Copy your key or token first.")
                return
            token_field.setStringValue_(str(value).strip())
            refresh()
            if token_field.window() is not None:
                token_field.window().makeFirstResponder_(token_field)

        paste_button = self._add_button(body, "Paste", NSMakeRect(0, 0, 56, 30), paste, font_body)
        paste_button.setControlSize_(0)
        paste_button.setToolTip_("Paste a key or token from the clipboard (⌘V).")

        def disclose(section):
            expanded[section] = not expanded[section]
            refresh(clear_error=False)
            if section == "email" and expanded[section] and label_field.window() is not None:
                label_field.window().makeFirstResponder_(label_field)

        help_button = self._add_button(body, "", NSMakeRect(x, 0, field_w, 24), lambda _s: disclose("help"), font_small)
        help_button.setBordered_(False)
        help_button.setAlignment_(0)
        help_api = label("API key · Create a key in the Claude Console.")
        console = self._add_button(
            body, "Open Claude Console ↗", NSMakeRect(x, 0, field_w, 28),
            lambda _s: NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_("https://platform.claude.com/settings/keys")),
            font_body,
        )
        help_setup = label("Setup token · With Claude Code installed, run this in Terminal, sign in, then paste the token here.")
        command = label("claude setup-token", NSFont.monospacedSystemFontOfSize_weight_(12, NSFontWeightRegular), pal["fg"])
        command.setSelectable_(True)

        def copy_command(sender):
            clipboard = NSPasteboard.generalPasteboard()
            clipboard.clearContents()
            clipboard.setString_forType_("claude setup-token", NSPasteboardTypeString)
            sender.setTitle_("Copied")

        copy = self._add_button(body, "Copy command", NSMakeRect(0, 0, 112, 28), copy_command, font_small)
        parent_label = label("Link to a subscription (optional)", font_title, pal["fg"])
        popup = _PopupButton.alloc().initWithPanel_frame_(self, NSMakeRect(x, 0, field_w, 28))
        popup.setControlSize_(0)
        popup.setFont_(font_body)
        popup.setAccessibilityLabel_("Use as API credit for")
        self._fill_parent_popup(popup, state["choices"], snap.get("identities") or {})
        popup.setTarget_(self._tramp(lambda _s: refresh()))
        popup.setAction_("act:")
        body.addSubview_(popup)
        parent_hint = label("")
        credit_hint = label(TOKEN_CREDIT_HINT)
        email_button = self._add_button(body, "", NSMakeRect(x, 0, field_w, 24), lambda _s: disclose("email"), font_small)
        email_button.setBordered_(False)
        email_button.setAlignment_(0)
        label_field = _TokenField.alloc().initWithFrame_(NSMakeRect(x, 0, field_w, 30))
        label_field.setPlaceholderString_("you@example.com")
        label_field.setAccessibilityLabel_("Email label (optional)")
        label_field.setFont_(font_body)
        label_field.cell().setUsesSingleLineMode_(True)
        body.addSubview_(label_field)
        email_hint = label("Leave blank to auto-name. Using an existing email updates that account’s token.")
        error = label("", color=pal["crit"])

        footer = _FillView.alloc().initWithColor_(pal["hairline"])
        root.addSubview_(footer)
        save_hint = _label("Saves to OpenSwap without switching accounts.", font_small, pal["muted"], NSMakeRect(x, 0, field_w, 18), align="center")
        root.addSubview_(save_hint)
        add = self._add_button(
            root, "Save token", NSMakeRect(x, 0, field_w, 32),
            lambda _s: self._submit_token(token_field, label_field, popup, error, add), font_title,
        )
        add.setControlSize_(0)
        add.setBezelColor_(pal["accent"])
        add.setKeyEquivalent_("\r")

        def refresh(clear_error=True):
            nonlocal last_kind
            if clear_error:
                self._token_error = ""
            current = token_entry_state(token_field.stringValue(), rows, kinds)
            if current["kind"] != last_kind:
                popup.selectItemAtIndex_(0)
            last_kind = current["kind"]
            item = popup.selectedItem()
            picked = item.representedObject() if item is not None else None
            linked = bool(current["show_parent"] and picked and picked[0])
            detect.setStringValue_(current["hint"])
            detect.setTextColor_(pal["crit"] if token_field.stringValue().strip() and not current["can_add"] else pal["muted"])
            parent_hint.setStringValue_(
                "Saved as API credit for the selected account. Auto-switch uses it only when no subscription has room."
                if linked else "Saved as a separate account you can switch to."
            )
            add.setTitle_("Save API credit" if linked else current["button"])
            add.setEnabled_(current["can_add"] and self._on_add_token is not None
                            and (not current["show_parent"] or item is not None))
            error.setStringValue_(self._token_error)
            help_button.setTitle_(("▾" if expanded["help"] else "▸") + " Where do I find a key or token?")
            email_button.setTitle_(("▾" if expanded["email"] else "▸") +
                                  (" Email label (set)" if label_field.stringValue().strip() else " Email label (optional)"))
            help_button.setAccessibilityExpanded_(expanded["help"])
            email_button.setAccessibilityExpanded_(expanded["email"])
            y = 14.0

            def place(view, *, height=None, width=field_w, left=x, gap=6, visible=True):
                nonlocal y
                view.setHidden_(not visible)
                if not visible:
                    return
                h = height
                if h is None:
                    h = float(int(view.cell().cellSizeForBounds_(NSMakeRect(0, 0, width, 10000)).height + 1))
                view.setFrame_(NSMakeRect(left, y, width, h))
                y += h + gap

            place(intro, gap=2)
            place(scope_hint, gap=6)
            place(subtitle, gap=10)
            place(token_label, gap=6)
            paste_button.setFrame_(NSMakeRect(x + field_w - 56, y, 56, 30))
            place(token_field, height=30, width=field_w - 64, gap=6)
            place(detect, gap=6)
            place(help_button, height=24, gap=12)
            place(help_api, visible=expanded["help"])
            place(console, height=28, gap=12, visible=expanded["help"])
            place(help_setup, visible=expanded["help"])
            copy.setHidden_(not expanded["help"])
            copy.setFrame_(NSMakeRect(x + field_w - 112, y, 112, 28))
            place(command, height=28, width=field_w - 120, gap=16, visible=expanded["help"])
            place(parent_label, visible=current["show_parent"])
            place(popup, height=28, visible=current["show_parent"])
            place(parent_hint, gap=10, visible=current["show_parent"])
            place(credit_hint, gap=12, visible=current["show_parent"])
            place(email_button, height=24, gap=6)
            place(label_field, height=30, visible=expanded["email"])
            place(email_hint, gap=10, visible=expanded["email"])
            place(error, gap=10, visible=bool(self._token_error))
            body_h = y + 6
            footer_h = 80
            available = self._available_panel_height() or 720
            visible_h = min(body_h, max(100, available - PAD - HEADER_H - footer_h))
            body.setFrame_(NSMakeRect(0, 0, PANEL_WIDTH, body_h))
            scroll.setFrame_(NSMakeRect(0, PAD + HEADER_H, PANEL_WIDTH, visible_h))
            footer_y = PAD + HEADER_H + visible_h
            footer.setFrame_(NSMakeRect(PAD, footer_y, inner_w, 1))
            add.setFrame_(NSMakeRect(x, footer_y + 12, field_w, 32))
            save_hint.setFrame_(NSMakeRect(x, footer_y + 50, field_w, 18))
            root.setFrame_(NSMakeRect(0, 0, PANEL_WIDTH, footer_y + footer_h))
            if self._popover is not None and self._controller is not None and self._controller.view() == root:
                self._popover.setContentSize_(root.frame().size)
            token_field.setNextKeyView_(paste_button)
            paste_button.setNextKeyView_(help_button)
            help_button.setNextKeyView_(console if expanded["help"] else popup if current["show_parent"] else email_button)
            console.setNextKeyView_(copy)
            copy.setNextKeyView_(popup if current["show_parent"] else email_button)
            popup.setNextKeyView_(email_button)
            email_button.setNextKeyView_(label_field if expanded["email"] else add)
            label_field.setNextKeyView_(add)
            add.setNextKeyView_(token_field)

        self._token_refresh = refresh
        self._token_watcher = _TextWatcher.alloc().initWithCallback_(refresh)
        self._token_watcher._cancel = self._show_main
        self._token_fields = (token_field, label_field)
        for field in self._token_fields:
            field.setDelegate_(self._token_watcher)
        refresh()
        return root

    @staticmethod
    def _fill_parent_popup(popup, choices, identities):
        popup.removeAllItems()
        for value, caption in choices:
            popup.addItemWithTitle_(caption)
            item = popup.lastItem()
            if item is not None:
                email, org = identities.get(value) or ("", "")
                item.setRepresentedObject_((value, str(email), str(org or "")))

    def _submit_token(self, token_field, label_field, popup, error_label, add):
        add.setEnabled_(False)
        snap = self._snapshot()
        rows = snap.get("accounts") or []
        state = token_entry_state(token_field.stringValue(), rows, snap.get("kinds") or {})
        if not state["can_add"] or self._on_add_token is None:
            return
        credit_for = None
        if state["show_parent"]:
            item = popup.selectedItem()
            if item is None:
                self._show_token_error(error_label, add, "Choose an account or Standalone API key.")
                return
            identities = snap.get("identities") or {}
            credit_for = parent_link_choice(
                item.representedObject() if item is not None else None, identities
            )
            if credit_for is STALE_PARENT:
                self._fill_parent_popup(popup, state["choices"], identities)
                popup.selectItemAtIndex_(-1)
                self._show_token_error(error_label, add, "The account list changed; pick the account again.")
                return
        add.setTitle_("Saving…")
        error = self._on_add_token(
            token_field.stringValue().strip(),
            label_field.stringValue().strip(),
            credit_for,
        )
        if error is not None:
            self._show_token_error(error_label, add, error)
            return
        token_field.setStringValue_("")
        self._token_notice = (
            "API credit saved. Your account is linked." if credit_for else
            f"{state['line']} saved. Select it below to switch."
        )
        self._show_main()

    def _show_token_error(self, error_label, add, message):
        self._token_error = message
        error_label.setStringValue_(message)
        if self._token_refresh is not None:
            self._token_refresh(clear_error=False)
            error_label.scrollRectToVisible_(error_label.bounds())
