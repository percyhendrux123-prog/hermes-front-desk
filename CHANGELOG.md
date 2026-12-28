# Changelog

## 0.4.0

Covers 0.3.0, which was never published here.

- T2 items: things only you can answer are told to you now, repeated once after 4 hours, and stay on top of every brief until your own words are quoted or the card closes.
- Approval asks and `front_desk_verdict`: a helper agent asks before it sends, spends, deploys or deletes; the orchestrator approves, refuses or forwards. Every decision is a signed row in one ledger.
- `front_desk_support`: promise timers for support tickets.
- Replies you are waiting for can be dropped in as JSON files by your own script.
- `boss_names`: list only the blocked cards that name you. Without it the brief works as before. Other blocked cards are counted in one line.
- One "card done" notice per card per 10 minutes.
- Upgrading a private 0.3.0 install: `<name>_item`, `<name>_answer` and `<name>_decision` are now `owner_item`, `owner_answer` and `owner_decision`. Old ledger rows still read the same.

## 0.2.0

- First public version: intake, triage, delivery by presence, morning brief, regular check, standing watches, corrections with a reason, locked floors.
