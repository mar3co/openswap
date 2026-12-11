"""OpenSwap account engine: (email, organizationUuid) matching and identifier resolution."""

from __future__ import annotations

from openswap.engine.notes import *  # noqa: F403


@dataclasses.dataclass(frozen=True)
class IdentityDrift:
    """``~/.claude.json`` names ``config_slot`` while the live credential is
    ``owner_slot``'s: something other than a switch rewrote the identity.

    ``outcome``:

    - ``"observed"``: the live credential is attributed to ``owner_slot``
      (display text; several slots when backups share its lineage) and the config
      names something else: another slot, or an unmanaged login
      (``config_slot`` None).
    - ``"unattributed"``: the credential is absent, or (under a managed
      config) matches no backup: rotated since the last resync, or a login in
      progress. Neither a drift nor consistent yet; ``owner_slot`` is None.
    - ``"indeterminate"``: a degraded live read, or an unreadable backup or
      config, left nothing established (both slots None).
    """

    config_slot: str | None
    owner_slot: str | None
    outcome: str
    # The exact ``(email, organizationUuid)`` the config named. ``config_slot``
    # is None for EVERY unmanaged login, so the slot alone cannot tell one
    # observed identity from a different login that replaced it.
    config_identity: tuple[str, str] | None = dataclasses.field(
        default=None, compare=False
    )


def credential_owner_slots(
    live_fp: str | None, backup_fps: dict[str, str | None]
) -> list[str]:
    """Slots whose stored backup shares the live credential's lineage.

    None (a fresh ``/login``, or a rotation no collect pass has resynced yet)
    and several (one account captured into two slots) are different states:
    only the first can be a login openswap does not manage, and the second
    still says whether the config names one of them.
    """
    if not live_fp:
        return []
    return [num for num, fp in backup_fps.items() if fp == live_fp]


def normalized_identity(email: str | None, org_uuid: str | None) -> tuple[str, str]:
    """``(email, organizationUuid)`` in comparable form: a slot's row and
    ``.claude.json`` may differ in case."""
    return (email or "").casefold(), (org_uuid or "").lower()


