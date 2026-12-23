"""The `sellbird campaigns` command: prepare, check, preview and approve SMS campaigns.

Nothing here sends. `send` uses the NullProvider, which refuses before any state
changes, so the command can only report that no SMS provider is connected.
Every change that matters needs a named person (--by), never an agent."""

from __future__ import annotations

import asyncio
import sys


def _refuse(message: str) -> None:
    print(f"Refused: {message}")
    sys.exit(1)


def _csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _show(view: dict) -> None:
    print(f"\n  Campaign:   {view['name']}  ({view['campaign_id']})")
    print(f"  Status:     {view['status']}")
    print(f"  Line:       {view['line']}")
    print(f"  Objective:  {view['objective'] or '-'}")
    print(f"  Sender:     {view['sender']}")
    print(f"  Text (v{view['body_version']}, hash {view['body_hash'][:12] or '-'}):")
    for line in (view["body"] or "(no text yet)").splitlines() or [""]:
        print(f"      {line}")
    if view["body_problems"]:
        print("  Text problems:")
        for problem in view["body_problems"]:
            print(f"    - {problem}")
    print(f"  Segments per message: {view['segments_per_message'] or '-'}")
    print(f"  Cost:       {view['cost_estimate']}")
    print(f"  Segmentation: {view['criteria'] or 'none set'}")
    print(f"  Recipients: {view['recipient_count']}  (audience hash {view['audience_hash'][:12] or '-'})")
    print(f"  Reviewed:   {'yes' if view['reviewed'] else 'no'}")
    if view["excluded_by_reason"]:
        print("  Excluded:")
        for reason, count in sorted(view["excluded_by_reason"].items()):
            print(f"    {reason}: {count}")
    if view["duplicate_phones"]:
        print("  Duplicates (kept, not merged):")
        for phone, ids in view["duplicate_phones"].items():
            print(f"    {phone}: {', '.join(ids)}")
    print()


def cmd_campaigns(args) -> None:
    from sellbird import campaigns as C
    from sellbird.config import load_config
    from sellbird.state import StateManager

    config = load_config()
    state = StateManager()
    action = args.campaign_action

    async def run():
        await state.init_db()
        if action == "list":
            rows = await C._rows(state, "SELECT id, name, line, status, recipient_count FROM sms_campaigns "
                                        "ORDER BY created_at")
            if not rows:
                print("No campaigns yet.")
            for r in rows:
                print(f"  {r['id']}  {r['status']:<17} {r['line']:<20} {r['recipient_count']:>5}  {r['name']}")
            return
        if action == "new":
            cid = await C.create(state, name=args.name, line=args.line, objective=args.objective,
                                 config=config, body=args.body or "", by=args.by or "you")
            print(f"Created {cid} in DRAFT. Nothing is sent or scheduled.")
            return
        if action == "show":
            _show(await C.preview(state, args.id, config))
            return
        if action == "body":
            version = await C.set_body(state, args.id, args.body, by=args.by or "you")
            print(f"Text saved as version {version}. Any approval of the old text is invalidated.")
            return
        if action == "audience":
            criteria = {}
            if args.relation:
                criteria["relation"] = _csv(args.relation)
            if args.state:
                criteria["state"] = _csv(args.state)
            await C.set_criteria(state, args.id, criteria, by=args.by or "you")
            result = await C.prepare_audience(state, args.id, config)
            print(f"Audience: {result['candidates']} candidates, {result['eligible']} eligible, "
                  f"{result['excluded']} excluded.")
            return
        if action == "submit":
            result = await C.submit(state, args.id, config, by=args.by)
            if result["problems"]:
                print("Back to DRAFT. Fix these first:")
                for problem in result["problems"]:
                    print(f"  - {problem}")
                sys.exit(1)
            print("Sent for approval (PENDING_APPROVAL). Review the recipients, then approve.")
            return
        if action == "review":
            digest = await C.review_recipients(state, args.id, by=args.by)
            print(f"Recipients reviewed by {args.by} for audience {digest[:12]}.")
            return
        if action == "approve":
            approval = await C.approve(state, args.id, by=args.by, reason=args.reason or "")
            print(f"Approved by {args.by}: approval {approval}. Still not sent.")
            return
        if action == "reject":
            await C.reject(state, args.id, by=args.by, reason=args.reason or "")
            print("Rejected. The campaign can be reopened to DRAFT and changed.")
            return
        if action == "cancel":
            await C.cancel(state, args.id, by=args.by or "you", reason=args.reason or "cancelled")
            print("Cancelled. Its approvals no longer apply.")
            return
        if action == "send":
            # No provider is connected: NullProvider refuses before any state change.
            from sellbird import texting
            result = await C.send_approved(state, args.id, config, C.NullProvider(),
                                           sms_gate=texting.hp_sms_gate(state, config))
            print(f"Sent: {result}")
            return
        if action == "resume":
            # Continues a campaign paused for HP. Refused without a connected provider, like send.
            from sellbird import texting
            result = await C.resume(state, args.id, config, C.NullProvider(),
                                    sms_gate=texting.hp_sms_gate(state, config))
            print(f"Resumed: {result}")
            return
        if action == "inbound":
            kind = await C.record_inbound(state, phone=args.phone, text=args.text, config=config,
                                          campaign_id=args.id or "")
            print(f"Recorded a reply: {kind}." + (" The number is suppressed everywhere." if kind == "stop" else ""))
            return
        if action == "delivery":
            await C.record_delivery(state, message_id=args.id, delivered=args.status == "delivered",
                                    detail=args.detail or "")
            print(f"Recorded delivery {args.status} for {args.id}.")
            return
        _refuse(f"unknown action {action!r}")

    try:
        asyncio.run(run())
    except C.CampaignError as exc:
        _refuse(str(exc))
