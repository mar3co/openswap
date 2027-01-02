# Changelog

What changed in each OpenSwap release, newest first. Update with `brew upgrade --cask openswap`, or download the DMG from the [releases page](https://github.com/mar3co/openswap/releases/latest).

<!--
Write for the person using the app, not for us. One line per change, in plain
words, under New, Improved, Fixed or Removed. Leave out docs, tests, CI and
refactors. Add to Unreleased in the PR that makes the change. To cut a release,
rename Unreleased to the version and date, as in "## 0.3.0 (2026-11-02)". The
release workflow copies that section into the GitHub release, and
opensoft.me/swap/changelog shows this file.
-->

## 0.4.18 (2027-01-02)

### Improved

- Claude tasks started remotely read only what they work with in your home folder: their own folder, the folders you approved, and installed developer tools.

### Fixed

- Shell commands work in Claude tasks started remotely. Claude Code could not create its temporary folder, so each command failed before it ran.

## 0.4.17 (2026-12-29)

### Fixed

- A Claude account signed in for tasks stays signed in. OpenSwap deleted that sign-in whenever it renewed the account's saved login, about every 8 hours. Sign in once more for each account in Settings › Remote.

## 0.4.16 (2026-12-28)

### Fixed

- The check for live tasks on Claude accounts no longer fails on tests that were wrong: a Claude session of your own running at the same time, Claude Code's own rules about the check's folder, and steps Claude chose to skip. The limits on tasks are the same.

## 0.4.15 (2026-12-28)

### Fixed

- Remote tasks can run on Claude accounts. Every Claude task was refused before it started, so the check for live tasks could never pass.
- The setup window no longer flashes between steps, and its text keeps its size.

### Improved

- When the check for live tasks doesn't pass, the window says which account it was, why, and offers Try Again.
- Settings › Remote is shorter: the explanations under Sessions are now behind an ⓘ beside each switch. Hover over it or click it to read them. Warnings still show on their own.
- On a small screen, Settings shows its scroll bar for a moment when you switch tabs and there is more below.

## 0.4.14 (2026-12-27)

### New

- Your assistants in OpenTag can run a task on the account you ask for, such as a client's. Allow the account in Settings › Remote › Also allow, then turn on Assistants can choose the account, which shows once two accounts are allowed.

### Improved

- Settings › Remote › Web choice is now called Also allow.

## 0.4.13 (2026-12-26)

### Improved

- In OpenTag, your sessions show the conversation's name, as Claude Code or Codex shows it, instead of a code like "Terminal · 3f2a". A session in a git worktree shows its repository's name instead of the worktree's random one. Both need Send details on.

## 0.4.12 (2026-12-24)

### New

- OpenTag can use Claude and Codex quota before it resets. Save tasks on OpenTag's Your Macs page, then turn on Settings › Automation › Reset events › Send to OpenTag. When an account you allow for tasks is about to reset with quota left, OpenTag starts them on it.

## 0.4.11 (2026-12-24)

### New

- You can get Claude Code or Codex ready for remote tasks without the terminal. Set Up… in Settings › Remote has a new step that uses the accounts already in OpenSwap, opens the browser only for one that still needs a sign-in for tasks, asks what tasks may do without your OK, and runs the safety check with its progress. You can close the window while the check runs; a notification tells you the result.
- Settings › Remote shows whether live tasks are on, with a button to turn them on. After Claude Code updates itself, it says so and offers Check Again. Tasks keep using the version that passed until the new one does.
- Settings › Remote has a Task limit: each account's own settings, no shell commands, or read only.
- You can update OpenSwap from the menu bar. When a new version is out, More… › Update available has an Update Now button. It works whether you installed OpenSwap with Homebrew or from the DMG, and OpenSwap restarts on the new version. An update waits while remote tasks are being set up or checked.

## 0.4.10 (2026-12-24)

### Fixed

- Remote tasks can use your Claude accounts again. With a recent Claude Code, `openswap worker claude prepare` ended with "Couldn't save your login" after you signed in, and an account that was already signed in stopped working once its login ran out. Tasks still can't reach your Keychain.

## 0.4.9 (2026-12-23)

### New

- Settings › Remote has a new switch, Replies from Slack, off until you turn it on. With OpenTag, it lets you answer prompts and questions from Slack in the Claude Code sessions you start there, including allowing commands. Messages you send that way can be up to 4,000 characters.

### Fixed

- When switching sets aside a Claude Code login that belongs to another of your saved accounts, the warning now names that account, or the accounts it could belong to, instead of saying the login matches none of them. This happened with accounts an older OpenSwap saved without their organization.

## 0.4.8 (2026-12-11)

### Fixed

- When an app other than Claude takes Claude sign-ins and app connections from OpenSwap, the notice now names that app, says what that means, and has a Reconnect button that takes them back. The other automatic sign-in notices that Reconnect fixes have the button too, and say where Reconnect sign-in is for later.
- When Claude Code is signed in to a different account than its settings name, switching accounts no longer saves that login over the named account's when Claude's answer about the login leaves out the email or organization. Switching sets it aside and warns you, as it already did when the answer was complete. Accounts an older OpenSwap saved without an account ID still back up as before.
- When OpenSwap has saved both the personal account and a team account of one Claude user, and one of them was saved without its organization, it no longer saves one's Claude Code login over the other's. It tells them apart by the login's organization and plan. When it can't, switching away sets the login aside and says OpenSwap couldn't tell whose it is, and choosing the account you're already on leaves the login in place and says so.
- With more than one Claude Desktop profile open, sign-ins and app connections keep returning to the profile you choose. Before, opening a profile took Claude links away from OpenSwap and paused automatic sign-in until you chose Reconnect sign-in. A pause left from before this update clears by itself, as does any pause left in place while OpenSwap holds the links, so a later takeover is claimed back or reported again.
- A Claude Code session waiting for a typed reply from your phone or watch still takes one after OpenSwap's worker restarts when, around the restart, the session briefly showed another state without a new turn, for example a background agent's permission prompt, or when the worker stopped unexpectedly just as the session finished its turn. Before, it took none until your next turn at the Mac.
- If OpenSwap quits partway through removing a Claude Desktop profile, choosing Remove… again now finishes the job. Before, the profile's shortcut and Dock icon could stay behind.
- Removing a profile whose files were already gone no longer says they are in the Trash.
- Linking a Claude Desktop profile to a Claude Code account that an earlier OpenSwap saved no longer fails on every try when Claude Code's settings name that account but Claude Code is signed in as someone else. Setup now opens a separate browser sign-in for the profile's account and leaves your Claude Code login as it is.
- When such a saved Claude Code account answers for the same email in another organization, setup now says which organization to choose.
- With settings left by an older Claude Code that don't record which account is signed in, linking a Desktop profile no longer suggests replacing a Claude Code login that may belong to another account. Setup opens a separate browser sign-in instead.
- If macOS stops naming any app for Claude links after a Claude launch, OpenSwap now takes them back after a few minutes without a notice, since no other app holds them. Before, it kept checking every second without telling you.

## 0.4.7 (2026-12-09)

### New

- Remove a Claude Desktop profile you archived: Archived profiles › Remove… moves its conversations and files to the Trash and takes away its shortcut and Dock icon. Your saved Claude Code account stays.

### Fixed

- A remote Claude Code task or session can no longer pause or end OpenSwap's worker, your apps or your other Claude Code sessions. Before, a shell command it was allowed to run could freeze the worker, so the task never reached its time limit and the Mac took no other task until someone restarted the worker.
- An answer you or an assistant send to a prompt of a session an assistant started now shows as applied only once Claude Code acts on it. Before, a prompt Claude Code withdrew at that moment could show as answered.
- When this Mac stops offering assistant-started sessions while one is open, for example after you pin another account, your own session notices on iPhone and Apple Watch no longer lose their details or disappear for 15 minutes.
- While OpenTag refuses this Mac's session notices, a permission prompt in a session an assistant started is denied at once instead of waiting 30 minutes for a reply that can't come.
- After you upgrade OpenSwap, the Remote tasks worker restarts on the new version as soon as no task is running and no question or permission is waiting for your reply. Before, it kept running the old version until you turned it off and on, or logged out.
- A Claude Code session waiting for a typed reply from your phone or watch still takes one after OpenSwap's worker restarts, for example after an update. Before, it took none until your next turn at the Mac. This starts with the restart after the one that installs this version, since sessions already waiting then run the earlier code.

## 0.4.6 (2026-12-08)

### New

- Let an assistant you connected to OpenTag start a Claude Code session on your Mac and keep it going: it sends follow-up messages and answers the session's permission prompts. Settings › Remote › Sessions needs **Tell me when a session needs me**, **Send details** and **Replies from assistants** on; otherwise the session's prompts are denied at once. The session runs in the background like a task and ends after 30 minutes without a reply. Run `openswap worker live-check --provider claude` again to turn this on; tasks keep running without it.

### Improved

- Settings › Remote › Sessions explains its switches in fewer words, and shows Codex notes only on a Mac with Codex that needs them.
- Numbered Claude Desktop shortcut icons now show the number in a white circle with a colored ring, so it no longer looks like a notification count. Create a shortcut again to get the new icon.

### Fixed

- After a Claude update takes Claude links back, OpenSwap asks macOS once to return them, so sign-ins and app connections such as Exa keep reaching the Claude profile that started them. Before, they could open in another profile until you chose Reconnect sign-in.
- While automatic sign-in is paused, OpenSwap warns you again when you open a second Claude profile, because a sign-in or app connection could then reach the wrong profile.
- `openswap worker claude pin` now refuses Claude Code older than 2.1.259, which remote tasks can't run, instead of accepting it and failing every task.

## 0.4.5 (2026-12-03)

### New

- Let an assistant you connected to OpenTag, such as ChatGPT, Claude or Grok, answer your Claude Code and Codex sessions: turn on Settings › Remote › Sessions › Replies from assistants on the Mac. It has its own switch, apart from replies from your phone and watch. An assistant's messages arrive in the session quoted, under its name. Its deny names it in Claude Code sessions not started with `openswap claude`; there, and for a Codex allow or deny, an allow anywhere, a multiple-choice answer or a typed answer to a Codex question, the session can't tell it from yours. Sessions started with `openswap claude` before you update need a restart to take an assistant's messages.
- With desktop app features on, the Claude Code page now says when a signed-in Claude Desktop email belongs to a subscription organization you have not added, such as a Team plan. Click the line and choose **Add** to sign in to it in your browser; Claude Code stays on the account it is using. Choose **Don’t suggest** to hide it. **Settings › General › Hidden organization suggestions** brings hidden ones back.

### Fixed

- OpenSwap's log no longer says an older uv install is still on your PATH when there is none.

## 0.4.4 (2026-12-01)

### New

- In OpenTag on iPhone or Apple Watch, tap **Read more** on a new long Claude or Codex message to read it through to the last line. Keep your Mac online and **Send details** enabled in OpenSwap. Recognizable credentials stay masked.
- Answer a Codex question, approve or deny a command, or send a follow-up to the same Codex thread from your iPhone or Apple Watch. Enable replies in OpenSwap and connect the session to the Mac’s shared Codex app server.

### Improved

- OpenSwap's log now records where each Claude sign-in or app-connection link went, including which profile it was sent to, so a sign-in that lands in the wrong place can be traced. Links never appear in the log in full.

### Fixed

- A Claude Desktop or VS Code turn you stop with Esc, or that ends on an API error, now shows on your iPhone and Apple Watch once the session has waited a minute, as a finished turn does.

## 0.4.3 (2026-11-15)

### New

- Claude Desktop sessions, and terminal sessions started without `openswap claude`, can now be answered from your iPhone and Apple Watch: allow or deny a tool, answer a question, or reply to a finished turn. Turn on Settings › Remote › Sessions › Allow replies from my phone and watch on the Mac first; sessions started after that take replies. Sessions already running when you update need a restart to take replies.

### Improved

- While you're at your Mac, sessions no longer ping your iPhone and Apple Watch: questions and permission prompts wait until you've been away for a minute, and a session that finishes while you're there isn't sent. Turn off Settings › Remote › Sessions › Only when I'm away from this Mac to get every notice right away.
- When a waiting tool call may contain a password, key or token, your iPhone and Apple Watch now show "Preview withheld" and offer Deny only, and keys and tokens in Claude's messages and questions show as [REDACTED]. This applies to every session, including ones started with `openswap claude`.

### Fixed

- A Claude Desktop or VS Code session that has finished its turn and waited a minute for you now shows in OpenTag on your iPhone and Apple Watch, as a terminal session already did.

## 0.4.2 (2026-11-14)

### New

- Settings › Remote shows where this Mac is linked, with Unpair… to link it to a different account. Macs connected from now on also show the workspace and account.

## 0.4.1 (2026-11-14)

### Fixed

- Waiting Claude Code and Codex sessions now reach OpenTag on your iPhone and Apple Watch. The background worker never sent them before.

### Improved

- Settings › Remote › Sessions explains Codex trust and phone replies in fewer words, and names `openswap claude` instead of the app's full path when that command opens this copy.

## 0.4.0 (2026-11-13)

### New

- Reset events: OpenSwap can tell you, or your own automations, when an account's 5-hour or weekly window starts, is about to end with quota left, or resets. Turn on Settings › Automation › Reset events › Notify on this Mac, or send signed webhooks with `openswap events add-webhook`. Both are off until you set them up.
- Settings › Remote lists the folders remote tasks may work in, with Add Folder… and Remove for each.
- Settings › Remote › Sessions can tell your control service when a Claude Code or Codex session waits for your approval, when a Claude Code session asks a question or sits idle, and when a Codex turn ends, with or without details. Off until you turn it on. Codex asks you once to trust OpenSwap's hooks.
- Sessions you start with `openswap claude` can be answered from your phone and watch: allow or deny a tool, answer a question, or send a quick reply to an idle session. Turn on Settings › Remote › Sessions › Allow replies from my phone and watch on the Mac first; it is off until you do.

### Improved

- The Claude Desktop update row now shows when Claude has downloaded an update that is ready to install, or that no update is downloaded yet.
- When Claude closes a profile on its own to install an update, OpenSwap now reopens it once the update is installed. Before, only the Default profile came back. If the update is still waiting on another open profile, OpenSwap tells you once, and Update Claude installs it now.
- Settings › Remote is tidier: Remote tasks, Account, Folders and Status sections with short labels, each folder shown by name with its path, the status in one plain line with the full fields under Details, and a refused control saying what failed and why.
- Adding a folder like ~/GitHub whose repos sit in organization folders now adds each of those folders, in Settings and in the setup window.
- Set Up… and Connect to OpenTag… in Settings › Remote now finish in OpenSwap's setup window, one step per page with real controls: start the worker, pick the account, check the folders tasks may use (or add one), then a checklist of what's ready and which Settings control fixes the rest.

## 0.3.1 (2026-11-05)

### New

- Update Claude… in the Claude Desktop tab updates the Claude desktop app when several profiles are open. OpenSwap asks each profile to quit normally, waits for Claude to install the update it has already downloaded, then reopens your profiles and their Dock icons. If the update is interrupted, profiles stay closed until you choose Resume update… to finish it, or Cancel update… to stop and reopen the profiles OpenSwap closed.
- A Claude Desktop profile that needs Keychain access now says Keychain access needed and offers Retry detection right on the profile, noting that you stay signed in to Claude.

### Improved

- Add from token reflows around what you enter, keeps Save in view on short screens, and adds a Paste button and instructions for finding a key or setup token. Save names what it will save, keeps what you typed if saving fails, and confirms when the token is saved.
- Adding another Claude Code account no longer warns that your current login is unsaved when OpenSwap already has a copy of it. When it does warn, it says your saved accounts stay in OpenSwap and whether the email is saved under another organization.

### Fixed

- A Claude Desktop profile whose saved sign-in key is missing no longer pauses account detection. It shows Account details unavailable and tries again on its own.

## 0.3.0 (2026-10-28)

### New

- Claude Desktop profiles: open several Claude desktop app sessions side by side, each with its own sign-in. Turn on Enable desktop app features in Settings → General, then add profiles in the Claude Desktop tab. Each profile you add gets a numbered Dock icon, and its account is added to Claude Code for you: an account Claude Code already has is linked without signing in again, and a new one needs one browser sign-in.
- Sign-in links from email, SSO and connected apps reach the right Claude profile: Google sign-in returns on its own, and for other links OpenSwap asks which profile you started from. If Claude takes those links back, OpenSwap tells you once and waits for you to choose Reconnect sign-in…, rather than showing the macOS permission prompt again.
- OpenSwap tells you when a newer release is out: an Update available item in the menu bar's More menu, one notification per release, and a one-line notice in the terminal, each saying how to upgrade.

### Fixed

- With more accounts than fit on the screen, the menu bar panel's account list scrolls instead of running off the bottom of the screen.

## 0.2.2 (2026-10-18)

### Fixed

- Uninstalling with "Also delete saved accounts, settings and logs" (or `--zap`) also deletes OpenSwap's preferences and, once no Remote task is running, the worker's copy of Claude Code and its job files, which it used to leave behind.
- Account nicknames keep the capital letters you type, like "WorkMac", instead of being lowercased. You can still switch with any casing.

### Improved

- The Uninstall OpenSwap… dialog says which account Claude Code and Codex stay signed in to, and that Remote tasks' results are kept.
- Deleting saved accounts while uninstalling tells you that OpenTag still lists this Mac for Remote tasks, so you can remove it there.
- The menu bar panel's header icons are larger and line up with the titles beside them.

## 0.2.1 (2026-10-17)

### New

- OpenSwap notices when a linked API key is revoked, out of credit, or at its Console spend limit, and stops using it until it works again.
- Connecting a Mac to OpenTag ends on a page that says whether it worked and what to do next.

### Improved

- Setup dialogs match the setup window, with a Close Setup button and an account picker.

## 0.2.0 (2026-10-17)

The first release you can install with Homebrew or a DMG. Before this, OpenSwap ran from a source checkout.

### New

- One signed and notarized OpenSwap app holds the menu bar app, the widget and the `openswap` command. Install it with `brew install --cask mar3co/openswap/openswap`, or download the DMG for Apple silicon or Intel.
- A setup window on first launch: sign in with Claude or save the login Claude Code already has, turn on Open at login, and pick the extras. It offers to move the app to Applications.
- Codex accounts sit next to your Claude accounts. Save, switch and auto-rotate them the same way.
- Add a Claude account from the menu bar with Sign in with Claude, no terminal needed.
- Link a Claude Console API key to an account with `openswap add-token --for`. OpenSwap switches to it only when none of your subscriptions has room left.
- Remote tasks (opt-in): connect your Mac to OpenTag and run Claude Code or Codex tasks on it from anywhere. Each task works in its own git worktree, in folders you approve.
- An opt-in Claude Code status line that shows which account you are on.
- Experimental: switch the ChatGPT desktop app between accounts with `openswap codex desktop`, on app versions that allow it.
- Uninstall from the menu bar or with `openswap uninstall`. Your saved accounts stay unless you ask to delete them.
- The menu bar icon plays a short swap animation when the account changes.

### Improved

- Settings has separate General, Automation and Remote tabs.
- The menu bar title is never blank, and shows a switch made in the terminal right away.
- Rename accounts, and confirm a switch before it happens.
- Clicking a signed-out account says why it opens the Claude login, and fixes a login that does not match the account you clicked.
- Expired Claude logins repair themselves where they can.
- A failing 5-hour kickoff alerts you once, not over and over.
- `openswap upgrade` prints the update command that fits how you installed.

### Fixed

- 5-hour kickoff started the wrong accounts and missed its notifications.
- The menu bar now says why auto-switch is waiting, and updates that note while the menu is open.
- `openswap list` lines up the folders under Running instances.

### Removed

- Session mode and per-folder accounts. A switch applies everywhere.
- The `cswap` command. Use `openswap`.

## 0.1.0 (2026-09-07)

The first version under the OpenSwap name, installed from source. OpenSwap began as a fork of claude-swap and is now its own MIT-licensed OpenSoft app.

### New

- Save several Claude Code logins and switch between them with `openswap switch`, or jump to one with `openswap switch 2` (a slot number, an email or an alias).
- `openswap list` shows 5-hour and 7-day usage for every account.
- Auto-switch moves you to another account before a window passes 90%, then waits five minutes before it can move you again.
- A menu bar app with usage bars. Click an account to switch to it.
- A widget for the desktop and Notification Center.
- 5-hour kickoff starts an idle account's 5-hour window on a schedule, so it resets sooner.
- Logins stay in the macOS Keychain. Accounts saved by claude-swap carry over.
