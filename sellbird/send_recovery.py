"""Startup recovery for sends that were cut off mid-way. Never sends anything.

Run once when the heartbeat starts, before any send. Assumes one Sellbird
sender process per database: a 'sending' row is one nobody is still working on.

- A text in 'sending' was claimed and its provider call may or may not have
  happened. It becomes 'unknown'. It is never retried automatically.
- A campaign recipient in 'sending' is the same case: 'unknown'.
- A campaign still in SENDING lost its loop. It moves to WAITING_HP, and only an
  explicit resume continues it (the remaining recipients are still not_sent).
"""

from __future__ import annotations

from datetime import datetime, timezone

TEXT_NOTE = "interrupted while sending; the provider may have accepted it. Check before any resend"
RECIPIENT_NOTE = "interrupted while sending; the provider may have accepted it. Not retried"


async def recover_interrupted(state) -> dict:
    """Returns counts of what was recovered. Idempotent: a second run finds nothing."""
    from sellbird.campaigns import SENDING, WAITING_HP
    now = datetime.now(timezone.utc).isoformat()
    async with state._connect() as db:
        texts = await db.execute(
            "UPDATE texts SET status = 'unknown', error = ? "
            "WHERE direction = 'out' AND status = 'sending'", (TEXT_NOTE,))
        recipients = await db.execute(
            "UPDATE campaign_recipients SET send_status = 'unknown', reason = ? "
            "WHERE send_status = 'sending'", (RECIPIENT_NOTE,))
        campaigns = await db.execute(
            "UPDATE sms_campaigns SET status = ?, updated_at = ? WHERE status = ?",
            (WAITING_HP, now, SENDING))
        await db.commit()
        return {
            "texts_unknown": texts.rowcount,
            "recipients_unknown": recipients.rowcount,
            "campaigns_waiting_hp": campaigns.rowcount,
        }
