# ABP pitch: 3 minutes, live demo

Finalists pitch at 17:15. The script below is about 430 spoken words, which fits 3:00 at a calm pace. **Bold** lines are on-screen actions. Nothing in this pitch is pre-recorded: every result on screen comes from runs started on stage.

**Key timing facts (real runs today):**
- Live H replay: median 78 s (p90 96 s) on the bench. The twin is quicker (57–68 s median).
- Pipeline order: verdict → **Zendesk ticket, Incident.io incident and voice reply are filed straight away** (about 80–100 s after the upload) → shortest repro runs afterwards and is **appended to the same Zendesk ticket** as a note.
- Shortest repro on the hero: 13 → 5 in **3.4 min** with 12 parallel H sessions. That is about 3.4 min *after* the verdict, so it lands at roughly 5:00 on the pitch clock. On stage you show the 12 trials running; the 13 → 5 note arrives on the ticket during Q&A. Go back to the ticket tab when it lands.
- Start the hero in the **first 10 seconds** and the twin straight after, so both verdicts land while you are still talking.

---

## Script

### 0:00–0:10 · Beat 1: start the hero upload (dashboard, window A)

**Window A: drop `demo/recordings/delivery_threshold.mp4`, paste its complaint, "Shortest repro" ticked → Reproduce it.**

> "Before I say anything, I'm handing a real customer's screen recording to an agent."

### 0:10–0:20 · Beat 2: while it replays, start the twin (window B)

**Window B: drop `demo/recordings/delivery_threshold_twin.mp4`, paste its complaint → Reproduce it.**

> "And a second customer, same complaint, same £53 basket."

### 0:20–1:25 · Hook and what's happening (slide 2 briefly, then back to the dashboard: live screenshots and step ticks)

> "Every support team gets this ticket. 'Your site says free delivery, then charges me £4.99, and checkout crashes.' Support tries it. Works fine. Five emails later, the customer has gone and the bug is still there.
>
> This is ABP, Agent Bug Protocol. Customers report through our desktop recorder, which keeps the last two minutes of screen in memory and sends only what they approve, by calling our voice hotline, or by upload. H's Holo4 model turns that into steps.
>
> Then our custom agent on H's Agents API replays each one live in a clean cloud browser. Each tick is the agent reporting a step back to us. It follows the customer literally, and checks the Help page before calling anything a bug.
>
> Watch the order on the left: Standard delivery picked *before* the coffee that took them over £50. Support always adds first. That's why they can't reproduce it."

### 1:25–1:45 · Beat 3: hero verdict with the Error-ID match

**Window A turns red: "Reproduced" with the Error ID matched.**

> "Reproduced. It read the Error ID off the error page and pulled the server log for *its own run*. Same ID, `OrderTotalMismatch`: the fee was frozen at £4.99. That's not the agent's opinion; it's in our log."

### 1:45–2:05 · Beat 4: ticket, incident, voice reply (Zendesk tab → Incident.io tab → play voice note)

> "And it's already filed: a Zendesk ticket with the steps, the Error ID and a link to the agent's run. Checkout is broken, so there's a Critical Incident.io incident. And the customer gets a voice reply."

**Play 4–5 s of the job's `reply.mp3`.**

*the live hero is a known issue (Cognee): it adds a comment and screenshots to ticket #3, no duplicate Ticket #3 already holds the hero bug, so known-bug memory will most likely add this run to #3 as a comment, with no new incident. If so, show #3 and the incident already linked to it, and say "it's on the existing ticket, and here's why" (that's Beat 6). If it opens a new ticket and incident, use the line above as written.*

### 2:05–2:15 · Beat 5: the twin's "not a bug" (window B, already green)

> "The other customer: not a bug. One item is on sale, and the Help page says sale items don't count towards free delivery. The agent quotes the policy, and no engineer gets paged."

### 2:15–2:30 · Beat 6: known bug, no duplicate (Zendesk ticket #3)

> "A caller reported this same bug on our voice hotline earlier. Cognee memory recognised it, so this report is a comment on that ticket: no duplicate, no second incident. And if the replay's server error contradicts a match, we drop it."

### 2:30–2:40 · Beat 7: shortest repro on the ticket (window A, Shortest repro stage)

**Point at the trial grid: 12 H agents, each replaying with one step left out.**

> "Meanwhile, twelve H agents replay it in parallel, each with one step left out. In rehearsal that cut 13 steps to 5 in three and a half minutes. It'll land on this ticket during questions."

### 2:40–2:52 · Beat 8: bench (slide 5)

