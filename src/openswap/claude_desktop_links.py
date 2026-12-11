"""macOS browser returns for isolated Claude Desktop instances.

When Claude isn't the system claude:// handler, its Google login uses
ASWebAuthenticationSession (verified in Claude 3.6556.2). macOS then delivers
that session's callback to its originating process. Unbound external links
cannot establish an originating profile: ask once, never guess or broadcast.
"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from openswap import logging_config
from openswap.claude_desktop import APP_PATH, BUNDLE_ID, ClaudeDesktopError
from openswap.claude_desktop_signin import callback_link, fourcc, link_text

_logger = logging.getLogger("openswap")
# Never render native descriptions/userInfo: either can contain a callback URL.
_ERROR_DOMAINS = {"NSCocoaErrorDomain", "NSOSStatusErrorDomain", "NSPOSIXErrorDomain", "NSURLErrorDomain"}


def log_failure(stage, error=None):
    logging_config.log_failure("Claude sign-in links", stage, error)


OWNER_IDS = {"com.opensoft.openswap", "com.opensoft.openswap.dev"}
PREVIOUS_KEY = "ClaudeLinksPreviousApplication"
PAUSED_KEY = "ClaudeLinksPaused"
# Saved by earlier versions: a pause, usually left by a Claude takeover that is
# now claimed back, and the Claude version last claimed on. Dropping them
# retries one claim instead of waiting for Reconnect.
LEGACY_KEYS = ("ClaudeLinksPermissionPaused", "ClaudeLinksClaimedVersion")
MAX_AGE = 120
# How long Quit waits for macOS to answer a handler change before leaving the
# consent sheet to the user, and how often idle ownership is reconsidered.
RESTORE_TIMEOUT = 10
RECHECK = 5
# Long enough after a Claude launch for a slow cold start to register its scheme.
OWNERSHIP_CHECK = 30
# How long past the ownership check a handler macOS cannot name is waited out,
# such as while an app is replaced, before OpenSwap claims the links back.
UNKNOWN_OWNER_WAIT = 120
RESTORE_FAILED = "Could not restore Claude links. Open Claude once before signing in again."
RESTORE_REINSTALL = "Could not restore Claude links. Open Claude once to restore its link handling, or reinstall Claude."
RECONNECT_MENU = "click ••• next to a Claude profile in OpenSwap's Claude Desktop tab and choose Reconnect sign-in"
LATER = f"Later, you can also {RECONNECT_MENU}."
OWNERSHIP_LOST = ("Claude sign-ins and app connections from your browser now open in {app} instead of OpenSwap, "
                  "so they may open in the wrong Claude profile. Choose Reconnect to fix it. " + LATER)
PAUSED = "Automatic sign-in is paused. Choose Reconnect to let OpenSwap open Claude links again. " + LATER
SHARED_PAUSED = ("Automatic sign-in is paused, and more than one Claude profile is open, so a sign-in or app connection "
                 "may open in the wrong profile. Choose Reconnect to fix it. " + LATER)
SETUP_FAILED = "Could not set up automatic sign-in. Choose Reconnect to try again. " + LATER


def register_application(path):
    """Publish this bundle's URL claims before asking macOS to select it.

    Executing Contents/MacOS/OpenSwap directly (DEV, CLI and some login items)
    does not register the bundle with Launch Services. NSWorkspace's default
    handler request can otherwise fail without ever presenting consent.
    Registration makes the app a candidate; it does not change user defaults.
    """
    import ctypes as c

    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ls = c.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    create = cf.CFURLCreateFromFileSystemRepresentation
    create.argtypes = [c.c_void_p, c.c_char_p, c.c_long, c.c_bool]
    create.restype = c.c_void_p
    release = cf.CFRelease
    release.argtypes, release.restype = [c.c_void_p], None
    register = ls.LSRegisterURL
    register.argtypes, register.restype = [c.c_void_p, c.c_bool], c.c_int32
    raw = os.fsencode(path)
    url = create(None, raw, len(raw), True)
    if not url:
        log_failure("registration_url_failed")
        raise ClaudeDesktopError("macOS could not register OpenSwap for sign-in. Reopen OpenSwap and try again.")
    try:
        status = register(url, True)
        if status != 0:
            _logger.warning("Claude sign-in links: registration_failed osstatus=%d", status)
            raise ClaudeDesktopError("macOS could not register OpenSwap for sign-in. Reopen OpenSwap and try again.")
    finally:
        release(url)


def owns_system_handler():
    """Whether the system claude:// handler is this install's OpenSwap.app.

    Decided by the bundle this process runs from, not the process's main
    bundle, so the CLI and the app agree. The registered copy must stay alive
    to receive a cold-start URL event.
    """
    from openswap import bundle
    app = bundle.app_path()
    if app is None:
        return False
    try:
        from AppKit import NSWorkspace
        from Foundation import NSURL
        target = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("claude://"))
        return target is not None and Path(target.path()).resolve() == app.resolve()
    except Exception:
        return False


def restore_for_uninstall():
    """Undo only this install's registration before it is removed.

    False when there is nothing to undo, including when the handler to return
    links to is gone. Raises with the remedy when macOS refuses or never answers.
    """
    if not owns_system_handler():
        return False
    from Foundation import NSDate, NSRunLoop
    native = MacOSLinks(lambda _value: None, lambda: None)
    previous = native.previous()
    if not previous.is_dir():
        return False
    result = []
    try:
        native.set_handler(previous, result.append)
        deadline = time.monotonic() + RESTORE_TIMEOUT
        while not result and time.monotonic() < deadline:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        if not result or not result[0] or native.current() == native.application:
            raise ValueError
    except ClaudeDesktopError:
        raise
    except Exception:
        raise ClaudeDesktopError("Could not restore Claude links. Open Claude once to restore its link handling.") from None
    return True


def claude_link(value):
    """Bound all external input, including ordinary links passed through."""
    if link_text(value, strip=False) is None:
        return False
    try:
        return urlsplit(value).scheme == "claude"
    except ValueError:
        return False


# claude:// hosts and first path segments in Claude 7.37095.0's link handler;
# only these are named in the log.
ROUTE_HOSTS = frozenset({"claude.ai", "code", "cowork", "debug-handoff", "hotkey", "login", "preview",
                         "resume", "sable-otter", "simulator"})
ROUTE_SEGMENTS = frozenset({
    "", "admin-settings", "artifact", "chat", "claude-code-desktop", "code", "continue", "cowork", "create",
    "customize", "design", "directory", "epitaxy", "google-auth", "local_sessions", "magic-link",
    "mcp-auth-callback", "needs-input", "new", "project", "resume", "scheduled-task", "settings",
    "shared-artifact", "space", "sso-callback", "task", "tasks",
})


def link_route(value):
    """A short label for where a link points, safe to log.

    Recognized callbacks are named by kind only. Anything else is named by a
    known Claude host and a known first path segment; any other host or
    segment, which could be a token or ID, is "other".
    """
    try:
        _, kind = callback_link(value)
    except ClaudeDesktopError:
        try:
            parsed = urlsplit(value)
            host, segment = parsed.hostname, parsed.path.lstrip("/").split("/", 1)[0]
        except ValueError:
            return "unparsable"
        if host not in ROUTE_HOSTS:
            return "other"
        return f"{host}/{segment if segment in ROUTE_SEGMENTS else 'other'}"
    if kind == "connector":
        return "connector_sdk" if urlsplit(value).path == "/mcp-auth-callback/sdk" else "connector"
    return kind


def ordinary_link(value):
    """Neither a recognized callback nor an unknown auth route, which is never forwarded."""
    try:
        callback_link(value)
    except ClaudeDesktopError:
        parsed = urlsplit(value)
        route = unquote(parsed.netloc + parsed.path).lower()
        return not any(part in route for part in ("auth", "login", "callback", "magic-link"))
    return False


def ownership_lost(*, held, ended, changing, needed, current, application, waited):
    """True when a held handler was taken over while profiles still need it,
    False when there is nothing to report, None when the check cannot run yet.

    An owner macOS cannot name is waited out until ``waited``, then goes to the
    claim check. Only reports; the caller decides whether to ask for the handler back.
    """
    if ended:
        return False
    if changing:
        return None
    if not held or needed is False:
        return False
    if needed is None:
        return None
    try:
        owner = current()
    except Exception:
        owner = None
    if owner is None:
        return True if waited else None
    return owner != application


def claim_step(*, current, application, claude, held, reconnecting, paused, noticed, shared, pending):
    """What the post-launch check does: "held", "claim", "lost", "wait",
    "notice" or "paused".

    Claude registers its links at every launch, so a handler held in this
    process and taken by Claude (``claude``) is claimed back. Taken by another
    app it is lost, and only Reconnect sign-in claims again, since that app may
    be a link router the user chose. An owner macOS can't name waits while the
    ownership check is ``pending``, then is claimed back: no app holds the
    links to contend for them. A pause never claims.
    It is explained once per run, and again when ``shared``: a second Claude
    instance opened since the last check, so a link can reach the wrong profile.
    """
    if current == application:
        return "held"
    if paused:
        return "notice" if shared or not noticed else "paused"
    if held and not reconnecting and not claude:
        if current is None:
            return "wait" if pending else "claim"
        return "lost"
    return "claim"


def claim_outcome(*, ok, owner, application, claude, pending):
    """How a claim ends: "held", "taken" or "failed".

    A claim macOS applied is held even when it reports failure. Claude
    registering while a granted claim was in flight is one more takeover,
    "taken", which a pending launch check claims back. With no check left to do
    that it fails, so links never stay with Claude unannounced.
    """
    if owner == application:
        return "held"
    if not ok:
        return "failed"
    return "taken" if claude and pending else "failed"


class MacOSLinks:
    """Native plumbing; completion handlers only enqueue results, never show UI."""
    def __init__(self, receive, launched):
        from AppKit import NSWorkspace, NSWorkspaceDidLaunchApplicationNotification, NSWorkspaceApplicationKey
        from Foundation import NSAppleEventManager, NSBundle, NSObject, NSUserDefaults

        self.workspace = NSWorkspace.sharedWorkspace()
        bundle = NSBundle.mainBundle()
        if bundle.bundleIdentifier() not in OWNER_IDS:
            raise ClaudeDesktopError("Automatic sign-in needs the OpenSwap app. Open the installed app and try again.")
        self.application = Path(bundle.bundlePath()).resolve()
        self.defaults = NSUserDefaults.standardUserDefaults()
        for key in LEGACY_KEYS:
            self.defaults.removeObjectForKey_(key)

        # Define once per process; retaining the receiver also retains callbacks.
        global _Receiver
        if "_Receiver" not in globals():
            class _Receiver(NSObject):
                def handleEvent_withReplyEvent_(self, event, reply):
                    try:
                        self.receive(event.paramDescriptorForKeyword_(fourcc("----")).stringValue())
                    except Exception:
                        pass  # never allow native exceptions to print a credential

                def applicationLaunched_(self, note):
                    app = note.userInfo().get(NSWorkspaceApplicationKey)
                    if app is not None and app.bundleIdentifier() == BUNDLE_ID:
                        self.launched()

        self.receiver = _Receiver.alloc().init()
        self.receiver.receive, self.receiver.launched = receive, launched
        NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
            self.receiver, "handleEvent:withReplyEvent:", fourcc("GURL"), fourcc("GURL"))
        self.workspace.notificationCenter().addObserver_selector_name_object_(
            self.receiver, "applicationLaunched:", NSWorkspaceDidLaunchApplicationNotification, None)

    def current(self):
        from Foundation import NSURL
        value = self.workspace.URLForApplicationToOpenURL_(NSURL.URLWithString_("claude://"))
        return Path(value.path()).resolve() if value else None

    def is_claude(self, path):
        from Foundation import NSBundle
        bundle = NSBundle.bundleWithPath_(str(path)) if path else None
        return bundle is not None and bundle.bundleIdentifier() == BUNDLE_ID

    def previous(self):
        from Foundation import NSBundle
        raw = self.defaults.stringForKey_(PREVIOUS_KEY)
        path = Path(raw) if raw and len(raw) < 4096 else APP_PATH
        bundle = NSBundle.bundleWithPath_(str(path)) if path.is_absolute() and path.suffix == ".app" else None
        # Never form a forwarding loop with another OpenSwap build.
        if bundle is None or bundle.bundleIdentifier() in OWNER_IDS:
            return APP_PATH
        return path.resolve()

    def remember(self, path):
        from Foundation import NSBundle
        bundle = NSBundle.bundleWithPath_(str(path)) if path else None
        if bundle is not None and bundle.bundleIdentifier() not in OWNER_IDS:
            self.defaults.setObject_forKey_(str(path), PREVIOUS_KEY)

    def paused(self):
        return self.defaults.boolForKey_(PAUSED_KEY)

    def pause(self, value):
        self.defaults.setBool_forKey_(value, PAUSED_KEY)

    def instances(self):
        from AppKit import NSRunningApplication
        running = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
        return frozenset(app.processIdentifier() for app in running if not app.isTerminated())

    def set_handler(self, path, completed):
        from Foundation import NSURL
        restoring = Path(path).resolve() != self.application
        try:
            register_application(path)
        except ClaudeDesktopError:
            if not restoring:
                raise
            raise ClaudeDesktopError(RESTORE_REINSTALL) from None
        candidates = self.workspace.URLsForApplicationsToOpenURL_(NSURL.URLWithString_("claude://")) or []
        if Path(path).resolve() not in {Path(url.path()).resolve() for url in candidates}:
            # Launch Services records temporary bundles but excludes them from
            # URL binding. LSRegisterURL can return success in that case.
            _logger.warning("Claude sign-in links: handler_ineligible restoring=%s", restoring)
            if not restoring:
                raise ClaudeDesktopError(f"Move OpenSwap to Applications, reopen it, then {RECONNECT_MENU}.")
            raise ClaudeDesktopError(RESTORE_REINSTALL)
        def answered(error):
            if error is not None:
                try:
                    domain, code = error.domain(), error.code()
                    domain = domain if domain in _ERROR_DOMAINS else "other"
                    code = code if isinstance(code, int) else "unknown"
                    _logger.warning("Claude sign-in links: macos_handler_failed restoring=%s domain=%s code=%s",
                                    restoring, domain, code)
                except Exception as exc:
                    log_failure("macos_error_metadata_unavailable", exc)
            completed(error is None)

        self.workspace.setDefaultApplicationAtURL_toOpenURLsWithScheme_completionHandler_(
            NSURL.fileURLWithPath_(str(path)), "claude", answered)

    def forward(self, value):
        from AppKit import NSWorkspaceOpenConfiguration
        from Foundation import NSURL
        # Explicit application: using the shared scheme again would recurse.
        self.workspace.openURLs_withApplicationAtURL_configuration_completionHandler_(
            [NSURL.URLWithString_(value)], NSURL.fileURLWithPath_(str(self.previous())),
            NSWorkspaceOpenConfiguration.configuration(), None)


class DesktopSignInLinks:
    """Main-thread coordinator. No login links leave bounded, expiring memory."""
    def __init__(self, *, enabled, receive_signin, show_error, needed=lambda: True,
                 native_factory=MacOSLinks, clock=time.monotonic):
        self.enabled, self.receive_signin, self.show_error = enabled, receive_signin, show_error
        self.needed = needed
        self.clock = clock
        self.events = queue.Queue(maxsize=8)
        self.completions = queue.SimpleQueue()
        self.seen = {}
        self.prepare_at = None
        self.changing = False
        self.stopping = False
        self.dispatching = False
        self.restore_callbacks = []
        self.restore_deadline = None
        # An explicit restore (Quit or disable) is waiting on the handler
        # change; a background handback fails quietly.
        self.explicit = False
        # Quit's restore has finished: no further request or alert this run.
        self.closed = False
        # Whether this app is the handler: unknown until checked, then tracked
        # through its own claims and restores.
        self.held = None
        # Handed back because no profile needed links; claims again once one does.
        self.released = False
        self.recheck_at = 0.0
        self.verify_at = None
        # Reconnect sign-in asked for the next claim; kept until a claim runs,
        # a pause cancels it, or a quit or disable clears it.
        self.reconnecting = False
        # This run told the user why automatic sign-in is paused.
        self.noticed = False
        # Claude processes open at the last pause check or notice. Fewer than
        # two of them still open beside others means a second Claude opened.
        self.last_instances = frozenset()
        self._needed_error = None
        self.native = native_factory(self.receive, self.launched)

    def receive(self, value):
        if not claude_link(value):
            return
        try:
            self.events.put_nowait((self.clock(), value))
        except queue.Full:
            _logger.info("Claude sign-in links: link_dropped reason=queue_full route=%s", link_route(value))

    def _needed(self):
        """True, False, or None when the store cannot say; only False releases."""
        try:
            needed = bool(self.needed())
        except Exception as exc:
            signature = (type(exc), exc.errno if isinstance(exc, OSError) else None)
            if signature != self._needed_error:
                log_failure("profile_store_unavailable", exc)
                self._needed_error = signature
            return None
        self._needed_error = None
        return needed

    def launched(self):
        # Claude registers its scheme during startup. Wait for that registration
        # before requesting ownership, including when a Dock shortcut starts it.
        if self.enabled() and self._needed() and not self.stopping:
            self.released = False
            self.prepare_at = self.clock() + 2
            self.verify_at = self.clock() + OWNERSHIP_CHECK

    def prepare(self, *, retry=False):
        self.stopping = self.closed = False
        if retry:
            _logger.info("Claude sign-in links: reconnect_requested")
            self.native.pause(False)
            self.reconnecting = True
        self.launched()

    def _claim(self):
        if not self.enabled() or not self._needed() or self.stopping:
            return
        reconnecting, self.reconnecting = self.reconnecting, False
        paused = self.native.paused()
        current = self.native.current()
        instances = self.native.instances() if paused else frozenset()
        shared = len(instances) > 1 and len(instances & self.last_instances) < 2
        self.last_instances = instances
        claude = self.native.is_claude(current)
        step = claim_step(current=current, application=self.native.application, claude=claude, held=self.held,
                          reconnecting=reconnecting, paused=paused, noticed=self.noticed, shared=shared,
                          pending=self.verify_at is not None)
        _logger.info("Claude sign-in links: claim_decision=%s reconnect=%s paused=%s shared=%s claude=%s",
                     step, reconnecting, paused, shared, claude)
        if step == "held":
            self.held = True
            if paused:
                self.native.pause(False)
        elif step == "lost":
            self._lost(current)
        elif step == "notice" and shared:
            self._notice(SHARED_PAUSED, "permission_paused_shared")
        elif step == "notice":
            self._notice(PAUSED, "permission_paused")
        if step != "claim":
            return
        self.held = False
        self.native.remember(current)
        # Denial, a crash during the OS prompt, or an uncertain result pauses
        # subsequent requests. Only an explicit Reconnect action retries it.
        self.native.pause(True)
        self.changing = True
        try:
            self.native.set_handler(self.native.application, lambda ok: self.completions.put(("claim", ok)))
        except ClaudeDesktopError as exc:
            log_failure("claim_request_failed", exc)
            self.changing = False
            self._notice(str(exc), "setup_failed", reconnect=False)
        except Exception as exc:
            log_failure("claim_request_failed", exc)
            self.completions.put(("claim", False))

    def restore(self, completed=None):
        """Quit or disable: hand the handler back; queued callbacks are dropped."""
        if self.closed:
            if completed:
                completed()
            return
        self.stopping = self.explicit = True
        self.prepare_at = None
        self.reconnecting = False
        self._sift(keep_callbacks=False)
        if completed:
            self.restore_callbacks.append(completed)
            self.restore_deadline = self.clock() + RESTORE_TIMEOUT
        self._hand_back()

    def _hand_back(self):
        if self.changing:
            return  # a pending grant must be undone before quitting/disabling
        try:
            if self.native.current() != self.native.application:
                self.held = False
            elif (previous := self.native.previous()).is_dir():
                self.changing = True
                self.native.set_handler(previous, lambda ok: self.completions.put(("restore", ok)))
                return
            # A previous handler that is gone leaves nothing to restore to.
        except ClaudeDesktopError as exc:
            log_failure("restore_request_failed", exc)
            self.changing = False
            self._restore_failed(str(exc))
        except Exception as exc:
            log_failure("restore_request_failed", exc)
            self.changing = False
            self._restore_failed(RESTORE_FAILED)
        self._restored()

    def _restore_failed(self, message):
        if self.explicit:
            self.show_error(message)

    def _restored(self):
        self.restore_deadline = None
        self.explicit = False
        callbacks, self.restore_callbacks = self.restore_callbacks, []
        if callbacks:
            self.closed = True
        for callback in callbacks:
            callback()

    def _recheck(self):
        """Hand the handler back while no profile needs links; take it again when one does.

        A Reconnect that could not claim yet claims once the profile store
        answers, or says it could not.
        """
        if self.changing or self.stopping:
            return
        if self.reconnecting and self.prepare_at is None:
            needed = self._needed() if self.enabled() else False
            if needed is None:
                self.reconnecting = False
                log_failure("reconnect_profile_store_unavailable")
                self.show_error(SETUP_FAILED, reconnect=self.reconnect)
                return
            if needed:
                self.launched()
                return
        if self.held is False and not self.released:
            return
        needed = self._needed() if self.enabled() else False
        if needed is None:
            return
        if needed:
            if self.released:
                self.launched()
            return
        if self.released:
            return  # one attempt per release: never re-prompt on a refusal
        if self.held is None:
            try:
                self.held = self.native.current() == self.native.application
            except Exception:
                return
        if self.held:
            self.released = True
            self._hand_back()

    def _verify(self):
        """Hand a takeover of the held handler to the claim check, which claims it back or reports it."""
        enabled = self.enabled()
        lost = ownership_lost(held=self.held, ended=self.stopping or self.released or not enabled,
                              changing=self.changing or self.reconnecting,
                              needed=self._needed() if enabled else False,
                              current=self.native.current, application=self.native.application,
                              waited=self.clock() >= self.verify_at + UNKNOWN_OWNER_WAIT)
        if lost is None:
            return
        self.verify_at = None
        if lost:
            self._check_claim()

    def _check_claim(self):
        try:
            self._claim()
        except Exception as exc:
            log_failure("setup_failed", exc)
            self.show_error(SETUP_FAILED, reconnect=self.reconnect)

    def _lost(self, owner):
        self.held = False
        self.reconnecting = False
        self.native.pause(True)
        self._notice(OWNERSHIP_LOST.format(app=owner.stem), "handler_ownership_lost")

    def reconnect(self):
        self.prepare(retry=True)

    def _notice(self, message, reason, *, reconnect=True):
        self.noticed = True
        self.last_instances = self.native.instances()
        log_failure(reason)
        if reconnect:
            self.show_error(message, reconnect=self.reconnect)
        else:
            self.show_error(message)

    def _sift(self, *, keep_callbacks):
        """Forward ordinary links now; callbacks expire, or all go when not kept.

        Ordinary links are not credentials and never wait on a pending handler
        change, so a handback stalled on its consent sheet cannot age them out.
        """
        live = []
        for _ in range(8):
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                break
            if self.clock() - item[0] > MAX_AGE:
                _logger.info("Claude sign-in links: link_expired route=%s", link_route(item[1]))
                continue
            if ordinary_link(item[1]):
                try:
                    self.native.forward(item[1])
                except Exception as exc:
                    log_failure("forward_failed", exc)
                    self.show_error("Could not open the Claude link. Start again from the intended profile.")
                else:
                    _logger.info("Claude sign-in links: link_forwarded route=%s", link_route(item[1]))
            elif keep_callbacks:
                live.append(item)
            else:
                _logger.info("Claude sign-in links: link_dropped route=%s", link_route(item[1]))
        for item in live:
            try:
                self.events.put_nowait(item)
            except queue.Full:
                break

    def poll(self, *, idle=True):
        try:
            operation, ok = self.completions.get_nowait()
        except queue.Empty:
            pass
        else:
            self.changing = False
            if operation == "claim":
                try:
                    owner = self.native.current()
                    outcome = claim_outcome(ok=ok, owner=owner, application=self.native.application,
                                            claude=self.native.is_claude(owner),
                                            pending=self.prepare_at is not None or self.verify_at is not None)
                    if ok and outcome == "failed":
                        log_failure("claim_handler_mismatch")
                except Exception as exc:
                    log_failure("claim_verification_failed", exc)
                    outcome = "failed"
                _logger.info("Claude sign-in links: claim_completed success=%s taken_by_claude=%s",
                             outcome == "held", outcome == "taken")
                self.held = outcome != "failed"
                self.native.pause(not self.held)
                if self.stopping or not self.enabled():
                    self.restore()
                elif not self.held:
                    self._notice(PAUSED, "permission_paused")
            else:
                _logger.info("Claude sign-in links: restore_completed success=%s", ok)
                if ok:
                    self.held = False
                else:
                    self._restore_failed(RESTORE_FAILED)
                self._restored()
        if self.restore_callbacks and self.restore_deadline is not None and self.clock() >= self.restore_deadline:
            # The consent sheet stays with the user; Quit cannot wait on it.
            log_failure("restore_timed_out")
            self.changing = False
            self._restored()
        if self.clock() >= self.recheck_at:
            self.recheck_at = self.clock() + RECHECK
            self._recheck()
        if self.prepare_at is not None and self.clock() >= self.prepare_at and not self.changing:
            self.prepare_at = None
            self._check_claim()
        if self.verify_at is not None and self.clock() >= self.verify_at:
            self._verify()
        # Discard old queued credentials even while another operation is busy.
        self._sift(keep_callbacks=True)
        if not idle or self.changing or self.dispatching:
            return
        try:
            received, value = self.events.get_nowait()
        except queue.Empty:
            return
        now = self.clock()
        try:
            # An unrecognized auth route is never sent to an arbitrary profile.
            try:
                callback_link(value)
            except ClaudeDesktopError:
                _logger.warning("Claude sign-in links: callback_unsupported route=%s", link_route(value))
                self.show_error("This Claude link is not supported. Start again from the intended Claude profile.")
                return
            # One-time callbacks are deduplicated; ordinary links were forwarded by the sift.
            self.seen = {key: at for key, at in self.seen.items() if now - at < MAX_AGE}
            digest = hashlib.sha256(value.encode("ascii")).digest()
            if digest in self.seen:
                _logger.info("Claude sign-in links: link_duplicate route=%s", link_route(value))
                return
            self.seen[digest] = now
            if not self.enabled() or self.stopping:
                log_failure("callback_while_disabled")
                self.show_error("Open the Claude Desktop tab and start again from the intended profile.")
                return
            _logger.info("Claude sign-in links: link_received route=%s", link_route(value))
            self.dispatching = True
            try:
                self.receive_signin(value, lambda: self.clock() - received <= MAX_AGE)
            finally:
                self.dispatching = False
        except Exception as exc:
            log_failure("callback_dispatch_failed", exc)
            self.show_error("Could not open the Claude link. Start again from the intended profile.")
