"""The Remote tasks setup in the setup window: the menu bar's front end for the guided steps.

Pairing still asks in dialogs (the pasted command, or Connect's "Finish in
your browser…"); every step after it is a page of ``menubar_wizard``'s
window. The steps themselves are ``guided_setup``'s and run on a worker
thread; :class:`WindowPrompts` hands each question to the UI thread, which
draws its page (``window_page``, plain data) and answers once a button says
so. No AppKit here.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

from openswap import printer
from openswap.setup_wizard import ACTION_CLOSE
from openswap.worker import cli, guided_setup
from openswap.worker.guided_setup import Readiness, SetupClosed, ThreadedPrompts

ACTION_CONTINUE = "continue"
ACTION_SKIP = "skip"
ACTION_YES = "yes"
ACTION_NO = "no"
ACTION_DONE = "done"
ACTION_ADD_FOLDER = "add_folder"
# On a page that shows work going on: stop it, or close the window and let it go on.
ACTION_STOP = "stop"
ACTION_HIDE = "hide"

WORKER_BODY = "The worker runs in the background on this Mac and starts the tasks you send it from OpenTag."
FOLDERS_BODY = ("Tasks can only work in these folders, each in its own copy (a git worktree) so your "
                "files aren't touched, except folders that work in the folder itself.")
LIVE_OFF = "Turn on Live tasks in Settings → Remote when you're ready. Until then no task runs on this Mac."
LIVE_UNSUPPORTED = "Tasks need a Mac with Apple silicon, so none run on this Mac."
SIGN_IN_NOTE = ("A shell command in a Claude task can read or replace that account's own sign-in "
                "(macOS can't run Claude Code's sandbox inside OpenSwap's).")
SET_UP = "Remote tasks are set up"
ALMOST = "Almost done"
# One per ``guided_setup.WINDOW_STEPS``: the summary's only held page is its failure.
STEP_TITLES = ("Start the worker", "Choose the account for tasks", "Choose folders for tasks",
               "Turn on live tasks", ALMOST)
MODE_TITLE = "Choose what tasks may do"
PAGE_FAILED = (f"{printer.MARK_BAD} Setup stopped: its window couldn't show the next step. "
               "Try again from Settings → Remote.")

# The questions that draw a window page; the rest (pairing) stay dialogs.
_PAGES = frozenset({"confirm", "pick", "check_folders", "done", "hold", "offer"})
_CLOSE = {"title": "Close Setup", "action": ACTION_CLOSE}


def _note(line: str) -> dict:
    return {"kind": "note", "text": line, "tone": "warning" if line.startswith(printer.MARK_BAD) else "muted"}


def _button(title: str, action: str, enabled: bool = True) -> dict:
    return {"title": title, "action": action, "enabled": enabled}


def window_page(step: int, call: str, args: tuple, view: dict, notes) -> dict:
    """The page for a step's question: ``call`` is the Prompts method, ``view`` the owner's picks so far.

    ``view`` holds ``selected`` (the account row, or None), ``checked`` (one
    bool per folder row, then per added folder) and ``added`` (the folders
    added with Add Folder…).
    """
    rows = [_note(line) for line in notes]
    page = {
        "title": STEP_TITLES[step],
        "body": None,
        "rows": rows,
        "primary": _button("Continue", ACTION_CONTINUE),
        "secondary": None,
        "skip": {"title": "Skip", "action": ACTION_SKIP},
        "back": False,
        "leading": _CLOSE,
        "progress": (step + 1, len(guided_setup.WINDOW_STEPS)),
    }
    if call == "offer":
        page.update(args[0], rows=[*rows, *args[0]["rows"]])
    elif call == "confirm" and args[0] == guided_setup.WORKER_OFFER:
        page["body"] = WORKER_BODY
        page["primary"] = _button("Start worker", ACTION_YES)
    elif call == "confirm":
        page["body"] = args[0]
        page["primary"] = _button("Yes", ACTION_YES)
        page["skip"] = {"title": "No", "action": ACTION_NO}
    elif call == "pick":
        question, options = args
        page["body"] = question
        if guided_setup.WINDOW_STEPS[step][0] == "live_tasks":
            page["title"] = MODE_TITLE
        rows.append({"kind": "choices", "multiple": False, "items": [
            {"title": title, **({"detail": detail[0]} if detail else {}),
             "selected": index == view["selected"], "action": f"select:{index}"}
            for index, (title, *detail) in enumerate((option,) if isinstance(option, str) else option
                                                     for option in options)
        ]})
        page["primary"] = _button("Continue", ACTION_CONTINUE, view["selected"] is not None)
    elif call == "check_folders":
        options = [*args[0], *((cli.display_path(folder), "") for folder in view["added"])]
        page["body"] = FOLDERS_BODY
        rows.append({"kind": "choices", "multiple": True, "items": [
            {"title": label, "detail": note, "selected": view["checked"][index], "action": f"toggle:{index}"}
            for index, (label, note) in enumerate(options)
        ]})
        rows.append({"kind": "actions", "items": [_button("Add Folder…", ACTION_ADD_FOLDER)]})
    elif call == "hold":
        page["skip"] = None
    return page


def _worker_row(state: Readiness) -> tuple[bool | None, str]:
    if guided_setup.settling(state):
        return None, "connecting…"
    if state.worker == "running":
        return {"revoked": (False, "removed in OpenTag"),
                "expired": (False, "pairing expired")}.get(
            state.connection, (False, "paused") if state.paused else (True, "running"))
    return False, "on but not running" if state.worker == "stopped" else "off"


def done_page(state: Readiness) -> dict:
    """The last page: a ✓/✗ checklist, then one line per gap naming the Settings → Remote control."""
    worker_ok, worker = _worker_row(state)
    live = state.execution == "live" and not state.unchecked
    items = [
        ("Worker", worker, worker_ok),
        ("Account", state.account or "none", state.account is not None),
        ("Folders", ", ".join(state.readable) or "none",
         False if state.refused else True if state.readable else None),
        ("Live tasks", "on" if live else "off", True if live else None),
    ]
    lines = [f"{line[0].upper()}{line[1:]}." for line in state.settings_missing]
    if not state.supported:
        lines.append(LIVE_UNSUPPORTED)
    elif not live and state.account is not None:
        lines.append(LIVE_OFF)
    lines += [f'{printer.MARK_BAD} "{workspace_id}" is blocked. {guided_setup.workspace_message(code, gui=True)}'
              for workspace_id, code in state.refused]
    if state.provider == "claude" and state.permission_override == "follow":
        lines.append(SIGN_IN_NOTE)
    return {
        "title": SET_UP if not state.settings_missing and live else ALMOST,
        "body": None,
        "rows": [{"kind": "summary", "items": items}, *(_note(line) for line in lines)],
        "primary": _button("Done", ACTION_DONE),
        "secondary": None,
        "skip": None,
        "back": False,
        "progress": (len(guided_setup.WINDOW_STEPS), len(guided_setup.WINDOW_STEPS)),
    }


def _answer(call: str, action: str, view: dict):
    """What a finishing button answers to ``call``; ``_IGNORED`` when it finishes nothing."""
    if call in ("confirm", "offer") and action in (ACTION_YES, ACTION_NO, ACTION_SKIP):
        return action == ACTION_YES
    if action == ACTION_SKIP and call in ("pick", "check_folders"):
        return None
    if call == "pick" and action == ACTION_CONTINUE and view["selected"] is not None:
        return view["selected"]
    if call == "check_folders" and action == ACTION_CONTINUE:
        count = len(view["checked"]) - len(view["added"])
        return ([index for index in range(count) if view["checked"][index]]
                + [folder for index, folder in enumerate(view["added"]) if view["checked"][count + index]])
    if (call, action) in (("hold", ACTION_CONTINUE), ("done", ACTION_DONE)):
        return None
    return _IGNORED


_IGNORED = object()


class WindowPrompts(ThreadedPrompts):
    """The guided steps as setup window pages; pairing stays in ``dialogs``.

    The worker thread calls the Prompts methods. ``serve()`` (the menu bar's
    timer, UI thread) draws the page a question waits on with
    ``window.show``; the window's buttons come back through ``answer`` (UI
    thread), which redraws in place for a selection and wakes the worker
    thread for a finishing button. Lines said during a step are shown on its
    page; a step that ends with a line to read (a failure, or the folder
    results) holds its page with Continue before the next step. A page that
    can't be drawn ends the run, and what is left to say shows in a dialog.
    ``choose_folder()`` opens the native folder chooser (UI thread) and
    returns a path or None. ``folders_locked`` is True while the folder step
    may write the folders it read (Settings' folder buttons wait).

    ``working()`` shows a page while the setup thread works, with one button
    to stop it. A page that goes on in the ``background`` can be closed: the
    work continues, ``hidden`` says nobody is looking, and ``front()`` shows
    it again. ``notice`` is then the (title, text) of a notification for the
    app to send once the run has finished. ``alone`` is a run of one step
    from Settings, which shows no step dots.
    """

    gui = True

    def __init__(self, dialogs, window, choose_folder, *, alone: bool = False):
        super().__init__(dialogs)
        self.alone = alone
        self.hidden = False
        self.notice: tuple[str, str] | None = None
        self._work: dict | None = None
        self._window = window
        self._choose_folder = choose_folder
        self._notes: list[str] = []
        self._step: int | None = None
        self._asked: str | None = None
        self._skipped = False
        self._closed = False
        self._failed = False
        self._paged = False
        self._ending = False
        self.folders_locked = False
        self._showing: dict | None = None
        self._view: dict = {}
        self._last: dict | None = None

    # ---- the worker thread --------------------------------------------------
    def say(self, text: str) -> None:
        with self._lock:
            self._notes.append(text)

    def section(self, title: str) -> None:
        self._hold()
        step = next(index for index, (_name, header, _next) in enumerate(guided_setup.WINDOW_STEPS)
                    if header == title)
        with self._lock:
            if self._paged:
                self._notes = []  # the first page drawn keeps what pairing said
            self._step, self._asked, self._skipped = step, None, False

    def confirm(self, question: str, *, default: bool = True) -> bool | None:
        return self._call("confirm", question, default=default)

    def pick(self, question: str, options, *, default: int | None = None) -> int | None:
        return self._call("pick", question, list(options), default=default)

    def check_folders(self, options, checked):
        return self._call("check_folders", list(options), list(checked))

    def offer(self, page: dict) -> bool:
        """A step's own page (title, body, rows, primary, skip): True for its primary button."""
        return self._call("offer", page)

    def done(self, state: Readiness) -> None:
        self._call("done", state)

    @contextmanager
    def working(self, page: dict, *, on_stop, background: bool = False):
        """Show ``page`` while the setup thread works in the ``with`` block; yields a function that replaces it.

        ``on_stop`` (UI thread) runs when the owner presses the page's stop
        button, or closes the window on work that can't go on without it.
        """
        work = {"page": page, "on_stop": on_stop, "background": background, "drawn": None, "stopping": False,
                "ended": threading.Event()}

        def update(new: dict) -> None:
            with self._lock:
                work["page"] = new

        with self._lock:
            self._work = work
        try:
            yield update
        finally:
            with self._lock:
                self._work = None
            work["ended"].set()

    def quit(self, timeout: float = 5) -> None:
        """The app quits (UI thread): stop work that can't go on without it, and wait until it let go of its account."""
        with self._lock:
            work = self._work
        if work is None or work["background"] or work["on_stop"] is None:
            return
        self._closed = True
        work["on_stop"]()
        work["ended"].wait(timeout)

    @contextmanager
    def changing_folders(self):
        self.folders_locked = True
        try:
            yield
        finally:
            self.folders_locked = False

    def flush(self) -> None:
        """At the end: what is left to say, on a page to dismiss (in a dialog before any step or after a failed page)."""
        if self._step is None or self._failed:
            super().flush()
            return
        self._ending = True
        try:
            self._hold(always=True)
        except SetupClosed:
            pass

    def waiting(self, title, message, *, cancel):
        self._to_dialogs()
        return super().waiting(title, message, cancel=cancel)

    def _to_dialogs(self) -> None:
        with self._lock:
            for line in self._notes:
                self._dialogs.say(line)
            self._notes = []

    def _call(self, name: str, *args, **kwargs):
        if name not in _PAGES:
            self._to_dialogs()
            return super()._call(name, *args, **kwargs)
        self._asked = name
        try:
            return super()._call(name, *args, **kwargs)
        finally:
            with self._lock:
                if not self._failed:
                    self._notes = []

    def _hold(self, *, always: bool = False) -> None:
        """Before the next step: show what the last one said, unless the owner skipped it.

        ``always`` (the end of the run): show any line left, skipped or not.
        """
        with self._lock:
            read = self._step is not None and self._notes and not self._closed and (always or (
                not self._skipped and (self._asked == "check_folders"
                                       or any(not line.startswith(printer.MARK_OK) for line in self._notes))))
        if read:
            self._call("hold")

    # ---- the UI thread ------------------------------------------------------
    def serve(self) -> None:
        with self._lock:
            request = self._pending
            if request is not None and request["call"][0] in _PAGES:
                self._pending = None
            else:
                request = None
        if request is None:
            super().serve()
            self._serve_work()
            return
        if self._closed or self._failed:
            request["closed"] = True
            request["done"].set()
            return
        name, args, kwargs = request["call"]
        self._showing = request
        self._view = {"selected": kwargs.get("default"), "added": [],
                      "checked": list(args[1]) if name == "check_folders" else []}
        if self._draw(self._window.show):
            with self._lock:
                self._paged = True

    def _serve_work(self) -> None:
        """Draw the working page when it changed (not while the owner has it closed)."""
        with self._lock:
            work = self._work
            page = None if work is None else work["page"]
        if work is None or page == work["drawn"] or self.hidden or self._closed or self._failed:
            return
        first, work["drawn"] = work["drawn"] is None, page
        self._draw(self._window.show if first else self._window.render, busy=work["stopping"])

    def _page(self) -> dict:
        page = self._shown_page()
        if self.alone:
            page["progress"] = None
            if self._ending and self._showing is not None:
                # The run's last page: nothing to continue to, and one way out.
                page.update(primary=_button("Done", ACTION_CONTINUE), leading=None)
        return page

    def _shown_page(self) -> dict:
        if self._showing is None:
            with self._lock:
                work, step = self._work, self._step
            if work is None:
                return dict(self._last or {})  # the work just ended: its page stays until the next one
            page = window_page(step, "offer", ({"skip": None, **work["page"]},), {}, [])
            if work["stopping"] and page["leading"] is not None:
                page["leading"] = {**page["leading"], "title": "Stopping…", "action": None}
            return page
        name, args, _kwargs = self._showing["call"]
        if name == "done":
            return done_page(args[0])
        with self._lock:
            notes, step = list(self._notes), self._step
        return window_page(step, name, args, self._view, notes)

    def _draw(self, draw, **extra) -> bool:
        """Draw the page shown; a failure ends the run (``_fail``) instead of leaving its question waiting."""
        try:
            self._last = {**self._page(), **extra}
            draw(self._last)
        except Exception:
            self._fail()
            return False
        return True

    def _fail(self) -> None:
        self._failed = True
        request, self._showing = self._showing, None
        with self._lock:
            self._notes.append(PAGE_FAILED)
        if request is not None:
            request["closed"] = True
            request["done"].set()
        self._window.close()

    def answer(self, action: str) -> None:
        """A window button (``ACTION_*``, ``select:<row>``, ``toggle:<row>``)."""
        request = self._showing
        if request is None and self._answer_work(action):
            return
        if action == ACTION_CLOSE:
            self.close()
            return
        if request is None:
            return
        name = request["call"][0]
        kind, _, row = action.partition(":")
        if kind == "select":
            self._view["selected"] = int(row)
        elif kind == "toggle":
            self._view["checked"][int(row)] = not self._view["checked"][int(row)]
        elif action == ACTION_ADD_FOLDER:
            folder = self._choose_folder()
            if not folder:
                return
            self._view["added"].append(str(folder))
            self._view["checked"].append(True)
        else:
            result = _answer(name, action, self._view)
            if result is _IGNORED:
                return
            if name == "done":
                self._window.close()
            # Until the next page: the step works (a write may take a moment).
            elif not self._draw(self._window.render, busy=True):
                return
            self._showing = None
            self._skipped = action in (ACTION_SKIP, ACTION_NO)
            request["result"] = result
            request["done"].set()
            return
        self._draw(self._window.render)

    def _answer_work(self, action: str) -> bool:
        """A button on a working page: stop the work, or close its window and let it go on."""
        with self._lock:
            work = self._work
        if work is None:
            return False
        if action in (ACTION_CLOSE, ACTION_HIDE) and work["background"]:
            self.hidden = True
            self._window.close()
            return True
        if action not in (ACTION_CLOSE, ACTION_STOP):
            return True
        if work["on_stop"] is not None and not work["stopping"]:
            work["stopping"] = True
            work["on_stop"]()
        if action == ACTION_STOP:
            self._draw(self._window.render, busy=True)
            return True
        return False  # and the setup closes

    def close(self) -> None:
        """Close Setup, the close button or Escape: end the setup at once.

        The question the worker thread waits on (and any later one) answers
        as Close Setup; a write already running still finishes.
        """
        self._closed = True
        request, self._showing = self._showing, None
        self._window.close()
        if request is not None:
            request["closed"] = True
            request["done"].set()

    def front(self) -> bool:
        """Set up chosen again while this run is open: bring its window forward.

        False once the window is closed and the run only finishes a change.
        """
        if self._closed or self._failed:
            return False
        self.hidden = False
        if self._last is not None:
            self._window.show(self._last)
        return True
