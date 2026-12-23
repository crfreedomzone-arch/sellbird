"""Records a STOP from the HP as a do-not-contact block in Sellbird. PREPARED, NOT CONNECTED.

Writes one row to phone_blocks, the table that sellbird.consent.check reads
(state.phone_blocked). INSERT OR IGNORE: a repeated STOP changes nothing.

Writing to the main Sellbird database needs the owner's explicit authorization
before this is pointed at data/sellbird.db. The tests use a temporary file.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from sellbird.consent import normalise_phone
from sellbird.eztexting import _consumer_for_phone

# The source label comes from the key's provider prefix, so a Telnyx row is never
# recorded as an EZ Texting one. EZ keys are bare hashes (no prefix).
def _source_for(dedupe_key: str) -> str:
    return "telnyx_stop" if str(dedupe_key or "").startswith("telnyx:") else "ez_texting_stop"


def make_apply_stop(db_path: str, default_country: str = "1"):
    """Returns apply_stop(phone, dedupe_key) for sms_gate.SmsGate.

    The number is normalised with the same function consent.check uses, so the
    block is found under the key consent.check looks up. A number that cannot be
    normalised raises ValueError: the gate then holds, and the row is not acked."""

    def apply_stop(phone: str, dedupe_key: str) -> None:
        number = normalise_phone(phone, default_country)
        if not number:
            raise ValueError("STOP number cannot be normalised; not saved")
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        con = sqlite3.connect(db_path)
        try:
            with con:
                con.execute(
                    "INSERT OR IGNORE INTO phone_blocks (phone, reason, source, created_at) "
                    "VALUES (?, 'opted_out', ?, ?)",
                    (number, _source_for(dedupe_key), stamp))
                # The same as the webhook path: the matching consumer is do-not-contact too.
                # A database without a consumers table (minimal test setups) still gets the block:
                # the block is what protects the number, the consumer mark is a record of it.
                has_consumers = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'consumers'").fetchone()
                consumer_id = _consumer_for_phone(con, number) if has_consumers else ""
                if consumer_id:
                    con.execute("UPDATE consumers SET do_not_contact = 1, updated_at = ? WHERE id = ?",
                                (stamp, consumer_id))
        finally:
            con.close()

    return apply_stop


def make_is_blocked(db_path: str, default_country: str = "1"):
    """Returns is_blocked(phone) -> bool for sms_gate.SmsGate: reads the durable block list.

    Same normalisation as the writer above and as consent.check, so the key matches.
    A number that cannot be normalised counts as blocked (fail closed)."""

    def is_blocked(phone: str) -> bool:
        number = normalise_phone(phone, default_country)
        if not number:
            return True
        con = sqlite3.connect(db_path)
        try:
            row = con.execute("SELECT 1 FROM phone_blocks WHERE phone = ? LIMIT 1", (number,)).fetchone()
        finally:
            con.close()
        return row is not None

    return is_blocked
