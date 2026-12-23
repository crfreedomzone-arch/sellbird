"""Pre-send gate for outbound SMS: STOP is refreshed from the HP before every text.

Decisions (approved 2026-12-21, see data/internal/proyecto-maestro-homelab-sellbird.md 13.23):
- Applies to every outbound SMS. Email and calls do not pass through here.
- Before each SMS: ask the HP for pending rows, apply every STOP, then ack the
  STOPs that were applied. Only then decide.
- HP unreachable, auth refused, or any error while refreshing: block the SMS.
- Last successful refresh older than MAX_SYNC_AGE: block.
- A number with a STOP is blocked for good in this gate. STOP has priority.

This module does not write to the Sellbird database. The caller supplies
apply_stop (how a STOP is recorded) and the sync source (how the HP is asked).
Wiring it into sellbird.texting.send_approved is a separate step that needs
its own authorization.

Residual risk, accepted: a STOP that reaches the HP after the refresh and
before the provider call is not seen by that send. Documented in 13.23.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol

MAX_SYNC_AGE = timedelta(minutes=15)


class SyncError(Exception):
    """The HP could not be asked, refused the token, or answered badly."""


class SyncSource(Protocol):
    def pending(self) -> list[dict]:
        """Pending rows: dicts with id, dedupe_key, event_type, phone. Raises SyncError."""

    def ack(self, ids: list[int]) -> None:
        """Mark these ids as applied on the HP. Raises SyncError."""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "code": self.code, "reason": self.reason}


ALLOWED = Decision(True)


class SmsGate:
    def __init__(self, source: SyncSource, apply_stop: Callable[[str, str], None],
                 *, journal=None, last_success: datetime | None = None,
                 is_blocked: Callable[[str], bool] | None = None):
        self._source = source
        self._apply_stop = apply_stop
        # Durable block list (the Sellbird database). Survives a restart, unlike self._stopped.
        self._is_blocked = is_blocked
        self._journal = journal                # optional: an HpSyncStore; see hp_sync_store.py
        self._last_success: datetime | None = last_success   # restored from the journal on start
        self._applied_keys: set[str] = set()   # STOPs already recorded (idempotent)
        self._stopped: set[str] = set()        # numbers with a STOP, for good
        self._unacked: set[int] = set()        # applied here, not yet acked on the HP

    @property
    def last_success(self) -> datetime | None:
        return self._last_success

    def refresh(self, now: datetime | None = None) -> None:
        """Ask the HP, apply STOPs, ack the applied ones. Raises SyncError on failure.

        Every attempt is written to the journal when one is set. A journal write
        that fails does not change the decision (see hp_sync_store)."""
        moment = now or datetime.now(timezone.utc)
        try:
            applied = self._refresh()
        except SyncError:
            self._note(False, 0, moment)
            raise
        self._last_success = moment
        self._note(True, applied, moment)

    def _note(self, ok: bool, stops: int, moment: datetime) -> None:
        if self._journal is None:
            return
        try:
            self._journal.record(ok=ok, stops_applied=stops, when=moment)
        except Exception:
            pass  # the journal is a record, not a gate: the decision above is already made

    def _refresh(self) -> int:
        rows = self._source.pending()
        if not isinstance(rows, list):
            raise SyncError("HP answered something that is not a list")
        applied = 0
        for row in rows:
            if row.get("event_type") != "stop":
                continue
            phone, key = row["phone"], row["dedupe_key"]
            if key not in self._applied_keys:
                try:
                    self._apply_stop(phone, key)
                except Exception as e:
                    # Not saved: hold everything and leave this row unacked, so the HP keeps it.
                    raise SyncError(f"could not save a STOP ({type(e).__name__})") from e
                self._applied_keys.add(key)
                applied += 1
            self._stopped.add(phone)
            self._unacked.add(int(row["id"]))
        if self._unacked:
            self._source.ack(sorted(self._unacked))
            self._unacked.clear()
        return applied

    def check(self, phone: str, now: datetime | None = None) -> Decision:
        """May an SMS go to this number right now? Call immediately before sending."""
        moment = now or datetime.now(timezone.utc)
        try:
            self.refresh(moment)
        except SyncError as e:
            return Decision(False, "hp_unavailable",
                            f"could not verify STOP status with the HP ({e}); SMS held")
        if moment - self._last_success > MAX_SYNC_AGE:
            return Decision(False, "sync_stale", "last successful sync is older than 15 minutes")
        if phone in self._stopped:
            return Decision(False, "stop_received", "this number replied STOP; nothing more is sent")
        if self._is_blocked is not None:
            try:
                blocked = self._is_blocked(phone)
            except Exception:
                # Cannot read the block list: fail closed, and do not pause the campaign for it.
                return Decision(False, "stop_check_failed", "could not read the block list; SMS held")
            if blocked:
                return Decision(False, "stop_received", "this number has a recorded STOP; nothing more is sent")
        return ALLOWED