> "Is that luck? ABP-Bench: three planted bugs plus the twin, three runs each, two agents, live on H. 24 of 24 correct verdicts. Not-a-bug called a bug: 0 of 3. Median 78 seconds. Our agent and H's web-surfer-flash tie. Small n, our own shop."

*(Say counts, "0 of 3", never "0%". Don't claim our agent beats flash.)*

### 2:52–3:00 · Beat 9: close (slide 7)

> "Session-replay tools record and hand steps to a developer. ABP re-runs the report live and returns a verdict confirmed by Error ID, a ticket and the shortest repro. 'It's broken' in, verified repro out. Thank you."

### Optional beat, only if ready and ahead of time (or in Q&A): the charge only the log can prove

ready: 5/5 real H runs reproduced, Error ID found in the server log only Only use this if the `charge_mismatch` bug is in the shop and has had a clean rehearsal run.

**Open the hotline tab, push to talk:** "My bank took £44.99 but your site said £39.99."

> "Nothing on screen is wrong here. The page says £39.99 all the way through. The only proof is in the server log, which ABP pulls for the agent's own run. Voice is the right intake for this one: there's nothing useful to record."

If it isn't ready, skip it and say nothing about it.

---

## Backup plan if live H is slow or down

Decide at **1:45**. If the hero verdict hasn't landed, switch; don't wait in silence.

1. **Slow but alive** (verdict pending at 1:45): keep both windows on screen, do Beat 6 on Zendesk ticket #3 (real, from earlier today) and the bench slide, then come back to the live verdicts and Beat 4 before you close.
2. **Backup demo video:** `demo/backup/abp-demo.mp4` (full live run, recorded this afternoon). Have it open in a player, paused on the first frame. Line: "Live H is busy, so here's the same flow recorded this afternoon." Also uploaded at https://github.com/NoahOksuz/agent-bug-protocol/blob/main/demo/backup/abp-demo.mp4.
3. **Agent-view replay links.** Every H session has a replay of what the agent saw and did: hero https://platform.eu.hcompany.ai/agent-view/1e00bf92-5b43-43bd-9b24-95cd764830d5, twin https://platform.eu.hcompany.ai/agent-view/3a465b11-ae1d-4fe1-83e8-31f75bd71fb9, gift card https://platform.eu.hcompany.ai/agent-view/6e64818f-6235-4eae-9b11-90b9ad2b998b, kettle https://platform.eu.hcompany.ai/agent-view/ee76b423-d2f5-4b2d-99fe-82b3b89d7204. Open them in tabs before going on stage; they may need a logged-in platform session.
4. **Real artefacts from today**, always available: Zendesk ticket #3 (hotline report plus the hero as a second report) https://student-99661.zendesk.com/agent/tickets/3 and a test incident https://app.incident.io/granulavision/incidents/01M8H5BPGF5SPY9QPTMTCJY18R.
5. **Vision step slow or failing:** use the dashboard presets ("Free delivery still charged", "Not a bug: sale item"). They paste the steps as JSON and skip the video, so the replay starts about 20 s sooner. Say so if asked.

Mock mode (`REPLAY_MOCK=1`) is **not** a backup for the pitch: it is a rule-based simulator, not an agent. Never present it as H.

---

## Likely judge questions

**1. "Does it ever get it wrong? What about false positives?"**
Yes, and we measure it. In the dress rehearsal the agent once called the twin a bug: it missed the SALE badge on the toaster. We fixed the instructions so the agent checks documented exceptions item by item, and since then the twin has been correct 4 of 4. That's why the twin exists, and why the verdict has a separate "documented behaviour" outcome. On ABP-Bench the not-a-bug was called a bug 0 of 3 for each agent, and for server bugs "reproduced" also has to match an Error ID in that run's server log. We also caught a wrong memory match: Cognee matched a report to the wrong known bug, and we now drop a match when the replay's server error contradicts it. Honest caveat: all our not-a-bug cases are Help-page policies, so the set is small.

**2. "Privacy: you're recording customers' screens?"**
The recorder keeps the last 120 seconds in memory only. Nothing goes to disk, and the clip is encoded in an anonymous in-memory file. You can record a single window instead of the whole screen ("Choose screen or window…"), and Stop wipes the buffer. Nothing leaves without Report then Send. The report dialog shows exactly what will be sent: the trimmed frames, size and destination. There's no audio and no metadata, and the capture permission is the OS portal's, revocable in System Settings. The hotline is push-to-talk: each turn's audio goes to ElevenLabs speech-to-text and ABP doesn't store it; the report keeps the transcript and the extracted steps.

**3. "What does a repro cost?"**
One verdict is one H session, about 78 s median. If the bug reproduces, the shortest repro for the 13-step hero adds 12 more sessions (11 leave-one-out trials plus 1 re-check), so 13 sessions per report in total, about 3.4 min of wall time at 12 in parallel. Not-a-bug and not-reproduced reports stop at 1 session. {{COST: H credits or $ per replay session}}. Compare that with an engineer spending an hour and five emails on "can't reproduce".

**4. "Why not just Playwright scripts?"**
A Playwright script needs someone who already knows the steps and the selectors. Our input is a messy customer video or phone call with noise: a wrong coupon, scrolling, a mug added and removed. The agent works from what's on screen, judges bug versus policy, and reads the Error ID. Once ABP has the 5-step minimal repro, turning it into a Playwright regression test is the natural next step. (We do use Playwright, to script our demo "customer" recordings.)

**5. "Does this generalise beyond your demo shop?"**
The vision step and the agent work from pixels and plain-language steps, and nothing is coded to ShopCo's DOM. A real product needs to be reachable from H's cloud browser (staging is ideal) and an endpoint that returns server errors for a run tag: a small adapter over Sentry or Datadog. A stock H agent (`h/web-surfer-flash`) tied with our custom one on the bench, so the result isn't tuned to one agent. Honest caveat: these are planted bugs on our own shop with small n; real-world accuracy is the next thing to measure.

---

## Demo runbook checklist

### T−30 min
- [ ] No bench, minimise or rehearsal run in progress (they compete for H session slots, and `/reset` wipes their logs).
- [ ] Shop running: `uv run uvicorn shop.app:app --port 8001`
- [ ] Tunnel running: `cloudflared tunnel --url http://localhost:8001`
- [ ] **Tunnel URL check:** `SHOP_URL` in `.env` equals the *current* tunnel URL (tunnels change on restart), and `curl -s $SHOP_URL/help | head` returns the Help page from a phone or another network.
- [ ] `MINIMISE_WORKERS=12` in `.env` (raised H session limit for the event), then restart the dashboard.
- [ ] Dashboard running: `uv run uvicorn server:app --port 8000`
- [ ] `http://localhost:8000/config` shows H, Zendesk, Incident.io, ElevenLabs and Cognee configured and the right `shop_url`. Don't show this tab on stage.
- [ ] Custom agent present: `uv run python scripts/create_agent.py --show` (spec only), with `H_AGENT=repro-qa` in `.env`.
- [ ] One rehearsal of hero and twin passed in the last hour.
- [ ] Decide the memory state for the live hero (see the note under Beat 4) and adjust the Beat 4 line.
- [ ] Backup video `demo/backup/abp-demo.mp4` exists and plays.

### T−5 min
- [ ] **`GET $SHOP_URL/reset`** to clear carts and logs. **Only here, before the demo. Never during a run**: it wipes the server log the Error-ID match and the shortest repro depend on.
- [ ] Nobody else on the team is running H sessions. The demo needs 2 slots, then 12 for the shortest repro.
- [ ] Laptop on power, notifications off, display mirrored, browser zoom set for the projector, audio output checked for the voice note.
- [ ] Wi-Fi checked; phone hotspot ready as backup.

### Tabs, left to right
1. Slides (title slide up)
2. Dashboard window A (left half): recording `demo/recordings/delivery_threshold.mp4` ready to drop, its complaint (from `bench/scenarios.json`) on the clipboard or already in the form, **"Steps JSON" box empty** so Holo4 reads the video, **"Shortest repro" ticked**
3. Dashboard window B (right half): `demo/recordings/delivery_threshold_twin.mp4` ready, its complaint in the form, "Steps JSON" box empty
4. Zendesk ticket #3: https://student-99661.zendesk.com/agent/tickets/3
5. Incident.io (incidents list, plus the test incident https://app.incident.io/granulavision/incidents/01M8H5BPGF5SPY9QPTMTCJY18R)
6. H agent view (the live session's link from the dashboard, plus the hero link above as backup)
7. Hotline `http://localhost:8000/hotline`, mic permission granted (only for the optional beat)
8. Backup: `demo/backup/abp-demo.mp4` in a player, paused

### After the pitch
- [ ] Leave the dashboard running until the 13 → 5 note lands on the ticket; show it in Q&A.
- [ ] Don't `/reset` while any shortest repro is still running.
