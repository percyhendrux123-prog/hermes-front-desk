# hermes-front-desk

Your agents escalate to the orchestrator first, and the orchestrator decides whether you need to hear about it.

When you run a team of Hermes agents, everything wants your attention: a card waiting on a decision, a worker that crashed, a scheduled job that failed, a message from someone important. Most of it the orchestrator can handle on its own. Front Desk makes that the default:

1. **Intake.** Every escalation lands at the desk, from any lane: a Kanban card that is blocked or failed (any profile's worker), a card a responder opened, a scheduled job error, a message from a person you named, or any agent that calls `front_desk_escalate`.
2. **Triage.** The escalation goes to the orchestrator's live session first. That's the chat you're actually in, not your phone. The orchestrator handles it itself or tells you.
3. **Notify.** When you are needed, your settings decide where and when you hear about it. If you're at the computer, it shows up in the chat you're in. If you're away and it's urgent, it goes to your phone chat. Everything else waits for the morning brief.

It keeps two rhythms. A **morning brief** (7:30 AM by default) lists what is waiting on you and the items that could wait. A **check every few hours** (3 by default) runs your standing watches and stays silent unless something needs you. Between briefs you hear only about what can't wait.

It writes only into your own chats: the local chat you're in, the phone chat you set, and, when a reply you were waiting for arrives, the chat of yours that asked. It can record the orchestrator's yes or no on an agent's request, under limits you set; it never sends or runs anything itself.

## Settings, in plain words

Type `/notify` to see your settings. Change them the way you'd say it:

```
/notify stop telling me about finished cards
/notify interrupt me for failed cards
/notify put cron errors in the digest
/notify always interrupt for Dana Reyes
/notify quiet hours 10pm to 7am
/notify brief at 7:30am
/notify check every 3 hours
/notify watch card waiting on me over 2 hours
/notify that could have waited, vendor updates only matter when a date or price changes
/notify standing
```

`/notify` works at the computer and in the phone chat you set, nowhere else. Each change is echoed back with the exact line that undoes it. Words it doesn't understand change nothing. It's a fixed phrase list, not a model guess, so the same words always make the same change.

The file behind it is plain YAML at `<hermes home>/plugin-data/front-desk/settings.yaml`. You can edit it directly; a broken file is refused and the last good settings stay in force. A full example:

```yaml
# What happens to each kind of escalation:
#   interrupt = tell me now     digest = put it in the morning brief
#   log       = record it, don't tell me     never = ignore it
levels:
  client_escalation: interrupt
  money: interrupt           # locked: can't go below digest
  approval: interrupt        # a send waiting on your approval; locked like money
  deploy: interrupt          # deploys and live changes
  card_needs_input: interrupt  # a card is waiting on a decision
  card_failed: digest        # crashed, gave up, timed out, stuck
  card_done: digest
  cron_error: digest
  inbound_person: digest     # a message from someone listed under people
  responsibility: interrupt  # a standing watch was breached
  reply_to_ask: interrupt    # someone answered a question you asked
  other: digest

# These reach you even if the orchestrator handled them, and even in quiet hours.
always_interrupt:
  categories: [money]
  people: [Dana Reyes]

people:
  - name: Dana Reyes
    match: [dana, "555000111"]   # names or ids to recognise them by

# Where you hear about it, depending on whether you're at the computer.
channels:
  interrupt: {present: in_session, away: phone, unknown: phone}
  digest:    {present: in_session, away: phone, unknown: in_session}

# Your own phone chat on any gateway platform. Empty = no phone alerts.
# Front Desk never guesses a chat, because a guessed chat could be someone else's.
phone:
  session_key: "agent:main:telegram:dm:<your chat id>"

quiet_hours: {start: "22:00", end: "07:00"}   # or: quiet_hours: off
timezone: ""                                  # empty = this computer's
brief: {time: "07:30"}       # the morning brief; or: brief: off
check_every_hours: 3         # how often standing watches are checked; 0 = never
digest_times: []             # optional extra digest slots, e.g. ["17:00"]

# Standing watches, in your own words. Each check raises its own alert when one is breached.
responsibilities:
  - card waiting on me over 2 hours
  - nobody waits more than two days for a reply
  - text: tell me if a client card is blocked over 90 minutes
    card: true               # also show this watch as a card on the Kanban board
    level: interrupt         # or digest: breaches go to the morning brief

# Saved from your corrections ("/notify that could have waited, <why>"). /notify forget rule <n> removes one.
rules:
  - category: deploy
    level: digest
    reason: releases only matter to me when one fails
presence:
  present_idle_minutes: 10   # input within this long = you're at the computer
triage:
  orchestrator_first: true   # false = skip triage, settings decide directly
  timeout_minutes: 10        # urgent items not triaged by then follow the settings
keywords:                    # words that move a blocked/failed card into a category
  money: [payment, invoice, refund, chargeback, payout, billing, stripe]
  approval: [waiting on approval, awaiting approval, needs approval, ready to send, draft for approval]
  deploy: [deploy, production, go live, dns, rollback, release]
  client_escalation: [client escalation, customer escalation, escalat]
```

## How a decision is made

| Situation | What happens |
|---|---|
| Urgent item, you're at the computer | The orchestrator is woken in your session and triages. If it says `tell_boss`, it tells you in the same reply. |
| Urgent item, you're away | If your computer session is still open, the orchestrator is woken there and triages first. If it says `tell_boss`, the notice goes to your phone chat. With no computer session open, the item waits for the triage timeout. |
| Urgent item, nobody triages within `timeout_minutes` | The settings decide on their own: you're told by the channel your presence picks. |
| Digest item | The orchestrator sees it on its next turn. Anything it sends on, or doesn't triage, goes in the morning brief (or an extra digest slot, if you set one). |
| `log` item | The orchestrator sees it as an FYI. You are not told. |
| `never` item | Recorded, shown to no one. |
| `always_interrupt` category or person | You are told now, even in quiet hours and even if the orchestrator handled it. Its note is attached. |
| Quiet hours | Urgent items wait for the morning brief unless they are `always_interrupt`. Quiet hours never hide something while you're actively at the computer. |
| No phone chat set and you're away | Urgent items go to the digest instead, and the digest goes to the chat you're in. Nothing is dropped. |

Each escalation is one row with a unique key, so it can never alert you twice. That holds whether it arrives by a hook, a board poll, or a repeat call. Each delivery, a single notice or a whole digest, is claimed before it is sent. If the host refuses a delivery it is retried, and after three refusals the item goes to the digest. If the process dies between claiming and sending, the notice is not resent, because it may already have arrived. After ten minutes it is marked `unconfirmed` and shown to the orchestrator, so nothing disappears silently. Missing one notice you can see is better than being messaged twice.

Only a desktop, TUI or CLI session can be the live session. A gateway chat never is, because the orchestrator also answers other people there. Your own phone chat (`phone.session_key`) counts only as a sign that you're on your phone, not at the computer.

## The morning brief and the regular check

**The morning brief** comes once a day at `brief.time` (7:30 AM local by default), in the chat you're in if you're at the computer, otherwise your phone chat. It has:

- **Waiting on you:** every Kanban card blocked on a person right now (the first 15 listed, the rest counted), by its card code (a leading tag like `A101`, otherwise the card id), with how long it has waited. Cards waiting on another card, or on a flaky retry, or parked on an approval ask, aren't listed; they are counted in one "Parked" line. If your agents also block cards on other people, set `boss_names` in the plugin settings to what they call you (`["Morgan"]`). Then only cards whose reason names you are listed ("Morgan: pick a date", "waiting on Morgan").
- **For you:** everything set to `digest`, everything held overnight by quiet hours, and anything the orchestrator passed on without urgency.
- **Handled for you:** money and approval items the orchestrator dealt with itself that no brief has shown yet. Each is shown once (see locked floors).
- **Alerts:** how many times you were interrupted yesterday and so far today. This is the approval-fatigue counter: if the number is high, tell the desk what could have waited.

Installing the desk never replays a brief it missed: installed after today's brief time, the first brief is tomorrow's; installed before it, today's. A morning with nothing at all to say (nothing waiting, nothing held, nothing handled, no alerts yesterday) gets no brief. Turning the brief off needs at least one `digest_times` slot, so digest items always have somewhere to go.

**The regular check** runs every `check_every_hours` (3 by default). It evaluates your standing watches. A check never sends anything by itself. A breached watch becomes an escalation like any other: it reaches the orchestrator first, then follows your settings. When nothing is breached, you hear nothing.

## Items that wait for your own words (T2)

Some items need you and nobody else. The desk calls these T2: a client escalation that didn't come from a Kanban card, a support ticket on your list, an approval ask the orchestrator forwarded, or a blocked card whose title carries the tag `(T2)`, `T2:` or `T2 ·` or whose block reason starts with `T2:`. A card that only mentions T2 isn't tagged.

A T2 item skips triage and is told to you now (quiet hours still apply). If you haven't answered after 4 hours it is repeated once. After that it sits at the top of every morning brief under "Your list". Timeouts, digests and briefs never close it. It closes when you send a message that starts with its number (`#12 go with the second one`), or when its card is done or archived on the board. Your whole message is kept with it, so nobody can quote half of it.

## Approval asks

One way for a helper agent to ask before it acts: `front_desk_escalate(kind="approval_ask", class, target, title, preview, evidence, card, owner_item)`. The class is `send`, `spend`, `spin` (deploy or change settings), `scrub` (delete or change data) or `rules`.

- The ask is one row in the approvals ledger: append-only, readable only by you, shared by every profile. The ledger holds only a sha256 of the preview. The preview itself is a private file beside it (`asks/`) until the ask is decided. The agent parks its card with the reason `ASK-xxxxxxxx: ...`.
- The orchestrator decides with `front_desk_verdict`: `approve` or `refuse`, naming the rule it rests on, or `forward` to you. Approve and refuse comment on the agent's card and unblock it. An ask never times out to you; after 15 minutes without a verdict it is put before the orchestrator once more.
- `owner_item` is a number from your own list of things only you decide. An ask that carries one, or has class `rules`, can't be approved by the orchestrator. It can only be forwarded or refused.
- **The approver sees what would really go.** For a send, the preview is the exact command. The desk shows it, with the text of any message file it names, next to the asker's own title, and a verdict counts only for what was shown. If the command or a file changed since, the verdict comes back once with the new text to read. The signed row carries a hash of the command and each file, and Gatekeeper releases nothing else.
- **A file is named by its full path.** The desk shows and hashes every file a send reads its words from. A send that names one any other way (`m.txt`, `~/m.txt`, a name with a space, `MEDIA:`) is turned back. Other kinds of work may use `-f` for something else, so there the notice says "Not shown" beside it.
- A forward becomes a T2 item that shows you all of what it covers. Every line of the asker's text starts with `> `, so it can't pass for a line of the desk's own. An ask too long to show you whole (3,000 characters) can't be forwarded; the agent shortens or splits it. Characters nobody can see are spelled out.
- **You decide with one line, sent by itself:** `yes ASK-1a2b3c4d` or `no ASK-1a2b3c4d`. Every notice ends with the two lines, ready to copy. The desk reads the decision from your message. The agent can't pass in your words or say what you meant, and nothing else you write counts: not "send it", not a yes to another question. Several lines in one message answer several asks.
- **A no is final, and it works after a yes.** The desk writes it down the moment you send it, with no agent in between, and Gatekeeper releases nothing on that ask from then on. If the send already went, you are told so. You can also say no to something the orchestrator approved. To change your mind the other way, the asker files a new ask.
- **A yes stops counting once you send anything else that isn't an answer**, if it hasn't been recorded yet. That includes a voice note, a picture, or words that redirect a running turn (Hermes's `display.busy_input_mode: interrupt`).
- **On your phone, an answer is one plain message you wrote.** A forwarded message, a picture with words under it and messages the gateway joined together never count as a yes. Neither does anything on a chat service whose adapter doesn't pass on the original message.
- The orchestrator relays the notice, so it could word it wrongly. `/notify show ASK-1a2b3c4d` prints the ask straight from the desk, with no agent in between.
- The desk keeps your last 60 messages in memory for this, never on disk. After a restart, answer again.
- Only the profile named in `orchestrator_profile` gives verdicts, never a delegated sub-agent or a Kanban worker, and never on its own ask. The one exception is an ask filed by one of its own Kanban workers, and only while that worker's card is live: the ask must come from the card's newest run, name the same card, and be less than a day old. An old card backs nothing.
- **A verdict needs you there.** Not looking like a worker proves nothing, so the desk asks for proof of your own open session. When you type in the orchestrator's chat, or in the phone chat you set, the desk makes a ticket for that chat, in memory only: never written, logged, put in an environment or shown to the model. At the computer the turn has to come from a connected app; a turn Hermes starts by itself (a goal, a loop, another agent, a plugin) names none and makes no ticket. On the phone only a message the chat service delivered to your own direct chat counts. A group never does. It runs out 15 minutes after your last input (`verdict_minutes`, 1 to 120). No ticket, no verdict: asks that come in while you're away wait for you.
- By default the ticket also needs the Hermes desktop app (or any client that reports your own activity). A terminal session doesn't count, because a script can start one and type into it. If you work only in a terminal, set `verdict_sessions: typed`; any program running as you can then open such a session itself. The terminal client also has to announce itself to Hermes; one that doesn't gets no ticket. Hermes before v0.23.4 can't report activity, so there only `typed` can give verdicts, and only where Hermes says which client sent a turn.

### Approvals in advance

Some work you approve once and don't want to be asked about again. That is a standing approval: one command word for word, where only the message may differ, with who may use it, how often, until when, and the words you approved it with.

An agent proposes one as an ask of class `rules` whose preview is this:

```json
{"standing": "S-1", "name": "Weekly report to the community", "class": "send",
 "command": ["hermes", "send", "--to", "telegram:-100", "--file", "<file>"], "folder": "/Users/you/outbox",
 "from": ["default"], "per_day": 1, "max_chars": 3500, "ends": "2027-06-30",
 "his_words": "send the weekly update once it is reviewed", "said_on": "2026-12-01", "review": true}
```

- You are shown it in plain words, and turn it on with `yes ASK-...`. `/notify standing` lists the ones in force. `no ASK-...` takes one back.
- The rule lives in your signed answer in the ledger, with its hash. There is no list file to edit, and an edited row stops counting. The row that passed the rule to you is signed with the hash of what you were shown; if the text changed after that, your yes turns nothing on.
- An ask that fits goes through at once, as `standing rule S-1`. It is never recorded as your answer, and it is listed in the next brief. One that doesn't fit goes the ordinary way, with the reason on it.
- `<file>` is one text file by its full path. `<text>` is one quoted message, or `"$(cat /full/path)"`. Nothing else in the command may differ, so who it goes to is always fixed.
- Files come only from the one `folder` the rule names (folders inside it count). It can't be your home folder, anything above it or a hidden folder. A file reached through a link doesn't count, and only `.txt` and `.md` do, plus common pictures, clips, sound and PDFs with `media`. A rule without a `folder` takes no files. The kind is read from the name, and an agent that can read a file can also copy it into the folder, so don't give a rule to a profile you wouldn't let read your files.
- Optional: `hours` (`"08:00-20:00"`), `media` (pictures, clips and PDFs may go) and `review`. With `review`, the ask names a finished card of the last 7 days (evidence `review:t_...`), other than its own, whose result contains the first 16 characters of the text's sha256.
- Only `send` and `spin` can stand. Money, deletes and rule changes are asked each time. A rule lasts a year at most.
- `per_day` counts sends in any 24 hours, by when they went. One that is let through but hasn't gone yet counts too.
- The desk signs each ask it files. An ask row nobody signed is put to the orchestrator the ordinary way, never on a standing approval.
- Gatekeeper checks the rule again for itself before it releases a send, its hours included. How often, the folder, the length and the review are checked by the desk only.

Verdict rows are signed with a key kept next to the ledger (`approvals.key`, 0600). [Gatekeeper](https://github.com/percyhendrux123-prog/hermes-gatekeeper) can use a signed approval to let one held send through, once. Front Desk itself never sends or runs the approved action.

Front Desk and Gatekeeper have to agree on what the rows mean. Both carry the same number, `APPROVALS_CONTRACT`; upgrade them together, with the gateway stopped. An older Gatekeeper doesn't know that a no is final, so a yes you took back can count again there for a day. If you go back to one, first mark every ask in its `approval_uses` table as used, or replace `approvals.key`.

This isn't a sandbox: a program running as you can read the key and sign its own row, without the verdict tool. That goes for standing approvals too. Nothing in this layer can stop that, because the key has to be where the desk can use it. For sends, Gatekeeper's optional [send door](https://github.com/percyhendrux123-prog/hermes-gatekeeper#the-send-door-when-the-agent-can-write-its-own-scripts) closes it: the key, the send login and your yes belong to another OS user, and a row in this ledger opens nothing there.

## Support promise timers

`front_desk_support` (or `hermes front-desk support open|ack|resolve|list`) records a ticket's clock: acknowledged within 15 minutes, day or night; tickets an agent can resolve, within 4 business hours; tickets on your list, by the end of the next business day (those also come to you now as T2). Business hours are Monday to Saturday, 9:00 to 18:00 in the desk's timezone, set in `front_desk/support.py`. A missed promise becomes one escalation to the orchestrator. It records times only and sends nothing to anyone.

## Replies you are waiting for

A script of yours that can read a message store can drop a JSON file in `<hermes home>/plugin-data/front-desk/drops/` when someone answers a question you asked: `{"key": "reply-1", "title": "Dana answered: yes", "at": 1767225600, "origin": "<session that asked>"}`. You and the session that asked are told at once, without triage; quiet hours apply. A file found more than 6 hours late is logged, not sent to your phone. The desk deletes each file it has read and renames a broken one to `.bad`.

## Standing watches (responsibilities)

Some duties aren't events. "Nobody waits more than two days for a reply" only matters when it stops being true. Write these in plain words under `responsibilities`, or add one with `/notify watch <words>`. The desk understands two kinds:

| You write | It watches |
|---|---|
| `card waiting on me over 2 hours` | any Kanban card blocked on you longer than that |
| `tell me if a client card is blocked over 90 minutes` | the same, only cards with "client" in the title |
| `nobody waits more than two days for a reply` | anyone on your `people` list whose message has gone unanswered that long |
| `Dana Reyes not answered in 1 day` | one person from your `people` list |

Durations can be numbers or words ("two days", "90 minutes", "2h", "a week"), one per watch ("150 minutes", not "2 hours and 30 minutes"). A watch it can't read is refused with the reason, and your settings stay as they were. Each breach alerts once. A card blocked again later is a new breach. For a reply watch, each wait is reported once; the next unanswered message from that person starts a new wait.

"Answered" means the desk saw it: the orchestrator marked that message `handled`, or you said `/notify answered Dana Reyes`. Front Desk keeps no message text, so it can't see replies sent from your phone's own apps.

**On the board.** Add `card: true` to a watch and the desk keeps a card for it on your Kanban board ("Watch: ..."), made once, with a comment on each breach. The card has no assignee, so no worker is ever started for it. The desk's own cards never count as escalations or as cards waiting on you. Watch cards use the host's Kanban API when it is there; with no Kanban, watches on people still work.

## Corrections with a reason

When an alert could have waited, say so in plain words, with why:

```
/notify that could have waited, vendor updates only matter when a date or price changes
```

The desk finds the last alert that interrupted you (within the last day) and offers a rule: "deploys and live changes -> the morning brief", with your reason. Nothing is saved until you reply `/notify yes` (the offer lasts an hour). Then it echoes the saved rule with its undo line, `/notify forget rule 1`. The phrases are fixed ("that could have waited", "this should have been in the brief", "that wasn't urgent"). The desk doesn't guess what you meant.

A rule moves alerts like that one (same kind, and the same person or watch if it had one) to the morning brief. The reason is kept with the rule and attached to every alert the rule moves, so the orchestrator sees it when it triages. A rule can't hold back something set to always interrupt. To change that, use `/notify stop always interrupting for ...`.

## Locked floors

Money and sends waiting on your approval can never be set to `log` or `never`, in the file, by `/notify`, or by a rule. The validator refuses and says why: these always reach you, at least in the morning brief. If the orchestrator handles one itself, it still appears once under "Handled for you" in the next brief (or, with the brief off, the next digest).

The same floor covers channels. Every `channels.digest` state (present, away, unknown) must be `in_session` or `phone`; `none` is refused, because the digest is where a floor item ends up when nothing else can reach you. Interrupt channels may be `none`: an interrupt with no channel falls back to the digest. A digest set to `phone` with no phone chat configured goes to the chat you're in instead, so it never waits on a phone that was never set up.

## Known limits of the rhythms

- **Anything that arrives between checks waits for the next one.** A watch is only evaluated at a check, so a card that crosses "2 hours" just after a check is reported at the next check, up to `check_every_hours` later. Events themselves (a card blocked, a job failing) don't wait for a check; they're picked up on the next pass.
- **Passes need a heartbeat.** Passes, briefs and checks run on Kanban dispatcher ticks, turns and inbound messages. With none of those, a brief or check runs at the next one after its time.
- **Watches can't read meaning.** A reason in a rule is shown to the orchestrator, but the rule itself matches only the kind of alert, the person and the watch. "Only when a date changes" is for the orchestrator to judge when it triages.

## Presence: what needs Hermes v0.23.4

On **Hermes v0.23.4 or newer**, Front Desk knows whether you're at the computer from Hermes' own client activity reports. The desktop and web apps send how long ago you last touched the device and whether the screen is locked (`client.activity`). Plugins read this through `session_viewers()`. Front Desk reads it whenever the orchestrator's session runs a turn or a tool call, then ages that snapshot when it has to decide from a timer. On **v0.23.3** it runs in a degraded mode. "At the computer" then means you typed in a desktop, TUI or CLI session within `present_idle_minutes`, read-only from `state.db`, and the desk's own injected text doesn't count as you. That works, but it can't tell that you walked away right after typing, or that you're reading without typing. Front Desk checks for `session_viewers` and uses it when it's there. It never reads the version number, so updating Hermes turns full presence on by itself.

The new parts use presence in one place: picking where the morning brief and a breached watch's alert go (the chat you're in, or your phone). On v0.23.3 that choice uses the degraded reading above. The brief's contents, the check schedule, watches, corrections and locked floors don't depend on presence, and they work the same on both versions.

## Install

```bash
hermes plugins install percyhendrux123-prog/hermes-front-desk
hermes config set plugins.entries.front-desk.allow_gateway_injection true
hermes plugins enable front-desk
```

`allow_gateway_injection` is what lets the desk put a line into your session or your phone chat. Without it Front Desk still records and triages everything, but it can't tell you anything outside the orchestrator's next turn. Then set your phone chat with `/notify`, or in the settings file under `phone.session_key`. The gateway log shows your chat's session key.

Tools for the orchestrator and for other lanes:

- `front_desk_escalate(category, title, detail?, ref?, person?, key?)`: any agent hands an escalation to the desk instead of messaging you itself.
- `front_desk_triage(event_id, decision, note?, urgent?)`: the orchestrator's call, `handled` or `tell_boss`. Only a person's own session can triage; Kanban workers and scheduled runs are refused.
- `front_desk_verdict(ask_id, verdict, gate_rule?, owner_item?, note?)`: the orchestrator's decision on an approval ask.
- `front_desk_support(action, ref?, tier?, title?, note?)`: support promise timers.
- `front_desk_status()`: counts, presence, and the last ten escalations.

For scripts: `hermes front-desk escalate --category cron_error --title "Backup failed"` and `hermes front-desk ask --class send --target ... --title ... --preview-file <file>` (the file holds the exact command and nothing else), plus `hermes front-desk status`, `hermes front-desk settings`, `hermes front-desk brief` (preview the brief; sends nothing) and `hermes front-desk check` (run the watches now).

## How it differs from agentinbox

`agentinbox` (in the catalog) brings inbound messages from Telegram, Slack and email to the agent. Front Desk does a different job: it is a triage policy for the escalations your own agents raise. It decides whether you hear about one at all, and if so where and when, based on settings you own and whether you're at the computer. They can run together.

## Disclosures

What it reads, writes and runs, checked against the code. The same facts in one sentence, as used in the plugin catalog entry, are in `CATALOG-DISCLOSURE.txt`.

- **Writes** inside its data dir `<hermes home>/plugin-data/front-desk/`: `desk.db` (SQLite: escalation titles, short details, decisions, timestamps, daily alert counts, a pending rule offer, your answers to T2 items, support ticket ids, titles and times) and `settings.yaml` (+ `settings.yaml.bak`). `settings_path` can point the settings elsewhere.
- **Writes** outside it: the approvals ledger (`ledger_path`; else an `approvals.jsonl` already in a folder under `~/.hermes`; else `~/.hermes/approvals/approvals.jsonl`), with `approvals.key`, `asks/` and an empty lock file (`.standing`) beside it, once an approval ask is filed. The ledger holds asks, verdicts, your answers and your standing approvals.
- **Writes to the Kanban board** through the host's own functions (never raw SQL): for a watch you marked `card: true`, one unassigned card per watch and a comment per breach; for an approval ask, a comment with the verdict on the asker's card, and unblocking that card if it is blocked. Nothing else on the board is ever changed.
- **Reads, read-only:** the Kanban board (`kanban.db`: event kinds, card titles, the first 4,000 characters of a card's text for matching only, statuses, block reasons, summaries, worker process ids, a run's number and times, and the result of a card an ask names as its review), the files a waiting send names (to show them to the approver), the names in `<ledger>.used/` (Gatekeeper's marks for sends that went), `<hermes home>/cron/jobs.json` (job name, status, error text), and `<hermes home>/state.db` (only the newest user-message timestamp in local sessions, for v0.23.3 presence).
- **Inbound messages:** the `pre_gateway_dispatch` hook only observes. It never skips or rewrites a message, and it stores the name you gave that person and the chat id, never the message text. Your own messages in your phone chat are kept in memory, to read your answers. It records only senders you listed under `people`. The `pre_api_request` hook reads only what you added to a running turn at the computer, to read your answers there too.
- **Sends:** only through `ctx.inject_message`, and only into your own chats: the orchestrator's live session, the phone chat you configured, or, for a reply you were waiting for, a local chat you typed in before. A drop file that names any other chat is not delivered there.
- **Background work:** a short-lived thread runs one poll-and-deliver pass. It starts from a Kanban dispatcher tick, a turn or an inbound gateway message, at most every 20 seconds. A board event (`kanban_task_blocked` / `kanban_task_completed`) or a `front_desk_escalate` call starts one right away. There is never more than one pass at a time, no long-running thread, and no timer of its own. The gateway hook checks whether the message is from your own phone chat and puts the sender on an in-memory queue. That pass does the matching and storing.
- **Runs** one command: `/bin/ps`, when `front_desk_verdict` is called, as a second check that the session wasn't started by a Kanban worker. If the check fails, the verdict is refused.
- **Keeps in memory only:** which of your chats you last typed in and when, to allow verdicts there for a few minutes, and your last 60 messages for a day, to read your answers.
- **None of:** network calls, Hermes child sessions, telemetry, or edits to Hermes config. The only secret it holds is the ledger key it creates.
- **Private imports**, each wrapped so it fails open: `hermes_cli.plugin_session.session_key()` (the routing key for the live session; v0.23.3 has no public form of it), `hermes_cli.kanban_db.kanban_db_path()` (where the board is; falls back to `<hermes home>/kanban.db`), `hermes_cli.profiles.current_profile_name()` (whose session this is; falls back to `$HERMES_PROFILE_NAME`), `hermes_cli.kanban_db.create_task` / `add_comment` / `unblock_task` with `hermes_cli.kanban_db_connect.connect_closing` (watch cards and verdicts only; no public plugin API for Kanban writes exists yet, and without them watch cards are simply off), `hermes_constants.get_hermes_home()` (falls back to `$HERMES_HOME` or `~/.hermes`) and `plugins.plugin_storage.plugin_data_dir()` (falls back to `<hermes home>/plugin-data/front-desk`; the public `ctx.state.data_dir` points at a differently named `plugin-data/agent-plugin-…` directory, so switching to it would orphan existing settings and history).

## Not covered

- The phone notice is a line injected into your phone chat, so the agent there sees it and relays it. That's the only way a plugin can reach a chat today, so the wording on your phone is the agent's, not a fixed template.
- Timer-driven work (digests, triage timeouts) runs on Kanban dispatcher ticks and turns. With no dispatcher and no activity, a digest is sent at the next tick or turn after its time.
- A delivery claimed and then lost to a crash is not resent. It is shown to the orchestrator as `unconfirmed` (see above).
- In v0.23.3 degraded mode, "at the computer" reads input in any local session of the profile, not only the orchestrator's.

## Tests

```bash
uv run --no-project --python 3.12 --with pyyaml --with ruamel.yaml==0.18.16 python -m unittest discover -s tests
```

The settings file is read with PyYAML when it's installed, otherwise with ruamel.yaml, which Hermes itself depends on (a v0.23.3 install has ruamel.yaml and no PyYAML), using YAML 1.1 rules so `brief: off` still means off. On a bare Python with neither (`python3 -m unittest discover -s tests`), the tests that need a parser skip with the command above and the rest run. There the desk reads and writes its settings as JSON, which is valid YAML, and hand-written YAML fails loud with that reason. 

The suite covers routing to the live session, every settings level, quiet hours (including wrap past midnight), overrides, presence present/away/unknown in both modes, the v0.23.3 degraded path, feature detection, board and cron intake, dedupe (one escalation never alerts twice), delivery retries, the `/notify` phrases, the morning brief (time, once a day, contents, phone when away, off), the regular check (silent when nothing is breached, its interval, dedupe per breach), standing watches (parsing, refusals, filters, people, answered, watch cards), corrections (phrases, offer, yes, undo, expiry, always-interrupt conflicts), locked floors on every path, the alert counter, and the plugin wiring against stubbed hosts.

## Security

Report a way past a verdict rule or a wrong delivery privately: see [SECURITY.md](SECURITY.md).

## License

MIT
