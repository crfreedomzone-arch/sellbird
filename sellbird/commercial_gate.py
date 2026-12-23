"""Commercial authorisation for outbound SMS, per contact and per business line.

Default: deny. Every decision names its reason and is written to the recipient row.

- ACA: needs a documented SMS consent (channel sms, granted), with the exact words,
  who obtained it, the source and the date. Consent for Medicare alone is not enough.
- MEDICARE: needs a documented permission to contact by SMS or by phone (channels sms
  or call), with the scope naming Medicare. A list of phone numbers is never permission,
  and neither is an interested or ambiguous reply.
- STOP is checked first. No parameter, manual or otherwise, overrides it.
- A reply never creates permission: nothing here reads the reply.

Scope: this module decides; it sends nothing. The inbound-only validator in
sellbird.config is NOT changed here. Consumer lines stay refused by campaigns.require_outbound
until the owner changes that configuration explicitly."""

from __future__ import annotations

from dataclasses import dataclass

LINE_CHANNELS = {
    "aca": ("sms",),
    "medicare": ("sms", "call"),
}
REQUIRED_EVIDENCE = ("words", "obtained_by", "date", "source")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str
    reason: str
    channel: str = ""

    def as_text(self) -> str:
        return f"{'authorized' if self.allowed else 'blocked'}:{self.code}" + (f":{self.channel}" if self.channel else "")


def _scope(evidence: dict) -> str:
    return (evidence.get("scope") or "").lower()


def decide(line: str, *, stop_blocked: bool, channel_results: dict) -> Decision:
    """channel_results maps a channel name to its consent_form.status() dict (label + evidence).

    Pure function: no database, no network. The first rule that fails decides."""
    if stop_blocked:
        return Decision(False, "stop", "this number has a recorded STOP; nothing is sent")
    if line not in LINE_CHANNELS:
        return Decision(False, "unknown_line", f"{line!r} has no commercial rule; refused")

    for channel in LINE_CHANNELS[line]:
        result = channel_results.get(channel)
        if not result or result.get("status") != "autorizado":
            continue
        evidence = result.get("evidence") or {}
        missing = [f for f in REQUIRED_EVIDENCE if not str(evidence.get(f) or "").strip()]
        if missing:
            return Decision(False, "evidence_incomplete", f"consent on {channel} lacks: {', '.join(missing)}")
        scope = _scope(evidence)
        if line == "medicare" and "medicare" not in scope:
            return Decision(False, "medicare_scope_missing",
                            f"consent on {channel} does not name Medicare; Medicare needs its own permission")
        if line == "aca" and "medicare" in scope and "aca" not in scope:
            return Decision(False, "wrong_line_consent",
                            "this consent was given for Medicare, not ACA")
        return Decision(True, "documented", f"{channel} consent documented for {line}", channel=channel)

    if line == "medicare":
        return Decision(False, "medicare_permission_missing",
                        "no documented permission to contact by SMS or phone; a phone list is not permission")
    return Decision(False, "no_documented_sms_consent", "no documented SMS consent for ACA")


async def evaluate(state, *, phone: str, line: str) -> Decision:
    """Reads the stored consent for the channels this line uses, then decides."""
    from sellbird import consent_form
    from sellbird import consent as consent_mod
    number = consent_mod.normalise_phone(phone, "1")
    stop_blocked = bool(number) and await state.phone_blocked(number)
    row = {"phone": number}
    results = {}
    for channel in LINE_CHANNELS.get(line, ()):
        results[channel] = await consent_form.status(state, row, channel)
    return decide(line, stop_blocked=stop_blocked, channel_results=results)
