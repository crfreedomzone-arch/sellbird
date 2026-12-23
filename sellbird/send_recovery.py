"""Startup recovery for texts cut off mid-send. Never sends anything.

Run once when the heartbeat starts, before any send. Assumes one Sellbird
sender process per database: a 'sending' row is one nobody is still working on.

- A text in 'sending' was claimed and its provider call may or may not have
  happened. It becomes 'unknown'. It is never retried automatically.

Campaign recovery is not part of this branch.
"""

from __future__ import annotations

TEXT_NOTE = "interrupted while sending; the provider may have accepted it. Check before any resend"


async def recover_interrupted(state) -> dict:
    """Returns counts of what was recovered. Idempotent: a second run finds nothing."""
    async with state._connect() as db:
        texts = await db.execute(
            "UPDATE texts SET status = 'unknown', error = ? "
            "WHERE direction = 'out' AND status = 'sending'", (TEXT_NOTE,))
        await db.commit()
        return {"texts_unknown": texts.rowcount}
