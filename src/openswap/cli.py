"""Command-line interface for OpenSwap."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace

from openswap import __version__, paths, printer
from openswap.exceptions import ClaudeSwitchError
from openswap.json_output import error_envelope
from openswap.printer import (
    accent,
    bolded,
    dimmed,
    error,
    force_utf8_output,
    muted,
    warning,
)
from openswap.settings import load_ui_settings
from openswap.engine import Engine

# Same object as Engine. Tests patch ``openswap.cli.ClaudeAccountSwitcher``;
# constructions still instantiate the public façade.
ClaudeAccountSwitcher = Engine


def _frozen_without_terminal() -> bool:
    """True when the frozen .app was started by Finder / LaunchServices."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        return not sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return True  # no usable stdin at all: not a terminal


def _output_on_terminal() -> bool:
    """True when both stdout and stderr are a terminal (not a pipe or file)."""
    try:
        return sys.stdout.isatty() and sys.stderr.isatty()
    except (AttributeError, ValueError, OSError):
        return False  # a closed or missing stream is not a terminal


def _prog_name() -> str:
    """The command name to show in usage/help.

    argparse otherwise defaults to ``os.path.basename(sys.argv[0])``, which for
    an installed entry-point shim renders as an ugly absolute path (e.g.
    ``python.exe C:\\Users\\me\\.local\\bin\\openswap``). We strip that down to the
    bare command the user typed, falling back to ``openswap`` for
    ``python -m openswap`` and odd launchers.
    """
    name = os.path.basename(sys.argv[0] or "")
    for ext in (".exe", ".pyw", ".py"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
            break
    if not name or name in {"__main__", "python", "python3", "py"}:
        return "openswap"
    return name


def _invoked_as_removed_cswap_command() -> bool:
    """Reject stale launchers left behind by an older installation."""
    name = os.path.basename(sys.argv[0] or "").lower()
    for ext in (".exe", ".pyw", ".py"):
        if name.endswith(ext):
            name = name[: -len(ext)]
            break
    return name == "cswap"


def _migrate_legacy_cswap_state() -> None:
    """Best-effort migration before the removed launcher can strand hooks."""
    try:
        from openswap import statusline

        statusline.migrate_legacy_command(
            paths.get_claude_config_home(),
            command=statusline.paint_command(),
        )
    except Exception:
        pass  # Compatibility cleanup must never block the requested command.

    if sys.platform == "darwin":
        try:
            from openswap.widget_snapshot import cleanup_legacy_widget_support

            cleanup_legacy_widget_support()
        except Exception:
            pass


# Memorable subcommand aliases → the long-standing flags they expand to. Lets
# users type `openswap list`, `openswap status`, `openswap add`, etc. instead of `--list`
# / `--status` / `--add-account`, which all still work. `switch` is special-cased
# below (a bare `switch` rotates; `switch <target>` jumps to one account) and
# `auto` keeps its own pre-dispatch parser, so none of those are listed here.
_SUBCOMMAND_FLAGS = {
    "help": "--help",
    "list": "--list",
    "ls": "--list",
    "status": "--status",
    "add": "--add-account",
    "add-token": "--add-token",
    "remove": "--remove-account",
    "rm": "--remove-account",
    "disable": "--disable-account",
    "enable": "--enable-account",
    "export": "--export",
    "import": "--import",
    "purge": "--purge",
    "upgrade": "--upgrade",
    "update": "--upgrade",
    "menubar": "--menubar",
}


# Every verb the pre-dispatch and the parser accept, for the "did you mean"
# on a mistype (`openswap acount`) or a worker verb typed without `worker`
# (`openswap account`, `openswap pair`).
_KNOWN_VERBS = frozenset({
    *_SUBCOMMAND_FLAGS, "switch", "auto", "codex", "claude-desktop", "widget", "statusline", "setup", "uninstall", "config",
    "events", "unclaimed", "alias", "swap", "move", "worker", "tui", "watch", "run", "map", "unmap", "claude",
})
# The worker verbs an owner is likely to type at the top level.
_WORKER_VERBS = ("setup", "pair", "unpair", "status", "enable", "disable", "pause", "stop", "account",
                 "workspace", "codex", "claude", "live", "live-check")


def unknown_command_message(word: str) -> str:
    """One line for an unknown first word: the closest commands, else the help hint."""
    import difflib

    prog = _prog_name()
    close = []
    if word in _WORKER_VERBS:
        close.append(f"worker {word}")
    close.extend(difflib.get_close_matches(word, sorted(_KNOWN_VERBS - {"tui", "watch", "run", "map", "unmap"}),
                                           n=2, cutoff=0.6))
    close.extend(name for name in difflib.get_close_matches(
        word, [f"worker {verb}" for verb in _WORKER_VERBS], n=2, cutoff=0.6) if name not in close)
    if close:
        suggestion = " or ".join(f"`{prog} {name}`" for name in close[:3])
        return f"{prog}: unknown command '{word}'. Did you mean {suggestion}?"
    return f"{prog}: unknown command '{word}'. Run `{prog} help` to list the commands."


def _translate_subcommand(argv: list[str]) -> list[str]:
    """Rewrite a leading memorable subcommand into the equivalent flag argv.

    ``argv`` is the args after the program name. The rewrite only fires when the
    first token is a recognized verb (which never starts with '-'), so the
    established ``--flag`` interface — and every existing test that drives it —
    is left untouched. Tokens after the verb pass through verbatim, so flags
    like ``--json``, ``--strategy``, ``--slot``, and ``--force`` keep combining
    exactly as before (e.g. ``openswap switch --strategy best``, ``openswap list --json``).
    """
    if not argv:
        return argv

    verb, rest = argv[0], argv[1:]

    if verb == "switch":
        # Bare `switch` rotates; `switch <num|email>` jumps to that account.
        if rest and not rest[0].startswith("-"):
            return ["--switch-to", *rest]
        return ["--switch", *rest]

    flag = _SUBCOMMAND_FLAGS.get(verb)
    if flag is not None:
        return [flag, *rest]

    return argv


def _guard_root(switcher: Engine) -> None:  # Engine ≡ ClaudeAccountSwitcher
    """Refuse to run as root outside a container."""
    if sys.platform != "win32":
        if os.geteuid() == 0 and not switcher._is_running_in_container():
            error("Error: Do not run this script as root (unless running in a container)")
            sys.exit(1)


def _unclaimed_command(argv: list[str]) -> None:
    """Handle `openswap unclaimed [--purge ID]` — inspect or drop a stash row.

    The stash holds credential bytes a switch or a consume gate could not
    attribute to a slot. Rows normally clear themselves (the next gate pass
    adopts or retires them), but two states need a human: a row whose bytes
    are unreadable until a keychain is unlocked or a mode is fixed, and one
    whose metadata was lost, which no pass can ever adopt. ``--json`` lists
    only bare ids, so without this there is nothing to look at and nothing to
    drop short of hand-editing the manifest.
    """
    parser = argparse.ArgumentParser(
        prog=f"{_prog_name()} unclaimed",
        description=(
            "List stashed credential entries, or purge one by id. "
            "Purging deletes the bytes — recovery is /login + `openswap add`."
        ),
    )
    parser.add_argument(
        "--purge",
        metavar="ID",
        help="Delete this entry's bytes and manifest row",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        _guard_root(switcher)
        entries = switcher.list_unclaimed_credentials()

        if args.purge:
            if args.purge not in entries:
                error(f"Error: no unclaimed entry {args.purge}")
                sys.exit(1)
            switcher._store._remove_unclaimed_credential(args.purge)
            print(f"{accent('Purged')} {args.purge}")
            return

        if not entries:
            print(dimmed("No unclaimed credential entries"))
            return
        for entry_id, meta in sorted(entries.items()):
            slot = meta.get("configSlot") or "?"
            reason = meta.get("reason") or "orphaned (no manifest row)"
            print(f"{entry_id}  slot {slot}  {reason}")
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        sys.exit(130)


def _swap_command(argv: list[str]) -> None:
    """Handle `openswap swap NUM|EMAIL|ALIAS NUM|EMAIL|ALIAS`.

    Exchanges the two accounts' slot numbers (list order and numeric
    targets). Pre-dispatched before the main parser for the same reason as
    `alias` (the main parser's required mutually-exclusive group can't hold
    a positional subcommand).
    """
    parser = argparse.ArgumentParser(
        prog=f"{_prog_name()} swap",
        description=(
            "Exchange two accounts' slot numbers, so they trade places in "
            "`openswap list` and as numeric targets. Aliases, backups, and "
            "session history move with their account."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  openswap swap 1 2
  openswap swap dev user@example.com
        """,
    )
    parser.add_argument("first", metavar="NUM|EMAIL|ALIAS", help="One account")
    parser.add_argument("second", metavar="NUM|EMAIL|ALIAS", help="The other account")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        _guard_root(switcher)
        num_a, num_b = switcher.swap_accounts(args.first, args.second)
        print(f"{accent('Swapped')} Account {num_a} and Account {num_b}:")
        data = switcher.sequence_data() or {}
        accounts = data.get("accounts", {})
        for num in sorted((num_a, num_b), key=int):
            email = accounts.get(num, {}).get("email", "")
            print(f"  {num}: {email}")
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        sys.exit(130)


def _move_command(argv: list[str]) -> None:
    """Handle `openswap move NUM|EMAIL|ALIAS SLOT`.

    Assigns an account to a specific slot number. If the slot is empty the
    account is relocated there (its old slot is freed); if it is occupied the
    two accounts trade places. `swap a b` is exactly `move a <b's slot>`.
    Pre-dispatched before the main parser for the same reason as `alias`.
    """
    parser = argparse.ArgumentParser(
        prog=f"{_prog_name()} move",
        description=(
            "Assign an account to a slot number. An empty slot relocates the "
            "account there and frees its old slot; an occupied slot swaps the "
            "two. Aliases, backups, and session history move with the account."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  openswap move user@example.com 1   move an account onto shortcut 1
  openswap move dev 1                by alias
  openswap move 2 1                  by number (swaps if slot 1 is taken)
        """,
    )
    parser.add_argument("account", metavar="NUM|EMAIL|ALIAS", help="Account to move")
    parser.add_argument("slot", metavar="SLOT", help="Destination slot number")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        _guard_root(switcher)
        num_src, num_target, swapped = switcher.move_account(args.account, args.slot)
        data = switcher.sequence_data() or {}
        accounts = data.get("accounts", {})
        if num_src == num_target:
            email = accounts.get(num_target, {}).get("email", "")
            print(f"{dimmed('Already in')} slot {num_target}: {email}")
        elif swapped:
            print(f"{accent('Swapped')} Account {num_src} and Account {num_target}:")
            for num in sorted((num_src, num_target), key=int):
                email = accounts.get(num, {}).get("email", "")
                print(f"  {num}: {email}")
        else:
            email = accounts.get(num_target, {}).get("email", "")
            print(f"{accent('Moved')} {email} to slot {num_target}")
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        sys.exit(130)


def _alias_command(argv: list[str]) -> None:
    """Handle `openswap alias [NUM|EMAIL] [NAME] [--unset]`.

    With no arguments, lists all aliases. Otherwise sets (or, with --unset,
    removes) the alias for the given account. Pre-dispatched before the main
    parser for the same reason as `auto` (the main parser's required
    mutually-exclusive group can't hold a positional subcommand).
    """
    parser = argparse.ArgumentParser(
        prog="openswap alias",
        description=(
            "Set, remove, or list a short display alias for an account. "
            "Once set, the alias can be used anywhere an account number or "
            "email is accepted (switch, remove)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  openswap alias 2 dev
  openswap alias user@example.com dev
  openswap alias 2 --unset
  openswap alias                         # list all aliases
        """,
    )
    parser.add_argument(
        "account",
        nargs="?",
        metavar="NUM|EMAIL",
        help="Account to alias (number or email). Omit to list aliases.",
    )
    parser.add_argument(
        "alias_name",
        nargs="?",
        metavar="NAME",
        help="Alias to set (letters, digits, ., -, _; not purely numeric).",
    )
    parser.add_argument("--unset", action="store_true", help="Remove the account's alias")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    if args.unset and args.alias_name:
        parser.error("--unset does not take a NAME argument")
    if args.unset and args.account is None:
        parser.error("NUM|EMAIL is required with --unset")
    if args.account is not None and not args.unset and not args.alias_name:
        parser.error("NAME is required (or pass --unset to remove the alias)")

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        _guard_root(switcher)

        if args.account is None:
            rows = switcher.list_aliases()
            if not rows:
                print(dimmed("No aliases set"))
                return
            print(bolded("Aliases:"))
            for num, alias_name, email in rows:
                print(f"  {num}: {alias_name} {muted(f'({email})')}")
            return

        if args.unset:
            account_num = switcher.unset_alias(args.account)
            print(f"{accent('Removed alias')} for Account {account_num}")
        else:
            account_num, normalized = switcher.set_alias(args.account, args.alias_name)
            print(f"{accent('Set alias')} '{normalized}' for Account {account_num}")
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        sys.exit(130)


def _desktop_account_number(value: str) -> str:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("account NUMBER must be a positive integer")
    return str(int(value))


def _desktop_json_payload(
    result: dict, keys: tuple[str, ...], ref_keys: tuple[str, ...]
) -> dict:
    """Copy only the allow-listed keys, reducing each account ref to its number."""
    payload = {key: result[key] for key in keys if key in result}
    for key in ref_keys:
        ref = result.get(key)
        if isinstance(ref, dict) and "number" in ref:
            payload[key] = {"number": str(ref["number"])}
    return payload


def _codex_command(argv: list[str]) -> int:
    """Handle Codex account and experimental desktop commands."""
    parser = argparse.ArgumentParser(
        prog=f"{_prog_name()} codex",
        description="Manage Codex CLI accounts as a second provider beside Claude.",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="verb", required=True)

    add_p = sub.add_parser("add", help="Capture the current Codex login")
    add_p.add_argument("--alias", metavar="NAME", help="Short alias for the new slot")

    list_p = sub.add_parser("list", help="List managed Codex accounts")
    list_p.add_argument("--json", action="store_true", help="Emit JSON")

    sw = sub.add_parser("switch", help="Switch the live Codex login")
    sw.add_argument("target", nargs="?", metavar="NUM|EMAIL|ALIAS")
    sw.add_argument(
        "--strategy",
        choices=["best", "next-available"],
        help="Pick a target by remaining quota instead of a slot",
    )
    sw.add_argument("--force", action="store_true", help="Overwrite an unmanaged live login")
    sw.add_argument("--json", action="store_true", help="Emit JSON")

    rm = sub.add_parser("remove", help="Remove a Codex account")
    rm.add_argument("target", metavar="NUM|EMAIL|ALIAS")
    rm.add_argument("-y", "--yes", action="store_true", dest="assume_yes")

    dis = sub.add_parser("disable", help="Hold a Codex account out of rotation")
    dis.add_argument("target", metavar="NUM|EMAIL|ALIAS")
    en = sub.add_parser("enable", help="Return a Codex account to rotation")
    en.add_argument("target", metavar="NUM|EMAIL|ALIAS")

    al = sub.add_parser("alias", help="Set or unset a Codex account alias")
    al.add_argument("target", metavar="NUM|EMAIL|ALIAS")
    al.add_argument("name", nargs="?", metavar="NAME")
    al.add_argument("--unset", action="store_true", help="Remove the alias")

    ex = sub.add_parser("export", help="Export Codex accounts to a JSON envelope")
    ex.add_argument("path", metavar="PATH", help="File path, or '-' for stdout")
    ex.add_argument(
        "--account",
        metavar="NUM|EMAIL|ALIAS",
        help="Limit export to one account",
    )

    im = sub.add_parser("import", help="Import Codex accounts from a JSON envelope")
    im.add_argument("path", metavar="PATH", help="File path, or '-' for stdin")
    im.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing matching slots",
    )

    swp = sub.add_parser("swap", help="Exchange two Codex accounts' slot numbers")
    swp.add_argument("first", metavar="NUM|EMAIL|ALIAS")
    swp.add_argument("second", metavar="NUM|EMAIL|ALIAS")

    mv = sub.add_parser("move", help="Assign a Codex account to a slot number")
    mv.add_argument("account", metavar="NUM|EMAIL|ALIAS")
    mv.add_argument("slot", metavar="SLOT")

    desktop = sub.add_parser(
        "desktop",
        help="Experimental macOS ChatGPT desktop preflight and switch",
        description=(
            "Experimental macOS support for a ChatGPT desktop app that shares "
            "Codex authentication. Save and finish all local and remote work "
            "before switching. A switch quits and relaunches ChatGPT; manually "
            "verify the account in Chat, Work, and Codex afterwards."
        ),
    )
    desktop_sub = desktop.add_subparsers(dest="desktop_verb", required=True)
    desktop_status = desktop_sub.add_parser(
        "status", help="Check whether a desktop switch is safe to attempt"
    )
    desktop_status.add_argument(
        "target", type=_desktop_account_number, metavar="NUMBER"
    )
    desktop_status.add_argument("--json", action="store_true", help="Emit JSON")
    desktop_switch = desktop_sub.add_parser(
        "switch", help="Quit ChatGPT, switch shared auth, and relaunch"
    )
    desktop_switch.add_argument(
        "target", type=_desktop_account_number, metavar="NUMBER"
    )
    desktop_switch.add_argument(
        "--confirm-restart",
        action="store_true",
        required=True,
        help="Confirm that ChatGPT may be quit and relaunched",
    )
    desktop_switch.add_argument(
        "--confirm-idle",
        action="store_true",
        required=True,
        help="Confirm all local and remote work is saved and finished",
    )
    desktop_switch.add_argument("--json", action="store_true", help="Emit JSON")
    desktop_recovery_status = desktop_sub.add_parser(
        "recovery-status",
        help="Report sanitized pending desktop recovery state",
    )
    desktop_recovery_status.add_argument(
        "--json", action="store_true", help="Emit JSON"
    )
    desktop_recover = desktop_sub.add_parser(
        "recover",
        help="Restore a pending desktop credential transaction",
    )
    desktop_recover.add_argument(
        "--confirm-restart",
        action="store_true",
        required=True,
        help="Confirm that ChatGPT may be quit and may remain stopped",
    )
    desktop_recover.add_argument(
        "--confirm-idle",
        action="store_true",
        required=True,
        help="Confirm all local and remote work is saved and finished",
    )
    desktop_recover.add_argument("--json", action="store_true", help="Emit JSON")

    args = parser.parse_args(argv)
    from openswap.codex.engine import CodexEngine

    try:
        eng = CodexEngine(debug=args.debug)
        if args.verb == "add":
            num = eng.add_account(alias=args.alias)
            print(f"Added Codex account {num} ({eng.account_email(num)})")
            return 0
        if args.verb == "list":
            payload = eng.list_accounts(json_output=args.json)
            if args.json:
                print(json.dumps(payload, indent=2))
            return 0
        if args.verb == "switch":
            if args.target:
                result = eng.switch_to(
                    args.target, json_output=args.json, force=args.force
                )
            else:
                result = eng.switch(
                    strategy=args.strategy, json_output=args.json, force=args.force
                )
            _stamp_hand_switch(eng.state_dir, result)
            if args.json:
                print(json.dumps(result, indent=2))
            elif result:
                dest = (result.get("to") or {}).get("email") or ""
                if result.get("switched"):
                    print(f"Switched Codex login to {dest}")
                else:
                    print(f"Codex login already {dest or 'active'}")
            return 0 if result and result.get("switched") else 2
        if args.verb == "remove":
            eng.remove_account(args.target, assume_yes=args.assume_yes)
            return 0
        if args.verb == "disable":
            eng.set_account_disabled(args.target, True)
            print(f"Disabled Codex account {args.target}")
            return 0
        if args.verb == "enable":
            eng.set_account_disabled(args.target, False)
            print(f"Enabled Codex account {args.target}")
            return 0
        if args.verb == "alias":
            if args.unset:
                num = eng.unset_alias(args.target)
                print(f"Removed alias for Codex account {num}")
            else:
                if not args.name:
                    parser.error("NAME is required (or pass --unset)")
                num, normalized = eng.set_alias(args.target, args.name)
                print(f"Set alias '{normalized}' for Codex account {num}")
            return 0
        if args.verb == "export":
            from openswap.codex.transfer import export_accounts
            export_accounts(eng, args.path, account=args.account)
            return 0
        if args.verb == "import":
            from openswap.codex.transfer import import_accounts
            import_accounts(eng, args.path, force=args.force)
            return 0
        if args.verb == "swap":
            num_a, num_b = eng.swap_accounts(args.first, args.second)
            print(f"{accent('Swapped')} Codex accounts {num_a} and {num_b}")
            return 0
        if args.verb == "move":
            num_src, num_target, swapped = eng.move_account(args.account, args.slot)
            if num_src == num_target:
                print(f"{dimmed('Already in')} slot {num_target}")
            elif swapped:
                print(f"{accent('Swapped')} Codex accounts {num_src} and {num_target}")
            else:
                email = eng.account_email(num_target)
                print(f"{accent('Moved')} {email} to slot {num_target}")
            return 0
        if args.verb == "desktop":
            from openswap.codex.desktop import DesktopSwitcher

            desktop_switcher = DesktopSwitcher(eng)
            if args.desktop_verb == "recovery-status":
                result = desktop_switcher.recovery_status()
                if args.json:
                    payload = _desktop_json_payload(
                        result,
                        ("status", "pending", "experimental", "warning"),
                        ("from", "to"),
                    )
                    print(json.dumps(payload, indent=2))
                else:
                    state = result.get("status") or (
                        "pending" if result.get("pending") else "none"
                    )
                    print(f"Experimental desktop recovery status: {state}")
                    warning_text = result.get("warning")
                    if warning_text:
                        print(dimmed(str(warning_text)))
                return 0

            if args.desktop_verb == "recover":
                result = desktop_switcher.recover(
                    confirm_restart=args.confirm_restart,
                    confirm_idle=args.confirm_idle,
                )
                if args.json:
                    payload = _desktop_json_payload(
                        result,
                        ("status", "experimental", "app", "warning"),
                        ("restored",),
                    )
                    print(json.dumps(payload, indent=2))
                else:
                    state = result.get("status") or "unknown"
                    print(f"Experimental desktop recovery result: {state}")
                    warning_text = result.get("warning")
                    if warning_text:
                        print(dimmed(str(warning_text)))
                    print(
                        dimmed(
                            "Recovery does not verify a desktop account. ChatGPT "
                            "may remain stopped; follow the recovery guidance above."
                        )
                    )
                return 0

            if args.desktop_verb == "status":
                result = desktop_switcher.preflight(args.target)
                if args.json:
                    print(json.dumps(result, indent=2))
                else:
                    print("Experimental ChatGPT desktop preflight completed.")
                    target = result.get("target") or {}
                    target_name = target.get("email") or (
                        f"Account {target.get('number', args.target)}"
                    )
                    print(f"Target: {target_name}")
                    print(
                        "ChatGPT: running"
                        if result.get("running")
                        else "ChatGPT: not running"
                    )
                    print(
                        dimmed(
                            "Before switching, save and finish all local and remote "
                            "work. ChatGPT will be quit and relaunched."
                        )
                    )
                return 0

            result = desktop_switcher.switch(
                args.target,
                confirm_restart=args.confirm_restart,
                confirm_idle=args.confirm_idle,
            )
            _stamp_hand_switch(eng.state_dir, result)
            if args.json:
                print(json.dumps(result, indent=2))
            else:
                print("Experimental ChatGPT desktop switch is awaiting verification.")
                print(
                    dimmed(
                        "Open ChatGPT and manually verify the intended account in "
                        "Chat, Work, and Codex."
                    )
                )
            return 0
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        return 1
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        return 130
    return 1


def _auto_command(argv: list[str]) -> None:
    """Handle `openswap auto [--once] [--json] [...]`.

    Pre-dispatched before the main parser is built (and with the
    same limitation: `auto` must be the first argument). Runs the auto-switch
    engine — a foreground loop by default, or a single evaluate-and-maybe-
    switch tick with --once whose exit code reports the outcome (for cron/
    systemd timers): 0 switched, 1 error, 2 no action needed, 3 blocked
    (no viable target / all accounts exhausted).
    """
    import signal
    import time as _time

    parser = argparse.ArgumentParser(
        prog="openswap auto",
        description=(
            "Automatically switch accounts when the active one nears its "
            "5h/7d rate limit. Runs a foreground polling loop; use --once "
            "for a single tick (cron-friendly)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exit codes with --once:
  0  switched to another account
  1  error (network trouble, lock contention, ...)
  2  no action needed
  3  blocked: wanted to switch but no viable target / all exhausted

Examples:
  openswap auto                       # foreground loop, switch at 90%% used
  openswap auto --threshold 80        # switch earlier
  openswap auto --model Fable         # also switch when the Fable weekly limit is hit
  openswap auto --json                # one JSON event per line (for scripts)
  openswap auto --once; echo $?       # single tick, outcome in exit code
  openswap auto --dry-run             # log decisions, never actually switch

Defaults live in settings.json (shared policy); flags override them.
Codex rotation runs alongside; its outcome is logged, not returned.
        """,
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Evaluate once, maybe switch, and exit (exit code = outcome)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit one machine-readable JSON event per line on stdout",
    )
    parser.add_argument(
        "--interval",
        type=float,
        metavar="SECONDS",
        help="Poll interval in loop mode (min 15; default 60)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        metavar="PCT",
        help=(
            "Switch when the active account's binding 5h/7d window reaches "
            "this utilization (50-99.9; default 90)"
        ),
    )
    parser.add_argument(
        "--cooldown",
        type=float,
        metavar="SECONDS",
        help="Minimum time between proactive, consume-first, and credit-return switches (default 300)",
    )
    parser.add_argument(
        "--model",
        metavar="NAMES",
        help=(
            "Also switch when a per-model weekly limit is hit, not just the "
            "account-wide 5h/7d windows. One name or a comma-separated list "
            "(e.g. Fable, Opus, Sonnet, Haiku, or 'Fable,Opus'), or 'all' "
            "for every per-model window an account reports"
        ),
    )
    parser.add_argument(
        "--include-api-key-accounts",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Allow switching onto managed API-key accounts as a last resort "
            "(they bill per token; default: excluded)"
        ),
    )
    parser.add_argument(
        "--strategy",
        choices=("best", "consume-first", "soonest-5h"),
        default=None,
        help=(
            "Target selection: 'best' (most quota left; default), "
            "'consume-first' (burn weekly first: the account whose 7-day "
            "window resets soonest), or 'soonest-5h' (burn 5-hour first: "
            "the account whose 5-hour session resets soonest)"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate and report, but never switch or write state",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    args = parser.parse_args(argv)

    from openswap.autoswitch import AutoSwitchEngine, AutoSwitchEvent
    from openswap.printer import accent, yellowed
    from openswap.settings import load_settings, merged_with_cli

    def jsonl_emit(event: AutoSwitchEvent) -> None:
        print(json.dumps(event.to_json()), flush=True)

    def human_emit(event: AutoSwitchEvent) -> None:
        stamp = _time.strftime("%H:%M:%S")
        line = event.human()
        if event.kind == "switch":
            line = accent(line)
        elif event.kind in ("error", "account-quarantined"):
            line = yellowed(line)
        elif event.kind in ("poll", "no-switch", "sleep"):
            line = dimmed(line)
        print(f"{stamp}  {line}", flush=True)

    def _prefixed(emit, provider: str):
        def wrapped(event: AutoSwitchEvent) -> None:
            emit(replace(event, provider=provider))
        return wrapped

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        if sys.platform != "win32":
            if os.geteuid() == 0 and not switcher._is_running_in_container():
                error("Error: Do not run this script as root (unless running in a container)")
                sys.exit(1)

        settings = merged_with_cli(load_settings(switcher.backup_dir), args)
        emit = jsonl_emit if args.json else human_emit
        engine = AutoSwitchEngine(
            switcher,
            settings,
            emit,
            dry_run=args.dry_run,
        )

        from openswap.codex.engine import CodexEngine

        codex = CodexEngine(debug=args.debug)
        codex_engine = None
        if settings.codex_enabled and codex.switchable_account_numbers():
            codex_engine = AutoSwitchEngine(
                codex, settings, _prefixed(emit, "codex"), dry_run=args.dry_run,
                state_path=codex.state_dir / "autoswitch_state.json",
            )

        if args.once:
            outcome = engine.tick()
            if codex_engine is not None:
                codex_engine.tick()
            sys.exit(outcome.value)

        # Loop mode: SIGTERM (systemd stop) exits the loop cleanly.
        def _stop_all(*_):
            engine.stop()
            if codex_engine is not None:
                codex_engine.stop()

        signal.signal(signal.SIGTERM, _stop_all)
        if not args.json:
            print(
                dimmed(
                    f"Auto-switch running: threshold {settings.threshold:.0f}%, "
                    f"every {settings.interval_seconds:.0f}s"
                    f"{' (dry-run)' if args.dry_run else ''} — Ctrl-C to stop"
                )
            )
        if codex_engine is not None:
            import threading
            threading.Thread(target=codex_engine.run_loop, daemon=True).start()
        try:
            sys.exit(engine.run_loop())
        finally:
            _stop_all()
    except ClaudeSwitchError as e:
        if args.json:
            print(json.dumps(error_envelope(e)))
        else:
            error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(
            f"\n{dimmed('Auto-switch stopped')}",
            file=sys.stderr if args.json else sys.stdout,
        )
        sys.exit(130)


def _config_command(argv: list[str]) -> None:
    """Handle `openswap config [list|get KEY|set KEY VALUE|unset KEY|path]`.

    Pre-dispatched before the main parser is built, like `auto`
    (same limitation: `config` must be the first argument). Edits shared
    policy in settings.json with strict validation, unlike loading, which
    forgivingly clamps. A typo'd key or out-of-range value errors loudly
    here instead of silently degrading at `openswap auto` time. Extra display
    and kickoff are menubar_settings.json (popover Settings), not this command.
    """
    from openswap.settings import (
        SETTING_SPECS,
        effective_settings,
        format_setting_value,
        set_setting,
        setting_spec,
        settings_path,
        unset_setting,
    )

    key_lines = "\n".join(
        f"  {spec.dotted:<34}{spec.help} (default {format_setting_value(spec.default)})"
        for spec in SETTING_SPECS.values()
    )
    parser = argparse.ArgumentParser(
        prog="openswap config",
        description=(
            "Read and edit shared policy (settings.json). Extra display "
            "and kickoff live in menubar_settings.json."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Keys:
{key_lines}

Examples:
  openswap config                              # list effective settings
  openswap config get autoswitch.threshold
  openswap config set autoswitch.threshold 80
  openswap config unset autoswitch.threshold   # back to the default
  openswap config path                         # where settings.json (policy) lives
        """,
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON to stdout (with list or get)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    sub = parser.add_subparsers(dest="action", metavar="{list,get,set,unset,path}")

    p_list = sub.add_parser("list", help="Show all effective settings (the default)")
    p_get = sub.add_parser("get", help="Print one setting's effective value")
    p_get.add_argument("key", metavar="KEY", help="Dotted key, e.g. autoswitch.threshold")
    for p in (p_list, p_get):
        # SUPPRESS: without it the subparser's False default would clobber a
        # pre-verb `openswap config --json` in the shared namespace.
        p.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Emit machine-readable JSON to stdout",
        )
    p_set = sub.add_parser("set", help="Validate and persist one setting")
    p_set.add_argument("key", metavar="KEY")
    p_set.add_argument("value", metavar="VALUE")
    p_unset = sub.add_parser("unset", help="Remove one setting (revert to the default)")
    p_unset.add_argument("key", metavar="KEY")
    sub.add_parser("path", help="Print the settings.json (policy) location")

    args = parser.parse_args(argv)
    json_mode = bool(getattr(args, "json", False))
    action = args.action or "list"
    if json_mode and action not in ("list", "get"):
        parser.error("--json can only be used with list or get")

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        if sys.platform != "win32":
            if os.geteuid() == 0 and not switcher._is_running_in_container():
                error("Error: Do not run this script as root (unless running in a container)")
                sys.exit(1)
        root = switcher.backup_dir

        if action == "path":
            print(settings_path(root))
        elif action == "list":
            rows = effective_settings(root)
            if json_mode:
                payload = {
                    "schemaVersion": 1,
                    "path": str(settings_path(root)),
                    "settings": [
                        {"key": spec.dotted, "value": value, "isSet": is_set}
                        for spec, value, is_set in rows
                    ],
                }
                print(json.dumps(payload, indent=2))
            else:
                key_w = max(len(spec.dotted) for spec, _, _ in rows)
                val_w = max(len(format_setting_value(v)) for _, v, _ in rows)
                for spec, value, is_set in rows:
                    line = f"{spec.dotted:<{key_w}}  {format_setting_value(value):<{val_w}}"
                    print(line if is_set else f"{line}  {dimmed('(default)')}")
        elif action == "get":
            spec = setting_spec(args.key)
            value, is_set = next(
                (v, s) for sp, v, s in effective_settings(root) if sp is spec
            )
            if json_mode:
                payload = {
                    "schemaVersion": 1,
                    "key": spec.dotted,
                    "value": value,
                    "isSet": is_set,
                }
                print(json.dumps(payload, indent=2))
            else:
                print(format_setting_value(value))
        elif action == "set":
            value = set_setting(root, args.key, args.value)
            print(f"{args.key} = {format_setting_value(value)}")
        elif action == "unset":
            if unset_setting(root, args.key):
                default = setting_spec(args.key).default
                print(f"{args.key} unset (default: {format_setting_value(default)})")
            else:
                print(muted(f"{args.key} is not set; nothing to do"), file=sys.stderr)
    except ClaudeSwitchError as e:
        if json_mode:
            print(json.dumps(error_envelope(e), indent=2))
        else:
            error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(
            f"\n{dimmed('Operation canceled')}",
            file=sys.stderr if json_mode else sys.stdout,
        )
        sys.exit(130)

def _csv_arg(allowed: tuple[str, ...], prefix: str = ""):
    def parse(value: str) -> tuple[str, ...]:
        items = tuple(v.strip() for v in value.split(",") if v.strip())
        if not items or not set(items) <= set(allowed):
            raise argparse.ArgumentTypeError(f"use a comma-separated list of {', '.join(allowed)}")
        return tuple(prefix + v for v in items)
    return parse


def _accounts_arg(value: str) -> tuple[str, ...]:
    if value == "all":
        return ()
    items = tuple(v.strip() for v in value.split(",") if v.strip())
    if not items:
        raise argparse.ArgumentTypeError("use all or a comma-separated list of account keys")
    return items


def _minutes_arg(value: str) -> int:
    from openswap.reset_events import MAX_LEAD_S

    try:
        minutes = int(value)
    except ValueError:
        minutes = -1
    if not 1 <= minutes <= MAX_LEAD_S // 60:
        raise argparse.ArgumentTypeError(
            f"use a whole number of minutes, 1 or more and at most {MAX_LEAD_S // 60}"
        )
    return minutes


def _percent_arg(value: str) -> float:
    try:
        pct = float(value)
    except ValueError:
        pct = -1.0
    if not 0 <= pct <= 100:
        raise argparse.ArgumentTypeError("use a percentage from 0 to 100")
    return pct


def _add_filter_args(p: argparse.ArgumentParser) -> None:
    from openswap.reset_events import EVENT_TYPES, WINDOWS

    p.add_argument("--accounts", type=_accounts_arg, metavar="KEY,...",
                   help="Only these accounts (provider:email:org_uuid), or all")
    p.add_argument("--windows", type=_csv_arg(WINDOWS), metavar="five_hour,seven_day",
                   help="Which usage windows")
    p.add_argument("--events", type=_csv_arg(tuple(e.removeprefix("window.") for e in EVENT_TYPES), "window."),
                   metavar="started,ending_soon,reset", help="Which events")
    p.add_argument("--lead-5h", type=_minutes_arg, metavar="MIN",
                   help="Minutes before a 5-hour reset to send ending_soon (default 30)")
    p.add_argument("--lead-weekly", type=_minutes_arg, metavar="MIN",
                   help="Minutes before a weekly reset to send ending_soon (default 180)")
    p.add_argument("--min-left", type=_percent_arg, dest="min_left_pct", metavar="PCT",
                   help="Send ending_soon only with at least this much left (default 20)")


def _apply_filter_args(f, args):
    changes = {
        name: getattr(args, name)
        for name in ("accounts", "windows", "events", "min_left_pct")
        if getattr(args, name) is not None
    }
    lead_s = {
        window: minutes * 60
        for window, minutes in (("five_hour", args.lead_5h), ("seven_day", args.lead_weekly))
        if minutes is not None
    }
    if lead_s:
        changes["lead_s"] = f.lead_s | lead_s
    return replace(f, **changes)


def _describe_filter(f) -> str:
    accounts = ", ".join(f.accounts) if f.accounts else "all accounts"
    events = ", ".join(e.removeprefix("window.") for e in f.events)
    lead = f"lead {f.lead_s['five_hour'] // 60}m 5h, {f.lead_s['seven_day'] // 60}m weekly"
    return f"{accounts} · {', '.join(f.windows)} · {events} · {lead} · min left {f.min_left_pct:g}%"


def _known_accounts(switcher: Engine, debug: bool) -> list:
    from openswap.codex.engine import CodexEngine

    return [
        *switcher.accounts_snapshot(fetch=set()).accounts,
        *CodexEngine(debug=debug).accounts_snapshot(fetch=set()).accounts,
    ]


def _warn_unknown_accounts(switcher: Engine, args) -> None:
    if not args.accounts:
        return
    known = [f"{a.provider}:{a.email}:{a.org_uuid}" for a in _known_accounts(switcher, args.debug)]
    unknown = [key for key in args.accounts if key not in known]
    if unknown:
        print(
            f"Warning: no current account matches {', '.join(unknown)}"
            f" (known: {', '.join(known) or 'none'})",
            file=sys.stderr,
        )


def _sample_account_reading(switcher: Engine, debug: bool):
    from openswap.reset_events import AccountReading

    accounts = _known_accounts(switcher, debug)
    if not accounts:
        return AccountReading("claude", "sample@example.com", "", "Sample", "", False, True, None, None)
    a = accounts[0]
    return AccountReading(
        provider=a.provider, email=a.email, org_uuid=a.org_uuid, label=a.alias or a.email,
        org_name=a.org_name, is_active=a.is_active, live=True, usage=None, fetched_at=None,
    )


def _events_command(argv: list[str]) -> None:
    """Handle `openswap events [list|add-webhook|set|remove|test]`.

    Pre-dispatched before the main parser, like `config`. Every write goes
    through ``update_destinations`` so a config the menu bar could not read in
    full is reported, never overwritten.
    """
    import secrets
    import time

    from openswap import macos_keychain
    from openswap import reset_events_delivery as delivery
    from openswap.reset_events import (
        Destination,
        Filter,
        ResetEvent,
        destination_to_json,
        load_destinations,
        load_destinations_checked,
        payload,
        update_destinations,
        with_opentag,
    )

    parser = argparse.ArgumentParser(
        prog="openswap events",
        description=(
            "Reset events: send a Mac notification or a signed webhook, or tell OpenTag, when "
            "an account's 5-hour or weekly window starts, is about to end, or resets."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  openswap events                                   # list destinations
  openswap events add-webhook https://example.com/hook --windows seven_day
  openswap events set mac --enable --lead-weekly 120
  openswap events set opentag --enable              # let OpenTag use quota before it resets
  openswap events test wh_1a2b3c4d                  # send a sample event now
  openswap events remove wh_1a2b3c4d
        """,
    )
    parser.add_argument("--json", action="store_true",
                        help="Emit machine-readable JSON to stdout (with list or add-webhook)")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="action", metavar="{list,add-webhook,set,remove,test}")

    p_list = sub.add_parser("list", help="Show destinations, their filters and last errors (the default)")
    p_add = sub.add_parser("add-webhook", help="Add a webhook and print its signing secret once")
    p_add.add_argument("url", metavar="URL")
    _add_filter_args(p_add)
    for p in (p_list, p_add):
        # SUPPRESS: without it the subparser's False default would clobber a
        # pre-verb `openswap events --json` in the shared namespace.
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                       help="Emit machine-readable JSON to stdout")
    p_set = sub.add_parser("set", help="Change a destination's filter, or turn it on or off")
    p_set.add_argument("id", metavar="ID")
    _add_filter_args(p_set)
    toggle = p_set.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enabled", action="store_true", default=None, help="Turn the destination on")
    toggle.add_argument("--disable", dest="enabled", action="store_false", help="Turn the destination off")
    p_remove = sub.add_parser("remove", help="Delete a webhook and its secret")
    p_remove.add_argument("id", metavar="ID")
    p_test = sub.add_parser("test", help="Send a sample window.ending_soon to a webhook now")
    p_test.add_argument("id", metavar="ID")

    args = parser.parse_args(argv)
    json_mode = bool(getattr(args, "json", False))
    action = args.action or "list"
    if json_mode and action not in ("list", "add-webhook"):
        parser.error("--json can only be used with list or add-webhook")
    if action == "add-webhook" and (problem := delivery.validate_webhook_url(args.url)):
        p_add.error(problem)
    if action == "set" and all(
        getattr(args, name) is None
        for name in ("accounts", "windows", "events", "lead_5h", "lead_weekly", "min_left_pct", "enabled")
    ):
        p_set.error("Nothing to change; pass a filter option, --enable or --disable")

    def existing(dests):
        if not any(d.id == args.id for d in dests):
            raise ClaudeSwitchError(f"No reset events destination '{args.id}'")
        return dests

    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)
        _guard_root(switcher)
        root = switcher.backup_dir

        if action == "list":
            dests, problem = load_destinations_checked(root)
            if json_mode:
                data = {"schemaVersion": 1, "destinations": [destination_to_json(d) for d in dests]}
                if problem:
                    data["problem"] = problem
                print(json.dumps(data, indent=2))
            else:
                for d in dests:
                    print(f"{bolded(d.id)}  {d.kind}  {'on' if d.enabled else 'off'}  {d.url}".rstrip())
                    print(f"  {dimmed(_describe_filter(d.filter))}")
                    if d.last_error:
                        warning(f"  last error: {d.last_error}")
                    if d.last_failure:
                        warning(f"  last failure: {d.last_failure}")
            if problem:
                error(problem)
                sys.exit(1)
        elif action == "add-webhook":
            _warn_unknown_accounts(switcher, args)
            taken = {d.id for d in load_destinations(root)}
            dest_id = "wh_" + secrets.token_hex(4)
            while dest_id in taken:
                dest_id = "wh_" + secrets.token_hex(4)
            dest = Destination(
                id=dest_id, kind="webhook", enabled=True, url=args.url,
                filter=_apply_filter_args(Filter(), args),
            )

            def add(dests):
                if any(d.id == dest_id for d in dests):
                    raise ClaudeSwitchError("Generated id is taken; run the command again")
                return [*dests, dest]

            try:
                secret = delivery.new_secret(dest_id)
            except macos_keychain.KEYCHAIN_ERRORS as e:
                raise ClaudeSwitchError(f"Couldn't save the webhook secret in the Keychain: {e}") from None
            try:
                update_destinations(root, add)
            except BaseException:
                try:
                    delivery.delete_secret(dest_id)
                except macos_keychain.KEYCHAIN_ERRORS as e:
                    print(
                        f"Warning: {dest_id} was not added, but its Keychain secret could not be deleted: {e}",
                        file=sys.stderr,
                    )
                raise
            if json_mode:
                print(json.dumps({"schemaVersion": 1, "id": dest_id, "secret": secret}, indent=2))
            else:
                print(f"{accent('Added')} {dest_id}")
                print(f"Secret: {secret}")
                print("Save this secret now; it can't be shown again.")
        elif action == "set":
            _warn_unknown_accounts(switcher, args)

            def update(d):
                d = replace(d, filter=_apply_filter_args(d.filter, args))
                return d if args.enabled is None else replace(d, enabled=args.enabled)

            def change(dests):
                known = with_opentag(dests) if args.id == "opentag" else dests
                return [update(d) if d.id == args.id else d for d in existing(known)]

            update_destinations(root, change)
            print(f"{accent('Updated')} {args.id}")
        elif action == "remove":
            if args.id == "mac":
                raise ClaudeSwitchError("The Mac destination can't be removed; use the Mac toggle in Settings")
            if args.id == "opentag":
                raise ClaudeSwitchError("OpenTag can't be removed; use openswap events set opentag --disable")
            update_destinations(root, lambda ds: [d for d in existing(ds) if d.id != args.id])
            try:
                delivery.delete_secret(args.id)
            except macos_keychain.KEYCHAIN_ERRORS as e:
                warning(f"Removed {args.id}, but its Keychain secret could not be deleted: {e}")
            print(f"{accent('Removed')} {args.id}")
        elif action == "test":
            from openswap.worker.connect import computer_name

            dests, problem = load_destinations_checked(root)
            if problem and not any(d.id == args.id for d in dests):
                raise ClaudeSwitchError(problem)
            dest = next(d for d in existing(dests) if d.id == args.id)
            if dest.kind != "webhook":
                raise ClaudeSwitchError("Only webhooks can be tested; the menu bar sends the others")
            try:
                secret = delivery.get_secret(dest.id)
            except macos_keychain.KEYCHAIN_ERRORS as e:
                raise ClaudeSwitchError(f"Keychain unavailable: {e}") from None
            if not secret:
                raise ClaudeSwitchError("secret missing; re-add this webhook")
            now = time.time()
            reading = _sample_account_reading(switcher, args.debug)
            event = ResetEvent("window.ending_soon", "five_hour", reading, now + 1800, 61.0, ())
            body = json.dumps(payload(event, mac=computer_name(), now=now, test=True)).encode()
            try:
                delivery.post_once(dest.url, body, secret, now=now)
            except delivery.DeliveryError as e:
                raise ClaudeSwitchError(str(e)) from None
            print("delivered")
    except (ClaudeSwitchError, OSError, ValueError) as e:
        if json_mode:
            print(json.dumps(error_envelope(e), indent=2))
        else:
            error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(
            f"\n{dimmed('Operation canceled')}",
            file=sys.stderr if json_mode else sys.stdout,
        )
        sys.exit(130)



def _use_native_tls() -> None:
    """Route TLS trust decisions through the OS-native verifier.

    Claude's token endpoint (``platform.claude.com``) serves a Let's Encrypt
    chain. Python's stdlib ``ssl`` uses OpenSSL, which on Windows loads the
    system cert store as a flat set and matches CA certs by *subject name*, so a
    stale, expired duplicate of an intermediate (e.g. an old ``ISRG Root X2``
    left in the user's store) can shadow the valid path and fail verification
    with "certificate has expired" even though the served chain is valid — which
    silently breaks inactive-account token refresh. The OS-native verifiers
    (SChannel on Windows, SecureTransport on macOS) build the chain correctly
    and don't trip on the expired duplicate — the same reason Claude Code (Node,
    with its own bundled roots) is unaffected. ``truststore`` delegates to them.

    Best-effort: on any failure fall back to stdlib ``ssl`` rather than block
    the CLI over a TLS-trust nicety.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:
        pass


def _widget_command(argv: list[str]) -> int:
    """Handle ``openswap widget --install|--uninstall|--status``.

    Pre-dispatched like ``auto`` so it does not require a switcher
    (building the widget must work on a fresh machine before any account is
    added). macOS-only; the install module raises ClaudeSwitchError elsewhere.
    """
    parser = argparse.ArgumentParser(
        prog="openswap widget",
        description=(
            "Install the macOS Desktop and Notification Center widget for "
            "openswap usage. The menu bar extra writes a snapshot; this signed "
            "WidgetKit app is what macOS actually shows."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
After install, add the widget:
  Notification Center: click the date in the menu bar, Edit Widgets
  Desktop: right-click the desktop, Edit Widgets
  Look for "OpenSwap"

The menu bar extra must be running so the widget has live usage numbers.
""",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--install",
        action="store_true",
        help=(
            "Register the widget in OpenSwap.app (a source install builds it "
            "into ~/Applications with Xcode first)"
        ),
    )
    group.add_argument(
        "--uninstall",
        action="store_true",
        help=(
            "Unregister the widget (a source install also stops its host and "
            "removes ~/Applications/OpenSwap.app)"
        ),
    )
    group.add_argument(
        "--status",
        action="store_true",
        help="Report whether the widget is installed and registered",
    )
    args = parser.parse_args(argv)
    from openswap.widget_install import (
        install_widget,
        uninstall_widget,
        widget_status,
    )

    try:
        if args.install:
            result = install_widget()
            print(f"Widget installed ({result['app']}).")
            print(
                dimmed(
                    "Add it from Notification Center, or right-click the "
                    "desktop and choose Edit Widgets. Look for OpenSwap."
                )
            )
            print(dimmed("The menu bar extra must be running for live numbers."))
            return 0
        if args.uninstall:
            result = uninstall_widget()
            if result.get("unregistered"):
                print("Widget unregistered.")
            elif result.get("removed_app") or result.get("removed_plist") or result.get("was_loaded"):
                print("Widget removed.")
            else:
                print("Widget was not installed.")
            return 0
        state = widget_status()
        if state.get("bundled"):
            if not state["registered"]:
                print(f"Widget: not registered ({state['app']})")
                print(dimmed("Register it with: openswap widget --install"))
                return 0
            for where in state["registrations"]:
                print(f"Widget: registered ({where})")
            return 0
        app_state = "present" if state["app_installed"] else "missing"
        print(f"Widget app: {app_state} ({state['app']})")
        if not state["installed"] and not state["loaded"]:
            print("Widget host service is not installed.")
            print(dimmed("Install it with: openswap widget --install"))
            return 0
        host = state["state"] or ("loaded" if state["loaded"] else "stopped")
        pid = f" (pid {state['pid']})" if state["pid"] else ""
        print(f"Widget host: {host}{pid}")
        return 0
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        return 1


def _login_item_holds_the_lock(backup_dir, pid: int | None) -> int | None:
    """After ``install()`` started the login item: ask an extra launchd did
    not start (opened from Finder while Open at login was off) to step aside,
    and wait until launchd's copy holds the menu bar lock. Returns the pid
    holding it then: ``pid`` on success, another live pid when that extra is
    still running, or None."""
    if not pid:
        return None
    from openswap import menubar_instance

    holder = menubar_instance.hand_over_from_cli(backup_dir, pid)
    if holder != pid and holder is not None and not menubar_instance.process_alive(holder):
        return None  # a stale pid from an extra that has since quit
    return holder


def _say_another_copy_runs() -> None:
    warning("OpenSwap starts at login, but it is still running outside its login item.")
    print(dimmed("Quit OpenSwap from the menu bar (More › Quit); the login item then takes over."))


def _setup_command(argv: list[str]) -> int:
    """Handle ``openswap setup``: save the live Claude login, start the extra.

    The install script ends here so a fresh Mac goes from one command to an
    icon in the menu bar. Re-runnable: add_account refreshes an account that
    is already stored, and launch_agent.install re-bootstraps the service.
    No Claude login is a warning and exit 0: the extra still installs and can
    capture the account later. Any other capture failure (Keychain denied,
    lock timeout, ...) still installs the extra but exits 1, because "log in"
    is the wrong advice for it. A failed capture is reported after the extra
    so its hint is the last thing the user reads.

    In the cask's app it first moves a uv install over
    (``bundle.migrate_from_uv_install``): that stops the uv extra and rewrites
    the login item, and the install below then bootstraps the app. Migrating
    after the install would race the new extra's own start-up migration.
    """
    parser = argparse.ArgumentParser(
        prog="openswap setup",
        description=(
            "Save the Claude account you are logged into and start the "
            "menu bar extra (now, and at every login)."
        ),
    )
    parser.parse_args(argv)
    from openswap import bundle, launch_agent
    from openswap.exceptions import NotLoggedInError
    from openswap.update_check import restart_widget_agent

    try:
        bundle.refuse_uv_beside_cask("set up the menu bar extra")
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        return 1

    migration_notes: list[str] = []
    saved = False
    not_saved: tuple[str, str, int] | None = None  # (reason, hint, exit code)
    try:
        switcher = ClaudeAccountSwitcher()
        _guard_root(switcher)
        try:
            switcher.add_account()
            saved = True
        except NotLoggedInError as e:
            not_saved = (str(e), "Log into Claude Code, then run: openswap add", 0)
        except (ClaudeSwitchError, OSError) as e:
            # OSError: the backup store itself is unwritable. The extra is
            # still worth installing; the store problem is the user's fix.
            not_saved = (str(e), "When that is fixed, run: openswap add", 1)
        bundle.migrate_from_uv_install(notify=migration_notes.append)
        result = launch_agent.install()
        widget_detail = restart_widget_agent()
        pid = launch_agent._wait_for_pid(result["label"])
        holder = _login_item_holds_the_lock(switcher.backup_dir, pid)
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        if saved:
            error("Your Claude account was saved.")
        elif not_saved is not None:
            error(f"Claude account not saved: {not_saved[0]}")
            error(not_saved[1])
        error("Retry the extra with: openswap menubar --install-service")
        return 1
    except KeyboardInterrupt:
        print(f"\n{dimmed('Operation canceled')}")
        if saved:
            print(dimmed("Your Claude account was saved."))
        elif not_saved is not None:
            print(dimmed(f"Claude account not saved: {not_saved[0]}"))
            print(dimmed(not_saved[1]))
        return 130

    if pid and holder == pid:
        print("OpenSwap is running in your menu bar and starts at login.")
    elif pid and holder is not None:
        _say_another_copy_runs()
    else:
        warning("OpenSwap will start at login, but it is not running yet.")
        print(dimmed(f"  log: {result['stderr_log']}"))
    for note in migration_notes:
        warning(note)
    next_steps = []
    if not_saved is None:
        next_steps.append("Add another account: log into it in Claude Code, then run openswap add")
    if widget_detail:
        warning(f"Widget host did not restart: {widget_detail}")
        print(dimmed("Run: openswap widget --install"))
    elif bundle.is_frozen():
        # The app registers its widget when it starts; only adding it is left.
        from openswap.widget_install import ADD_WIDGET_HINT

        next_steps.append(ADD_WIDGET_HINT)
    else:
        next_steps.append("Add the desktop widget (needs Xcode): openswap widget --install")
    if next_steps:
        print()
        print(dimmed("Next:"))
        for step in next_steps:
            print(dimmed(f"  {step}"))
    if not_saved is None:
        return 0
    reason, hint, code = not_saved
    warning(f"Claude account not saved: {reason}")
    print(dimmed(hint))
    return code


def _uninstall_command(argv: list[str]) -> int:
    """Handle ``openswap uninstall [--zap] [--yes]``.

    Removes the login item, the Remote tasks worker, the Claude Code status
    line and the widget, then the app: through ``brew uninstall`` when
    Homebrew installed it (which runs the cask's hook, finding nothing left).
    ``--zap`` also deletes saved accounts, settings and logs.

    ``--homebrew-hook`` is the cask's ``uninstall script``. Homebrew runs it
    on upgrade and reinstall too, so it removes nothing unless the brew
    command that started it is an uninstall, and it always exits 0.
    """
    parser = argparse.ArgumentParser(
        prog="openswap uninstall",
        description=(
            "Remove OpenSwap from this Mac: the menu bar login item, the Remote "
            "tasks worker, the Claude Code status line, the widget, and the app. "
            "Your saved accounts stay unless you pass --zap."
        ),
    )
    parser.add_argument(
        "--zap",
        action="store_true",
        help="also delete saved accounts, settings and logs",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="do not ask before deleting (with --zap)",
    )
    parser.add_argument("--homebrew-hook", action="store_true", help=argparse.SUPPRESS)
    # The child the menu bar's Uninstall OpenSwap… starts before it quits.
    parser.add_argument("--from-app", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    from openswap import uninstall

    if args.homebrew_hook:
        return _homebrew_uninstall_hook()
    if not args.from_app:
        return _uninstall(args.zap, args.yes)
    # Its output goes to a log, in order; nobody watches it, so a failure
    # opens the log.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(line_buffering=True)
    if uninstall.wait_for_app_to_quit():
        code = _uninstall(args.zap, args.yes, from_app=True)
    else:
        # Still running, its engines could recreate what a zap deletes.
        error(
            f"Error: OpenSwap did not quit within {uninstall.APP_QUIT_TIMEOUT:.0f} seconds, "
            "so nothing was removed."
        )
        error("Quit OpenSwap, then open it and choose Uninstall OpenSwap… again.")
        code = 1
    if code:
        uninstall.show_app_log()
    return code


def _uninstall(zap: bool, assume_yes: bool, *, from_app: bool = False) -> int:
    from openswap import bundle, uninstall

    try:
        bundle.refuse_uv_beside_cask("uninstall OpenSwap")
        if zap:
            uninstall.refuse_live_sessions()
    except ClaudeSwitchError as e:
        error(f"Error: {e}")
        return 1
    if zap and not assume_yes:
        if not sys.stdin.isatty():
            error("Error: --zap deletes your saved accounts. Pass --yes to confirm.")
            return 2
        warning("--zap also deletes your saved accounts, settings and logs. This cannot be undone.")
        try:
            answer = input("Delete them? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "y":
            print(dimmed("Canceled"))
            return 1
    return uninstall.run(zap, _uninstall_say, from_app=from_app)


def _uninstall_say(line: str, error: bool = False) -> None:
    (printer.error if error else print)(line)


def _homebrew_uninstall_hook() -> int:
    from openswap import uninstall

    found = uninstall.homebrew_command()
    if found is None or found[0] not in uninstall.UNINSTALL_COMMANDS:
        # An upgrade or reinstall: the login item stays, and the cask's
        # postflight restarts the extra on the new app.
        return 0
    removal = uninstall.remove_integrations(force=True)
    for name in removal.removed:
        print(f"Removed OpenSwap's {name}.")
    for failure in removal.failed:
        print(f"Could not remove OpenSwap's {failure}", file=sys.stderr)
    if "--zap" in found[1]:
        servers = uninstall.paired_servers()
        # Homebrew's zap goes ahead either way; a profile Claude still runs on
        # keeps its Keychain item (delete_saved_logins skips it).
        try:
            uninstall.refuse_live_sessions()
        except ClaudeSwitchError as e:
            print(f"{e} Its saved login stays in the Keychain.", file=sys.stderr)
        try:
            deleted = uninstall.delete_saved_logins()
            with uninstall.worker_starts_held() as held:
                busy = uninstall.job_state_busy(removal) if held else uninstall.WORKER_LIFECYCLE_BUSY
                removed_files = uninstall.delete_data(homebrew_zap=True, keep_job_state=busy is not None)
        except ClaudeSwitchError as e:
            print(str(e), file=sys.stderr)
        else:
            if deleted:
                print(f"Deleted {deleted} saved OpenSwap login{'s' if deleted != 1 else ''} from the Keychain.")
            for path in removed_files:
                print(f"Deleted {path}")
            if busy is not None:
                print(uninstall.job_state_notice(busy))
        # Whatever failed above, Homebrew's zap trashes the settings that name
        # the pairing next, so the server is the only record left.
        for url in servers:
            print(uninstall.server_notice(url))
    return 0


def _statusline_command(argv: list[str]) -> int:
    """Handle ``openswap statusline`` (paint) and ``--install`` / ``--uninstall``.

    Pre-dispatched so paint never constructs the engine. Always exit 0 on
    paint: a crashed status line is worse than a missing name.

    ``--codex`` is paint-only (live auth.json + codex/sequence.json). Codex
    TUI has no command hook; this path never writes config.toml.
    """
    parser = argparse.ArgumentParser(
        prog=f"{_prog_name()} statusline",
        description=(
            "Opt-in Claude Code status line. Wraps your existing status line "
            "and appends the OpenSwap account name next to the percentages. "
            "With --codex, prints the live Codex account label (paint-only)."
        ),
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--install",
        action="store_true",
        help=(
            "Wrap ~/.claude/settings.json statusLine (creates one if missing, "
            "and points another OpenSwap's hook at this one)"
        ),
    )
    group.add_argument(
        "--uninstall",
        action="store_true",
        help="Restore the previous statusLine, or remove one we created",
    )
    group.add_argument(
        "--codex",
        action="store_true",
        help="Print the live Codex account label (paint-only; Codex TUI has no command hook)",
    )
    args = parser.parse_args(argv)

    from openswap import statusline as sl

    backup = paths.get_backup_root()
    config_home = paths.get_claude_config_home()

    if args.install or args.uninstall:
        try:
            if paths.migrate_legacy_backup_dir(backup):
                print(
                    f"openswap: migrated data from {paths.get_legacy_backup_root()} "
                    f"to {backup}",
                    file=sys.stderr,
                )
        except ClaudeSwitchError as e:
            error(f"Error: {e}")
            return 1

    if args.install:
        try:
            result = sl.set_installed(config_home, backup, True)
        except (ClaudeSwitchError, OSError) as e:
            error(f"Error: {e}")
            return 1
        if result.get("already"):
            print("Claude Code status line already wraps OpenSwap.")
            return 0
        if result.get("repointed"):
            print("Claude Code status line now runs this OpenSwap.")
            return 0
        if result.get("created"):
            print("Claude Code status line installed (account name only).")
        else:
            print("Claude Code status line now wraps your existing command.")
        print(dimmed("OpenSwap appends the current account name next to the percentages."))
        return 0

    if args.uninstall:
        try:
            result = sl.set_installed(config_home, backup, False)
        except (ClaudeSwitchError, OSError) as e:
            error(f"Error: {e}")
            return 1
        if result.get("restored"):
            print("Claude Code status line restored.")
        else:
            print("OpenSwap was not wrapping the Claude Code status line.")
        return 0

    if args.codex:
        try:
            from openswap.codex.auth import auth_path, codex_home

            sys.stdout.write(
                sl.paint_codex(
                    auth_file=auth_path(codex_home()),
                    sequence_path=backup / "codex" / "sequence.json",
                )
            )
        except Exception:
            pass
        return 0

    try:
        stdin = sys.stdin.read()
        wrap = sl.load_wrap(backup)
        sys.stdout.write(
            sl.paint(
                stdin,
                inner_command=wrap.get("innerCommand"),
                config_path=paths.get_global_config_path(),
                sequence_path=backup / "sequence.json",
            )
        )
    except Exception:
        pass
    return 0


def _menubar_service(args) -> int:
    """Handle ``menubar --install-service|--uninstall-service|--service-status``.

    Split out of the dispatch chain because these three share one import and
    one output shape, and because the menu bar branch below them is a
    non-returning call — folding the service paths inline would leave the
    reader tracing which branches fall through to launching the app.
    """
    from openswap import bundle, launch_agent

    if args.install_service:
        bundle.refuse_uv_beside_cask("install the menu bar service")
        result = launch_agent.install()
        print(f"Menu bar service installed ({result['label']}).")
        print(f"  plist: {result['plist']}")
        print(f"  logs:  {result['stderr_log']}")
        print(
            dimmed(
                "It starts at login from now on. Re-run this after a openswap "
                "upgrade to point launchd at the new build."
            )
        )
        from openswap.paths import get_backup_root

        pid = launch_agent._wait_for_pid(result["label"])
        holder = _login_item_holds_the_lock(get_backup_root(), pid)
        if pid and holder is not None and holder != pid:
            _say_another_copy_runs()
        return 0

    if args.uninstall_service:
        result = launch_agent.uninstall()
        if result["was_loaded"] or result["removed_plist"]:
            print("Menu bar service removed.")
        else:
            print("Menu bar service was not installed.")
        return 0

    result = launch_agent.status()
    if not result["installed"] and not result["loaded"]:
        print("Menu bar service is not installed.")
        print(dimmed("Install it with: openswap menubar --install-service"))
        return 0
    state = result["state"] or ("loaded" if result["loaded"] else "stopped")
    pid = f" (pid {result['pid']})" if result["pid"] else ""
    print(f"Menu bar service: {state}{pid}")
    print(f"  plist: {result['plist']}")
    if not result["installed"]:
        print(dimmed("launchd still has it loaded, but the plist is gone."))
    return 0


def _stamp_hand_switch(state_dir, payload) -> None:
    """A CLI switch is a hand switch: start the engine's cooldown and end its
    ownership of a key landing, exactly as the extra does after a card click.
    The switch has already happened, so a failed stamp is a warning, not an
    error."""
    if not (isinstance(payload, dict) and payload.get("switched")):
        return
    from openswap.autoswitch import record_manual_switch
    from openswap.exceptions import LockError

    try:
        record_manual_switch(state_dir)
    except (LockError, OSError) as e:
        print(
            f"Warning: switched, but could not record it for auto-switch: {e}",
            file=sys.stderr,
        )


def main() -> None:
    """Main entry point for the CLI."""
    force_utf8_output()
    # Checked before worker dispatch so a stale `cswap` launcher cannot reach
    # the worker CLI (or anything else) under the removed command name.
    if _invoked_as_removed_cswap_command():
        _migrate_legacy_cswap_state()
        error("The 'cswap' command has been removed. Use 'openswap' instead.")
        sys.exit(2)
    # The worker is a separate local process. Dispatch before legacy migration,
    # theme/TLS setup, or any account engine construction so its startup cannot
    # touch provider state or import the menu-bar UI.
    if len(sys.argv) > 1 and sys.argv[1] == "worker":
        from openswap.worker.cli import main as worker_main

        sys.exit(worker_main(sys.argv[2:]))
    # Claude Code's and Codex's hooks run this: no migration, theme or
    # engine, and nothing printed.
    if len(sys.argv) > 1 and sys.argv[1] == "attention":
        from openswap.attention import main as attention_main

        sys.exit(attention_main(sys.argv[2:]))
    # Claude Code with OpenSwap's channel; every other argument is Claude Code's.
    if len(sys.argv) > 1 and sys.argv[1] == "claude":
        from openswap.attention import launch_claude

        sys.exit(launch_claude(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "claude-desktop":
        from openswap.claude_desktop import main as desktop_main

        sys.exit(desktop_main(sys.argv[2:]))
    # Also before migration: the cask's uninstall hook runs this on every
    # brew upgrade and must not touch state on the way through.
    if len(sys.argv) > 1 and sys.argv[1] == "uninstall":
        sys.exit(_uninstall_command(sys.argv[2:]))
    _migrate_legacy_cswap_state()
    _use_native_tls()
    argv = sys.argv[1:]
    try:
        from openswap.appearance import cli_should_probe, cli_theme
        # `--json` must stay machine-readable — never probe (and emit the
        # OSC query) in that case.
        probe = cli_should_probe(argv, colors_enabled=printer.colors_enabled())
        name = cli_theme(load_ui_settings(paths.get_backup_root()).theme, colors=probe)
        printer.set_theme(name)
    except Exception:
        pass  # theme is cosmetic; never block the CLI on it

    # `auto` keeps its dedicated pre-dispatch parser.
    if argv and argv[0] == "auto":
        _auto_command(argv[1:])
        return  # only reachable in tests where sys.exit is mocked
    if argv and argv[0] == "codex":
        sys.exit(_codex_command(argv[1:]))
    if argv and argv[0] == "widget":
        sys.exit(_widget_command(argv[1:]))
    if argv and argv[0] == "statusline":
        sys.exit(_statusline_command(argv[1:]))
    if argv and argv[0] == "setup":
        sys.exit(_setup_command(argv[1:]))
    if len(sys.argv) > 1 and sys.argv[1] == "config":
        _config_command(sys.argv[2:])
        return
    if argv and argv[0] == "events":
        _events_command(argv[1:])
        return
    if argv and argv[0] == "unclaimed":
        _unclaimed_command(argv[1:])
        return
    if argv and argv[0] == "alias":
        _alias_command(argv[1:])
        return
    if argv and argv[0] == "swap":
        _swap_command(argv[1:])
        return
    if argv and argv[0] == "move":
        _move_command(argv[1:])
        return

    if argv and not argv[0].startswith("-") and argv[0] not in _KNOWN_VERBS:
        error(unknown_command_message(argv[0]))
        sys.exit(2)

    if argv and argv[0] in ("tui", "watch"):
        error(
            "The terminal dashboard is gone. Use the macOS extra "
            "or `openswap list`."
        )
        sys.exit(2)

    if argv and argv[0] in ("run", "map", "unmap"):
        error(
            "Session mode and directory maps are gone. Use the macOS extra "
            "or `openswap list` / `openswap switch`."
        )
        sys.exit(2)

    # Bare `openswap` prints help (used to open the terminal dashboard).
    # The frozen bundle launched by Finder has no terminal: run the extra.
    if _frozen_without_terminal() and not [a for a in argv if not a.startswith("-psn")]:
        argv = ["menubar"]
    if not argv:
        argv = ["--help"]

    # Memorable subcommands (`openswap switch <email>`, `openswap list`, `openswap help`, ...)
    # are rewritten to the equivalent flags so the original `--flag` interface
    # keeps working unchanged.
    argv = _translate_subcommand(argv)

    parser = argparse.ArgumentParser(
        prog=_prog_name(),
        usage="%(prog)s <command> [args] [options]",
        description="""OpenSwap: OpenSoft macOS CLI for rotating Claude Code accounts

Claude accounts:
  %(prog)s claude-desktop <action>    experimental Desktop profiles (add/list/open)
  %(prog)s list                       list managed accounts (alias: ls)
  %(prog)s status                     show the current account
  %(prog)s switch                     rotate to the next account
  %(prog)s switch <num|email>         switch to a specific account
  %(prog)s add                        save the current login as an account
  %(prog)s add-token [TOKEN|-] [--for ID]
                                      register an API key or setup-token
  %(prog)s remove <num|email>         remove an account (alias: rm)
  %(prog)s disable <num|email>        hold an account out of auto-rotation
  %(prog)s enable <num|email>         return a disabled account to rotation
  %(prog)s alias <num|email> <name>   set a short alias (--unset removes it; bare lists them)
  %(prog)s swap <a> <b>               exchange two accounts' slot numbers
  %(prog)s move <a> <slot>            assign an account to a slot (swaps if taken)
  %(prog)s auto                       auto-switch when nearing rate limits
  %(prog)s export <path>              export accounts
  %(prog)s import <path>              import accounts

Codex accounts:
  %(prog)s codex add|list|switch|remove|disable|enable|alias|export|import|swap|move|desktop

Remote tasks (tasks from Slack on this Mac):
  %(prog)s worker setup               guided setup: worker, account, folders
  %(prog)s worker status              the worker, the service link and the running task
  %(prog)s worker account [slot]      list the accounts, or pin the one used for tasks
  %(prog)s worker enable|disable      start or stop the worker
  %(prog)s worker --help              every worker command (pair, workspace, live-check, ...)

Menu bar and widgets:
  %(prog)s setup                      save the current login and start the menu bar extra
  %(prog)s menubar                    macOS menu bar extra (--install-service keeps it up)
  %(prog)s widget --install           macOS Desktop / Notification Center widget
  %(prog)s statusline --install       opt-in: wrap the Claude Code status line

Other:
  %(prog)s config [set KEY VALUE]     show or change shared policy (settings.json)
  %(prog)s events [add-webhook URL]   reset event webhooks and Mac notifications
  %(prog)s unclaimed [--purge ID]     list or drop stashed credential entries
  %(prog)s purge                      remove all openswap data
  %(prog)s uninstall [--zap]          remove OpenSwap from this Mac (--zap: and its data)
  %(prog)s help                       show this help""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Flags combine with subcommands:
  %(prog)s switch --strategy best           # pick the account with most quota left
  %(prog)s switch --strategy next-available # rotate, skipping rate-limited accounts
  %(prog)s switch user@example.com
  %(prog)s list --token-status
  %(prog)s list --json
  %(prog)s add --slot 3                      # add to a specific slot
  %(prog)s add-token sk-ant-api03-... --email me@example.com
  %(prog)s add-token sk-ant-oat01-... --email me@example.com
  %(prog)s add-token sk-ant-api03-... --for 2   # API credit for account 2
  %(prog)s auto --once                       # single auto-switch tick (cron-friendly)
  %(prog)s config set autoswitch.threshold 80

The original flag spellings (%(prog)s --switch, %(prog)s --list, ...) keep working.
        """,
    )

    # Version and debug flags (outside mutually exclusive group)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--token-status",
        action="store_true",
        help="Show source-labeled OAuth token diagnostics (use with 'list')",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help=(
            "Emit machine-readable JSON to stdout (use with 'list', 'status', "
            "or 'switch'). See README 'JSON output for scripting'."
        ),
    )
    parser.add_argument(
        "--strategy",
        choices=["best", "next-available"],
        metavar="{best,next-available}",
        help=(
            "With bare 'switch': pick the target by remaining 5h/7d quota. "
            "'best' jumps to the account with the most headroom; "
            "'next-available' rotates to the next account, skipping any at their limit"
        ),
    )
    parser.add_argument(
        "--model",
        metavar="NAMES",
        help=(
            "With 'switch --strategy': also count these models' per-model "
            "weekly limits when comparing accounts (comma-separated display "
            "names, or 'all'). Defaults to the autoswitch.model setting"
        ),
    )
    parser.add_argument(
        "--slot",
        type=int,
        metavar="NUM",
        help="Specify slot number when adding account (use with 'add' or 'add-token')",
    )
    parser.add_argument(
        "--email",
        metavar="EMAIL",
        help=(
            "Email address for the account. Optional with 'add-token'; "
            "defaults to setup-token-{slot}@token.local (or "
            "api-key-{slot}@token.local for API keys) since these tokens "
            "carry no real email metadata."
        ),
    )
    parser.add_argument(
        "--for",
        dest="credit_for",
        metavar="NUM|EMAIL|ALIAS",
        help=(
            "With 'add-token': link this API key to a subscription account as "
            "its API credit. Auto-switch uses it at the limit when no subscription "
            "has known room (on failover only when a subscription was measured or "
            "none is in rotation), and returns to a subscription once one has room. "
            "Claude Code on the key spends credit bought in the Claude Console; the "
            "monthly API credit included with Max and Team doesn't cover it. To cap "
            "its spend, give the key its own Console workspace with a spend limit."
        ),
    )
    parser.add_argument(
        "--account",
        metavar="NUM|EMAIL",
        help="Limit export to one account (use with 'export')",
    )
    parser.add_argument(
        "--alias",
        metavar="NAME",
        help="Set a short display alias for the account (use with 'add')",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Overwrite existing accounts during import; with 'switch <num|email>', "
            "activate the stored credentials without backing up the current "
            "login first"
        ),
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Include full ~/.claude.json in export (default: oauthAccount only)",
    )
    parser.add_argument(
        "--install-service",
        action="store_true",
        help=(
            "With 'menubar': install a launchd LaunchAgent so the menu bar "
            "starts at login and restarts on crash (macOS)"
        ),
    )
    parser.add_argument(
        "--uninstall-service",
        action="store_true",
        help="With 'menubar': stop the LaunchAgent and remove its plist (macOS)",
    )
    parser.add_argument(
        "--service-status",
        action="store_true",
        help=(
            "With 'menubar': report whether the LaunchAgent is installed "
            "and running"
        ),
    )

    # Legacy `--flag` interface. Still fully supported (bare subcommands rewrite
    # into these, see _translate_subcommand), but hidden from --help so the
    # subcommands shown in the description are the one documented interface.
    # The group is not `required` because the "no command" case is handled
    # explicitly below (a required group with every member suppressed prints a
    # broken empty-list error).
    group = parser.add_mutually_exclusive_group(required=False)
    group.add_argument(
        "--add-account",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--remove-account",
        metavar="NUM|EMAIL",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--disable-account",
        metavar="NUM|EMAIL",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--enable-account",
        metavar="NUM|EMAIL",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--list",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--switch",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--switch-to",
        metavar="NUM|EMAIL",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--status",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--purge",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--export",
        metavar="PATH",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--import",
        dest="import_",
        metavar="PATH",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--menubar",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--upgrade",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    group.add_argument(
        "--add-token",
        metavar="TOKEN|-",
        nargs="?",
        const="",
        help=argparse.SUPPRESS,
    )

    args = parser.parse_args(argv)

    # No action selected: emit a clean, subcommand-oriented message rather than
    # the raw argparse "one of the arguments ... is required" (which would list
    # the now-hidden legacy flags). Value actions can be falsy-but-set
    # (--add-token uses const=""), so test those with `is not None`.
    if not (
        args.add_account
        or args.list
        or args.switch
        or args.status
        or args.purge
        or args.menubar
        or args.upgrade
        or args.remove_account is not None
        or args.disable_account is not None
        or args.enable_account is not None
        or args.switch_to is not None
        or args.export is not None
        or args.import_ is not None
        or args.add_token is not None
    ):
        parser.error("no command given — try '%(prog)s help'" % {"prog": _prog_name()})

    if args.token_status and not args.list:
        parser.error("--token-status can only be used with 'list'")

    if args.json and not (args.list or args.status or args.switch or args.switch_to):
        parser.error("--json can only be used with 'list', 'status', or 'switch'")

    if args.json and args.token_status:
        # Token status is not part of the JSON v1 schema; reject rather than
        # silently ignore it (a future additive field can add it).
        parser.error("--token-status cannot be combined with --json")

    if args.strategy is not None and not args.switch:
        parser.error("--strategy can only be used with bare 'switch'")

    if args.model is not None and args.strategy is None:
        # Meaningless on a direct-target switch or plain rotation — nothing
        # usage-aware reads it there, so reject loudly rather than ignore.
        parser.error(
            "--model can only be used with 'switch --strategy best' or "
            "'switch --strategy next-available'"
        )

    if args.slot is not None and not (args.add_account or args.add_token is not None):
        parser.error("--slot can only be used with 'add' or 'add-token'")

    if args.email is not None and args.add_token is None:
        parser.error("--email can only be used with 'add-token'")

    if args.credit_for is not None and args.add_token is None:
        parser.error("--for can only be used with 'add-token'")

    if args.account is not None and not args.export:
        parser.error("--account can only be used with 'export'")

    if args.alias is not None and not args.add_account:
        parser.error("--alias can only be used with 'add'")

    if args.force and not (args.import_ or args.switch_to):
        parser.error("--force can only be used with 'import' or 'switch <num|email>'")

    if args.full and not args.export:
        parser.error("--full can only be used with 'export'")

    if (
        args.install_service or args.uninstall_service or args.service_status
    ) and not args.menubar:
        parser.error(
            "--install-service, --uninstall-service and --service-status "
            "can only be used with 'menubar'"
        )

    # Self-upgrade runs before switcher init so we don't touch config/keychain
    # just to upgrade the tool itself.
    if args.upgrade:
        from openswap.update_check import run_self_upgrade

        try:
            sys.exit(run_self_upgrade())
        except KeyboardInterrupt:
            print(f"\n{dimmed('Upgrade canceled')}")
            sys.exit(130)

    # Initialize switcher and dispatch under a single error handler so
    # init-time failures (e.g. MigrationError on a backup-dir collision)
    # are presented like every other ClaudeSwitchError: clean stderr line,
    # exit 1, no traceback.
    # JSON-capable commands return a payload; the CLI is the single point that
    # serializes it (so no command writes JSON to stdout itself).
    payload: dict | None = None
    try:
        switcher = ClaudeAccountSwitcher(debug=args.debug)

        # Check for root (unless in container) - POSIX only
        if sys.platform != "win32":
            if os.geteuid() == 0 and not switcher._is_running_in_container():
                error("Error: Do not run this script as root (unless running in a container)")
                sys.exit(1)

        if args.add_account:
            switcher.add_account(slot=args.slot, alias=args.alias)
        elif args.add_token is not None:
            switcher.add_account_from_token(
                token=args.add_token,
                email=args.email,
                slot=args.slot,
                credit_for=args.credit_for,
            )
        elif args.remove_account:
            switcher.remove_account(args.remove_account)
        elif args.disable_account is not None:
            switcher.set_account_disabled(args.disable_account, True)
        elif args.enable_account is not None:
            switcher.set_account_disabled(args.enable_account, False)
        elif args.list:
            payload = switcher.list_accounts(
                show_token_status=args.token_status,
                json_output=args.json,
            )
            if not args.json:
                from openswap.codex.engine import CodexEngine

                codex = CodexEngine(debug=args.debug)
                if codex.accounts_snapshot(fetch=set()).accounts:
                    print()
                    print(accent("Codex"))
                    codex.list_accounts()
        elif args.switch:
            from openswap.settings import load_settings, parse_model_names

            # Only the usage-aware strategies read model limits: --model wins;
            # otherwise the persistent autoswitch.model setting applies
            # (announced by switch(), never silently).
            if args.strategy is None:
                models, model_source = (), None
            elif args.model is not None:
                models, model_source = parse_model_names(args.model), "cli"
            else:
                models = parse_model_names(load_settings(switcher.backup_dir).model)
                model_source = "autoswitch.model" if models else None
            payload = switcher.switch(
                strategy=args.strategy,
                json_output=args.json,
                models=models,
                model_source=model_source,
            )
            if payload is not None and models:
                payload["models"] = list(models)
                payload["modelSource"] = model_source
            _stamp_hand_switch(switcher.backup_dir, payload)
        elif args.switch_to:
            payload = switcher.switch_to(
                args.switch_to, json_output=args.json, force=args.force
            )
            _stamp_hand_switch(switcher.backup_dir, payload)
        elif args.status:
            payload = switcher.status(json_output=args.json)
        elif args.purge:
            switcher.purge()
        elif args.export:
            from openswap.transfer import export_accounts

            export_accounts(switcher, args.export, account=args.account, full=args.full)
        elif args.import_:
            from openswap.transfer import import_accounts

            import_accounts(switcher, args.import_, force=args.force)
        elif args.menubar:
            if sys.platform != "darwin":
                error("The menu bar is only available on macOS.")
                sys.exit(1)
            if args.install_service or args.uninstall_service or args.service_status:
                sys.exit(_menubar_service(args))
            # The cask's app moves a uv install over on every start; once
            # done it is a no-op, and it logs rather than raises. Then it
            # registers its widget if macOS has not (after the migration,
            # which may retire the old widget host first).
            from openswap import bundle

            if bundle.is_frozen():
                bundle.migrate_from_uv_install()
                from openswap.widget_install import register_on_start_in_background

                register_on_start_in_background()
            # menubar is import-safe without the extra; a missing rumps
            # surfaces from run() as a ClaudeSwitchError with the install hint.
            from openswap.codex.engine import CodexEngine
            from openswap.menubar import run as menubar_run

            sys.exit(menubar_run(switcher, codex=CodexEngine()))
    except ClaudeSwitchError as e:
        # In JSON mode keep stdout pure JSON: emit the structured error envelope
        # there (exit 1) instead of a red stderr line.
        if args.json:
            print(json.dumps(error_envelope(e), indent=2))
        else:
            error(f"Error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        # Route the cancellation note to stderr in JSON mode so stdout stays
        # parseable (the guarantee covers completion / handled errors, not Ctrl-C).
        print(
            f"\n{dimmed('Operation canceled')}",
            file=sys.stderr if args.json else sys.stdout,
        )
        sys.exit(130)

    if args.json and payload is not None:
        print(json.dumps(payload, indent=2))

    # Passive update notification (never fails). Skipped after --purge so we
    # don't immediately recreate <backup_root>/cache/update_check.json inside
    # the directory we just deleted. Skipped after --upgrade as a safety guard
    # in case the dispatch is later refactored to fall through. Terminal only:
    # a script or pipe (`openswap list | grep`) should never wait on the
    # release check.
    if not args.purge and not args.upgrade and not args.json and _output_on_terminal():
        from openswap.update_check import check_for_update

        msg = check_for_update(__version__)
        if msg:
            print(f"\n{muted(msg)}", file=sys.stderr)


if __name__ == "__main__":
    main()
