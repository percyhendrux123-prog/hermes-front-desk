# Changelog

## 0.5.0

- A verdict now needs proof of your own open chat: you typed there, and the desktop app reported you there, within `verdict_minutes` (15). Before, anything that didn't look like a worker could decide, so a detached process with a clean environment passed.
- The orchestrator can approve its own worker's ask only from that card's newest run, for the same card, within a day. Before, any unfinished card counted.
- The signed verdict row says how long ago your last input was and names the chat by a hash.
- The approver is shown the exact command and message files of a send, whatever the title says, and the signed row binds them. Gatekeeper 0.3.0 checks it.
- A quoted answer from you is checked against what you typed. Made-up words no longer decide anything or close a T2 item.
- A reply notice goes only to your own chats. Before, a drop file could point it at any chat.
- One odd drop file or ledger row no longer stops the rest. The ledger lock and reads have limits.
- New settings `verdict_minutes` and `verdict_sessions`.
- **Before you upgrade:** verdicts wait while you're away. Asks filed by an older version carry no run number, so the orchestrator can't approve its own worker's old asks; file them again.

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
