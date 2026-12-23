# Lead Radar

Lead Radar finds people who answer an outreach message with interest, puts them
on a call list, and records what happened on each call. **It never dials, texts
or emails anyone.** You make the calls.

## What it does now

1. **Reads a reply** (`sellbird/lead_radar.py`, `classify`). Rules only, no model
   call, Spanish and English. Accents and repeated letters are ignored.

   | Priority | Label | Meaning | Where it goes |
   |---|---|---|---|
   | 1 | very_interested | asks for a call, the price, or to sign up | call list, first |
   | 2 | interested | asks about plans, how it works, what they need | call list |
   | 3 | needs_information | has questions, does not understand | follow-up |
   | 4 | not_interested | says no, or already has cover | closed |
   | 5 | uncertain | no clear intent, or mixed signals | manual review |

   A reply that asks not to be contacted (STOP, "dar de baja", "no me llamen")
   is always priority 4 with `opt_out` set, and **blocks that number** on every
   channel (`block_phone`). Blocking only ever restricts. Nationality, origin and
   immigration status are never read as interest.

2. **Records the reply** (`record_reply`). The phone is normalised, the reply is
   stored as evidence, and a repeated reply (same `dedup_key`) is recorded once.
   A number on the do-not-contact list is stored with status `blocked`: it is
   kept, but never put on the call list.

3. **Orders the call list** (`call_list`): most urgent first, then the longest
   wait. Only priorities 1 and 2 that are not blocked and not yet handled.

4. **Records call outcomes** (`POST /api/radar/{id}/outcome`): answered, no
   answer, scheduled, converted, or closed. Converted sets the `converted` flag.
   `converted` and `closed` are final: a later outcome is refused with 409.
   A number blocked after its reply was recorded drops off the call list on the
   next read.

Data lives in one table, `radar_leads` (migration added at the end of
`sellbird/state.py`). It links to a person by `prospect_id` and does not copy
their details.

Dashboard: **Inbound → Leads** shows the **Call list** above the lead forms.
`GET /api/radar` is read only.

## What it does not do yet

- **Reading incoming texts.** Replies are not fed in yet. The inbound text reader
  (`read_inbound`) lives on the Twilio review branch, not on `main`. When that
  branch lands, call `record_reply` for each new inbound text.
- **Model reading of uncertain replies.** Priority 5 goes to a person. Sending a
  reply to a model would send its text outside Sellbird and use quota, so that
  needs an explicit go-ahead.
- **Consent.** Interest is not permission. Contacting someone still goes through
  the consent gate in `sellbird/consent.py`, which this module does not change.

## Tests

`tests/test_lead_radar.py` (reader), `tests/test_lead_radar_store.py` (storage and
ordering), `tests/test_radar_routes.py` (routes). All use fictional data.