class IdentityMixin:
    """(email, organizationUuid) matching and identifier resolution."""

    def _validate_email(self, email: str) -> bool:
        """Validate email format."""
        pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        return bool(re.match(pattern, email))

    def resolve_account(self, identifier: str) -> tuple[str, str, str]:
        """Resolve NUM|EMAIL to (account_num, email, organizationUuid).

        Unlike switch_to/remove_account, ambiguity is a hard error rather
        than an interactive prompt: isolated-profile bootstrap (kickoff)
        cannot prompt, so callers need a deterministic resolution.

        Raises:
            AccountNotFoundError: identifier doesn't match any account.
            ConfigError: email matches multiple accounts.
        """
        self._get_sequence_data_migrated()
        account_num = self._resolve_account_identifier(identifier)
        if not account_num:
            raise AccountNotFoundError(
                f"No account found with identifier: {identifier}"
            )
        data = self._get_sequence_data() or {}
        record = data.get("accounts", {}).get(account_num)
        if not record:
            raise AccountNotFoundError(f"Account-{account_num} does not exist")
        return (
            account_num,
            record.get("email", ""),
            record.get("organizationUuid", "") or "",
        )

    def current_account_number(self) -> str | None:
        """Slot of the live login; ``None`` when there is none or it's unmanaged.

        Deliberately no fallback to the recorded ``activeAccountNumber``: an
        unmanaged live login must return ``None`` — never a guessed slot — so
        the auto-switch engine can't evaluate the wrong account's usage and
        overwrite a login openswap doesn't own (``_perform_switch`` would take
        the no-backup direct-activation path). Use :meth:`has_live_login` to
        tell the two ``None`` cases apart.
        """
        identity = self.live_identity()
        return None if identity is None else self.account_number_for(*identity)

    def account_number_for(self, email: str, org_uuid: str) -> str | None:
        """Slot saved for exactly ``(email, organizationUuid)``, else ``None``."""
        return self._find_account_slot(self._get_sequence_data() or {}, email, org_uuid)

    def identity_drift(self) -> IdentityDrift | None:
        """Whether the config identity and the live credential disagree.

        Called by the extra. Other Claude surfaces rewrite ``oauthAccount``
        without touching the credential (#46), which reads everywhere else
        here as an account change nobody made. Read-only, and takes no lock,
        so a single ``"observed"`` can be the middle of a switch or a login
        (each writes the config and the credential as two steps): callers
        must see it persist before believing it.

        None means nothing to report: consistent, logged out, or a login
        openswap does not manage running on its own credential. A degraded live read may be
        a superseded generation (on macOS Claude Code rotates keychain-only, so
        the plaintext fallback lags), an unreadable backup could be the second
        owner that makes the match ambiguous, and a credential no backup
        attributes says nothing about whose it is. None of those is evidence
        either way, so none of them may read as "no drift". Nor may a config
        caught mid-write: Claude Code rewrites it constantly, and a torn read
        taken for "logged out" would disarm the caller over a drift that is
        still there.
        """
        try:
            triple = self._get_current_identity_triple(strict=True)
            if triple is None:
                return None
            roster = self._get_sequence_data() or {}
        except ConfigError:
            return IdentityDrift(None, None, "indeterminate")
        config_identity = triple[:2]
        active = self._read_active_credentials()
        if active.degraded or active.value is None:
            return IdentityDrift(None, None, "indeterminate")
        backup_fps: dict[str, str | None] = {}
        for num, acc in (roster.get("accounts") or {}).items():
            backup, unreadable = self._read_account_credentials_ex(
                num, acc.get("email") or ""
            )
            if unreadable:
                return IdentityDrift(None, None, "indeterminate")
            backup_fps[num] = oauth.credential_fingerprint(backup)
        live_fp = oauth.credential_fingerprint(active.value)
        owners = credential_owner_slots(live_fp, backup_fps)
        config_slot = self._find_account_slot(roster, *config_identity)
        if owners:
            if config_slot in owners:
                return None
            return IdentityDrift(
                config_slot,
                "'s or Account-".join(sorted(owners)),
                "observed",
                config_identity,
            )
        if live_fp and config_slot is None:
            # A login openswap does not manage, running on its own credential.
            # A managed slot's credential that rotated since its last resync
            # looks the same under an unmanaged config, and is missed here:
            # retrying that would retry every genuine unmanaged login forever.
            return None
        return IdentityDrift(config_slot, None, "unattributed", config_identity)

    def saved_organizations(self, email: str) -> dict[str, str]:
        """``{organizationUuid: organizationName}`` of the slots saved for
        ``email``, keyed and matched as ``normalized_identity`` compares."""
        accounts = (self._get_sequence_data() or {}).get("accounts") or {}
        wanted = normalized_identity(email, "")[0]
        saved = {}
        for account in accounts.values():
            saved_email, org = normalized_identity(account.get("email"), account.get("organizationUuid"))
            if saved_email == wanted:
                saved[org] = account.get("organizationName") or ""
        return saved

    def has_live_login(self) -> bool:
        """Whether ``~/.claude.json`` carries any live account identity."""
        return self.live_identity() is not None

    def live_identity(self) -> tuple[str, str] | None:
        """Current ``(email, organizationUuid)`` from ``~/.claude.json``.

        Public Extra ABI. Same Gmail, two orgs, two identities. ``None`` when
        there is no live login (not a roster ``activeAccountNumber`` guess).
        """
        return self._get_current_account()

    def _get_current_account(self) -> tuple[str, str] | None:
        """Current ``(email, organization_uuid)`` from ``.claude.json``.

        Delegates so there is ONE reader: two copies of this drifted apart
        once already, over whether a null ``accountUuid`` normalises to "".
        """
        triple = self._get_current_identity_triple()
        return None if triple is None else triple[:2]

    def slot_identity(self, num: str | int) -> tuple[str, str] | None:
        """Stored ``(email, organizationUuid)`` for a managed slot, or None."""
        data = self._get_sequence_data() or {}
        acc = (data.get("accounts") or {}).get(str(num)) or {}
        email = acc.get("email") or ""
        if not email:
            return None
        return email, acc.get("organizationUuid") or ""

    def _get_current_identity_triple(
        self, *, strict: bool = False
    ) -> tuple[str, str, str] | None:
        """``(email, org_uuid, account_uuid)`` from ONE read of ``.claude.json``.

        None means no login to capture. With ``strict=True`` an unreadable or
        malformed config raises ``ConfigError`` instead of looking logged out.

        ``add_account`` used to read the config for its identity and again
        near the write. A ``/login`` landing in between pairs one account's
        token with another's metadata -- the exact class
        ``_reject_foreign_credential_capture`` exists to close, so the guard
        must not widen it.
        """
        config_path = self._get_claude_config_path()
        if not config_path.exists():
            return None
        data = self._read_json(config_path, strict=strict)
        if not data:
            return None
        oauth_account = data.get("oauthAccount")
        if oauth_account is None:
            return None
        if not isinstance(oauth_account, dict):
            if strict:
                raise ConfigError(
                    f"{config_path} has a malformed oauthAccount entry. "
                    "Repair or move it, then retry."
                )
            return None
        email = oauth_account.get("emailAddress", "")
        if not email:
            return None
        return (
            email,
            oauth_account.get("organizationUuid", "") or "",
            oauth_account.get("accountUuid", "") or "",
        )

    def _live_identity_matches(self, email: str, org_uuid: str) -> bool:
        """Whether the live config identity is (email, org_uuid) right now.

        The under-lock TOCTOU identity re-check shared by the locked refresh
        and the rotated-backup resync: a switch or /login landing between a
        caller's pre-lock read and its lock acquisition changes this identity,
        and a mismatch means the live store is no longer the caller's account
        — nothing there is its to adopt, consume, or overwrite. Compares the
        organization too: two managed slots may share an email across orgs.
        """
        identity = self._get_current_account()
        return identity is not None and identity == (email, org_uuid or "")

    def _live_identity_for(
        self, email: str, org_uuid: str
    ) -> tuple[str, str, str] | None:
        """The live config's identity triple when it is this slot's account, else None.

        Strict, unlike ``_live_identity_matches``: an unreadable or malformed
        config raises ``ConfigError`` rather than looking like another
        account. Compares via ``normalized_identity``.
        """
        live = self._get_current_identity_triple(strict=True)
        if live and normalized_identity(*live[:2]) == normalized_identity(email, org_uuid):
            return live
        return None

    def _resolved_matches_slot_identity(
        self, account_num: str, resolved: dict, credentials: str
    ) -> bool | None:
        """Whether an oracle-resolved identity is this slot's account.

        ``resolved`` is a ``fetch_oauth_profile`` result (non-empty
        ``uuid``; ``email``/``organizationUuid`` possibly None) for the
        login ``credentials``. Uuid-first,
        like ``_classify_outgoing_credential``: uuids are stable where an
        email can be recycled across accounts. Tri-state:

        - True: same account (a uuid match ``_uuid_owners`` attributes to
          this slot alone, or — when the slot has no stored uuid — an exact
          (email, org) match with the resolved org structurally present).
        - False: definitively another account (uuid conflict, a uuid
          match ``_uuid_owners`` doesn't attribute to this slot, a
          matching email under a different org — sibling accounts share
          emails across orgs — or a structurally complete resolved identity
          that matches neither field). Safe to cache.
        - None: unverifiable (slot has no uuid and the resolved identity
          is too partial to condemn or affirm, or slots sharing this uuid
          that the login's plan can't tell apart). Must be treated like a
          probe failure — never cached.
        """
        own = self.account_identity(account_num)
        r_uuid = (resolved.get("uuid") or "").strip()
        r_email = resolved.get("email")
        r_org = resolved.get("organizationUuid")
        if r_uuid and own["uuid"]:
            if r_uuid != own["uuid"]:
                return False
            owners = self._uuid_owners(
                self._get_sequence_data() or {}, r_uuid, r_org or "",
                credentials, account_num,
            )
            if account_num not in owners:
                return False
            return True if len(owners) == 1 else None
        # Slot predates uuid tracking (add-token placeholder). Email alone
        # cannot affirm ownership — the same email legitimately exists
        # across personal/org accounts (the reason _live_identity_matches
        # compares the org too). Affirm only an exact (email, org) match
        # with the resolved org structurally present; a missing resolved
        # org can't be compared, so it is unverifiable — never
        # affirmative, never condemning. On a match,
        # record the resolved uuid so future verdicts are uuid-positive.
        if r_email and r_email == own["email"]:
            if r_org is None:
                return None
            if (r_org or "") == own["organizationUuid"]:
                self.backfill_account_uuid(
                    account_num, r_uuid,
                    expected_email=r_email, expected_org=r_org or "",
                )
                return True
            return False
        if r_email and r_org is not None:
            return False
        return None

    def _lineage_key(
        self, account_num: str, email: str, fingerprint: str
    ) -> tuple[str, str, str, str, str, str, tuple[tuple[str, str], ...]]:
        """``_probe_verdicts`` key for a credential lineage, bound to the
        caller's account email AND the slot's full stored identity (email,
        org, uuid): a slot re-created for a different account — same
        number, same email across orgs, even an add-token record whose
        stored email changed while org and uuid stayed blank — must not
        inherit verdicts issued for its predecessor. The (slot, org) pairs of
        other slots sharing its uuid are part of the key too, since they
        decide which slot owns a login (#315). Any mismatch on any
        component makes the lookup MISS (conservative: re-probe). Built
        fresh at every consult; slot mutations hold the account FileLock,
        so a consult under that lock also revalidates the identity the
        verdict was issued against.

        Accepted identity-model limit, not closed here: a uuid-less,
        org-less record removed and re-added with the SAME email is
        indistinguishable from its predecessor — the (email, org)
        composite IS identity for such records throughout the codebase
        (the switch-path classifier shares the property), so a slot
        generation counter would add state without adding evidence."""
        own = self.account_identity(account_num)
        accounts = (self._get_sequence_data() or {}).get("accounts", {})
        siblings = tuple(sorted(
            (num, acct.get("organizationUuid", "") or "")
            for num, acct in accounts.items()
            if own["uuid"] and num != account_num
            and (acct.get("uuid") or "").strip() == own["uuid"]
        ))
        return (
            account_num, email, own["email"], own["organizationUuid"],
            own["uuid"], fingerprint, siblings,
        )

    def _uuid_owners(
        self, data: dict, uuid: str, organization_uuid: str,
        credentials: str, prefer: str,
    ) -> list[str]:
        """Slots a login resolved to (``uuid``, ``organization_uuid``) may
        belong to: none, one, or several when OpenSwap can't tell (#315).

        Personal and organization slots of one account share its uuid. A slot
        is a candidate when it records the resolved organization, records
        none, or the answer has none; ``prefer`` recording the resolved
        organization owns the login outright. When another slot shares the
        uuid and a candidate records no organization or the answer has none,
        candidates whose saved login is on another kind of plan than this
        login are ruled out. Candidates left in one organization (recording
        the same one, or all on personal plans like this login, since an
        account has one personal organization) are one owner, ``prefer``
        when among them.
        """
        accounts = data.get("accounts", {})
        orgs = {
            num: acct.get("organizationUuid", "") or ""
            for num, acct in accounts.items()
            if (acct.get("uuid") or "").strip() == uuid
        }
        if organization_uuid and orgs.get(prefer) == organization_uuid:
            return [prefer]
        candidates = [
            n for n, org in orgs.items()
            if not organization_uuid or not org or org == organization_uuid
        ]
        if len(orgs) > 1 and not all(orgs[n] and orgs[n] == organization_uuid for n in candidates):
            plan = oauth.plan_kind(credentials)
            plans = {
                n: oauth.plan_kind(self._read_account_credentials(n, accounts[n].get("email", "")))
                for n in candidates
            }
            if plan:
                candidates = [n for n in candidates if plans[n] in (plan, None)]
            if len(candidates) > 1 and not (
                len({orgs[n] for n in candidates}) == 1 and orgs[candidates[0]]
                or plan == "personal" and all(plans[n] == "personal" for n in candidates)
            ):
                return candidates
        return [prefer if prefer in candidates else candidates[0]] if candidates else []

    @staticmethod
    def _find_account_slot(
        data: dict, email: str, organization_uuid: str
    ) -> str | None:
        """Return the slot key for the account matching (email, organizationUuid), else None."""
        for num, account in data.get("accounts", {}).items():
            if (account.get("email") == email and
                    account.get("organizationUuid", "") == organization_uuid):
                return num
        return None

    def _account_exists(self, email: str, organization_uuid: str) -> bool:
        """Check if account exists by (email, organizationUuid) composite key."""
        data = self._get_sequence_data()
        if not data:
            return False
        return self._find_account_slot(data, email, organization_uuid) is not None

    @staticmethod
    def _get_display_tag(email: str, org_name: str, org_uuid: str) -> str:
        """Return display tag for an account's org context."""
        return org_name if org_name else "personal"

    def _resolve_account_identifier(self, identifier: str) -> str | None:
        """Resolve account identifier (number, alias, or email) to account number.

        Resolution precedence: number -> alias -> email.

        Raises:
            ConfigError: if the email matches multiple accounts (ambiguous).
        """
        if identifier.isdigit():
            return identifier

        data = self._get_sequence_data()
        if not data:
            return None

        alias_match = self._find_account_by_alias(identifier)
        if alias_match is not None:
            return alias_match

        matches = [
            num for num, account in data.get("accounts", {}).items()
            if account.get("email") == identifier
        ]

        if len(matches) == 0:
            return None
        if len(matches) == 1:
            return matches[0]

        details = ", ".join(
            f"{num} [{data['accounts'][num].get('organizationName') or 'personal'}]"
            for num in matches
        )
        raise ConfigError(
            f"Email '{identifier}' is ambiguous — matches accounts: {details}. "
            f"Use account number instead (e.g., openswap --switch-to 1)."
        )

    def _live_matches_slot_backup(self, slot: str, email: str) -> bool:
        """Whether the live credential is provably the slot's stored lineage.

        Byte or refresh-token-fingerprint equality against the slot's backup.
        Used to make self-switch short-circuits provenance-aware: a no-op is
        only safe when live state matches what the slot holds — when they
        have diverged, the switch should run so ``_perform_switch`` can
        classify the live bytes (re-sync or preserve) instead of silently
        leaving the divergence in place. Unreadable/empty live credentials
        return True (keep the no-op: forcing a switch on missing evidence
        would fail later anyway).
        """
        try:
            live = self._read_credentials()
        except Exception:
            return True
        if not live:
            return True
        backup = self._read_account_credentials(slot, email)
        if not backup:
            return False
        return live == backup or (
            oauth.credential_fingerprint(live)
            == oauth.credential_fingerprint(backup)
        )
