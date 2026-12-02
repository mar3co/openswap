# Plan 029: Suggest Claude organizations that are not added yet

Status: ACCEPTED 2026-12-01; built the same day.

## Problem

A Claude Code row in OpenSwap is one sign-in: one email plus the one
organization picked in the browser. Nothing shows which other organizations
an email belongs to. The owner's `Default` Desktop profile is signed in to an
email with two team organizations they can use with Claude Code; neither was
in the list, and nothing in the app said so.

OpenSwap already fetches the full membership list each time it reads a
Desktop profile (`_bootstrap_labels`, `claude_desktop_identity.py`) and keeps
only the selected organization.

## Evidence (read 2026-12-01 from two signed-in profiles, 7 memberships)

- Subscription organizations (personal Max, Team) carry `chat` in
  `organization.capabilities`. API-only organizations carry `api` and no
  `chat`. Two organizations can share a name (one Team, one API).
- `claude auth login` accepts `--email` only. The organization is picked in
  the browser; it cannot be preselected.
- Not verified: that the browser page offers the organization picker for an
  email that already has a saved login. Check by hand before release.
- Not verified: what a free personal organization lists. None was among the
  7 memberships. If it also lists `chat` it is suggested although Claude Code
  cannot use it (raised by the cold review, 2026-12-01). Check with a free
  account before release; the paid ones seen list `claude_max` or `raven`
  beside `chat`.

## Behavior

1. When a Desktop profile is detected, keep every `chat` organization of its
   email, in memory only (the monitor already refreshes every 10 minutes).
2. An organization is "not added" when no saved Claude Code account has that
   email and organization (`saved_organizations(email)`).
3. The Claude page shows one line above the footer while any is not added:
   `1 organization not added: Acme` / `2 organizations not added`.
4. Clicking the line opens a menu with one item per organization,
   `Add Acme (name@example.com)`. An item starts a browser sign-in
   from a disposable config folder with the email filled in, and the
   notification says which organization to pick. Claude Code's live login is
   not touched. The login is saved only when the server names the wanted
   account, organization and email; any other pick saves nothing and says so.
5. While that sign-in is open the line reads `Finish the Acme
   sign-in in your browser` and the menu offers `Cancel sign-in to
   Acme` in place of its Add item.

## Decisions

1. API-only organizations are left out (owner, 2026-12-01).
2. The hint is on the Claude page, not only behind Add account (owner,
   2026-12-01).
3. The warning fix in `bundle._report_uv_install` ships in the same PR
   (owner, 2026-12-01).
4. Nothing new is written to disk. The hint appears a few seconds after
   launch, once detection has run, and only with desktop features on.
   Implementation choice: avoids a `profiles.json` version bump.
5. Each suggestion can be dismissed on its own: the menu has a
   `Don't suggest <organization>` item per organization, and Settings can
   bring the dismissed ones back (owner, 2026-12-01). Why: wanting one
   organization and not another is the likely case, and without a dismissal
   the line would never go away.

6. An Add item signs in in the background and never switches the live
   Claude Code login (owner, 2026-12-01: "B, in the background"). Why:
   adding an organization to the list should not move running sessions, and
   the organization cannot be preselected, so a wrong pick must be refused
   and not saved. Supersedes the first build, which reused the Add account
   sign-in and replaced the live login.
7. Implementation choices under decision 6:
   - The sign-in reuses `DesktopCodeConnector`'s scratch-folder login,
     server verification and `save_verified_account`, with the profile's row
     copied and its organization replaced by the wanted one. One sign-in
     runs at a time, shared with the profile setup.
   - The Desktop profile is not re-read while the browser is open. The
     profile only told OpenSwap that the organization exists; the saved
     login is checked against the server, and a cookie re-read can wait on
     the Keychain for no added protection.
   - Turning desktop features off cancels the sign-in. Only a canceled
     sign-in is silent; a refused, failed, timed-out or unsaved one is a
     notification (amended after review, 2026-12-01: a silent timeout left
     the user with a dead browser tab and no signal).
   - The sign-in in progress always has a row, even after its suggestion is
     dismissed or its profile signs out, so Cancel cannot disappear (review,
     2026-12-01).
8. A profile's own selected organization is suggested too while it is not
   saved (review, 2026-12-01; implementation choice). Why: it is not added,
   and a paused profile setup on the Desktop tab is easy to miss. While that
   profile's own sign-in is open, Add answers with the open-sign-in message.

## Shape

- `claude_desktop_identity._bootstrap_labels`: also return
  `organizations`, the `{uuid, name}` of each `chat` membership.
- `claude_desktop_monitor`: move `organizations` out of `details` before the
  store write; expose `monitor.organizations[profile_id]`; clear it wherever
  `statuses` is cleared.
- `menubar_display`: pure `missing_organizations(detected, saved, hidden,
  adding)` and the line and menu copy. Unit-tested here.
- `menubar_panel`: the line and its menu, sized like `running_line`.
- `claude_desktop_code.DesktopCodeConnector`: `_authorize` holds the
  scratch-folder sign-in shared by profile setup and `add_organization`.
- `claude_desktop_menu.ClaudeDesktopMenu.add_organization`: the same
  busy, update and open-sign-in guards as the profile actions.
- `menubar`: wire the panel callback to `add_organization`.

## Review (2026-12-01)

First round, two Opus seats on the whole diff (cold diff-only; silent-failure
on the credential path). No Critical. Fixed: the open sign-in losing its
Cancel row (both seats); a silent timeout; a save failure reported as "did
not finish"; the menu action running without the panel's overflow hold; a
thread-start failure followed by a "browser opened" notification; docs
wording on the selected organization and on what is stored; the
case-insensitive-volume test now skips where it cannot fail; the suggestion
key reuses `normalized_identity`. Kept: a `connected` notification is sent
even if desktop features were turned off in the same instant (it is true).
Not fixed, unverified: free organizations (see Evidence).

Second round, one Opus cold seat on the fix diff. Fixed: the catch-all
failure message no longer claims a sign-in happened; a second Don't suggest
on a row kept visible by its open sign-in no longer stores a duplicate key.
Both findings were in code the first fix round added, so the loop stops here.

After the PR opened, the external reviewer found one the three seats missed:
the hint was dropped for an empty roster, so a user with no saved account
never saw it. Fixed: it shows whenever the Claude roster is readable
(`shows_organization_suggestions`), and stays hidden while the roster is
loading or unreadable, when every organization would read as not added. No
cold seat on this 28-line display change; it was checked by its unit test
and by rendering the empty page.

Final review before merge, on the whole diff after `main` was merged in: two
Opus seats (cold diff-only; silent-failure on the sign-in path, which traced
every way the sign-in can end). No Critical. Both raised the same Important:
Add clicked while a Desktop app is opening or switching returned without a
word. Fixed: it shows the message the desktop-features toggle already uses
(`SWITCH_OPEN`, now shared). No cold seat on that 22-line fix; its two states
are in the guard's test. Not changed:
- A function-local import in `add_organization` (Minor): the file imports
  that way throughout.
- A dismissed suggestion's key stays stored after that organization is added
  another way, so Settings still offers to show it again. Clicking it clears
  the list, as it says.
- A cancel in the instant between the server check and the save still saves
  and notifies. Same ruling as the first round: the saved login is verified
  and the message is true.
- A scratch login whose Keychain delete cannot be confirmed stays until the
  next launch's sweep. Existing design, moved and not changed here; the login
  is never in the roster and nothing reads it.

## Out of scope

API-key and Console organizations; organizations of emails with no signed-in
Desktop profile; preselecting the organization in the browser.
