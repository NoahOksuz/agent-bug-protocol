# ABP backup demo video

**`abp-demo.mp4`**: 2:42, 1440×900, h264 with faststart, no audio. It is a real run of the dashboard (`http://localhost:8000`) recorded on 28 Nov 2026 at 14:28–14:39, using live H sessions, live Zendesk and the ElevenLabs voice note. Use it if live H is slow on stage. It follows the story in `docs/pitch.md`: first the hero bug is reproduced, then the not-a-bug twin gets the opposite verdict.

The captions are burned in (an on-page overlay recorded with the page). Waiting stretches are fast-forwarded and show a "▶▶ N×" badge in the top right. The verdict, Error ID, ticket, voice note and shortest-repro moments play at 1×.

**Files were renamed for take 2:** this take's cut is `abp-demo-v1.mp4` (also copied to `abp-demo.mp4` until take 2 replaces it), and its raw files are `raw-v1.webm`, `timeline-v1.json` and `insert_verdict-v1.webm`.

Take 2 (verdict → Zendesk → fix PR → merge → live re-check) is ready but has **not been recorded**; it needs the user's go-ahead because it merges a PR and pushes to `NoahOksuz/shopco-demo` main. To record it, run `uv run python scripts/record_dashboard_demo.py take2`. That runs `scripts/shop-reset-demo.sh` afterwards. To splice a real Zendesk screen clip into take 2, run `uv run python scripts/record_dashboard_demo.py insert --at zendesk --clip demo/backup/zendesk-real.mp4` (or `--at zendesk_note`), then `… edit`.

Regenerate take 1 with `uv run python scripts/record_dashboard_demo.py all`. That runs about 11 minutes, creates new Zendesk tickets and comments, and starts about 14 H sessions. Use `… edit` to re-cut from `raw.webm` plus `timeline.json`, and `… stills` to retake the PNGs.

## Beats

| Time | Beat |
|---|---|
| 0:00 | Intro. Dashboard idle: "ABP · Agent Bug Protocol" |
| 0:06 | Customer B (the twin) uploads `delivery_threshold_twin.mp4` and the complaint through the New report form. Shortest repro is off. |
| 0:14 | Customer A (the hero) uploads `delivery_threshold.mp4` and the complaint. **Shortest repro is ticked.** |
| 0:22 | 1 · Keyframes extracted from the recording (15 frames) |
| 0:33 | 2 · The vision model turns the video into **12 steps**, noise included (wrong coupon, mug added and removed) |
| 0:39 | 3 · The H agent replays the steps live, with the "Watch live on H" button highlighted. The replay is fast-forwarded (real time 1:44). |
| 1:01 | 4 · **Verdict: Reproduced.** Error ID **2a241d6f**, matched in the server log: `OrderTotalMismatch: basket total does not match repriced order, basket 57.99 vs repriced 53.00` (see note 3 below) |
| 1:16 | Cognee memory: amber **"Known issue · 2nd report · Zendesk #3"** banner. ABP comments on #3 instead of filing a duplicate. |
| 1:24 | 5 · The Zendesk ticket card (**#3**, severity high). No Incident.io incident was opened (see note 5 below). |
| 1:34 | 5 · Customer reply as text plus an **ElevenLabs voice note**. The player is shown playing. |
| 1:43 | 6 · Shortest repro: leave-one-out trials, 12 H sessions in parallel. Fast-forwarded; real time was about 6.5 minutes. |
| 2:05 | 6 · **12 → 4 steps**, verified, and appended to Zendesk #3 |
| 2:18 | Twin: same complaint, **Not a bug**, with the Help rule about sale items in the caption. Shows the twin's ticket card (#7, severity low) and its reply. |
| 2:35 | Outro: "It's broken" in → verified repro, Error ID, ticket and reply out |

## Jobs and links created by this run

| What | Link |
|---|---|
| Hero job | `20261128-142905-ad4c`: http://localhost:8000/#20261128-142905-ad4c |
| Hero H replay (1:44) | https://platform.eu.hcompany.ai/agent-view/eaf68d82-9af3-4f00-b167-b3d56dfb0944 |
| Hero Zendesk | Comment, plus the 4-step shortest repro, added to **#3**: https://student-99661.zendesk.com/agent/tickets/3 (the known issue; no new ticket) |
| Hero Incident.io | None opened (`incident_url` is null) |
| Hero shortest repro | 12 trial sessions (11 leave-one-out runs plus 1 verification). Result: 12 → 4. The kept steps are Add Smart Kettle → Choose Standard delivery (£4.99) → Add Coffee Beans 1kg → Checkout |
| Twin job | `20261128-142856-bb67`: http://localhost:8000/#20261128-142856-bb67 |
| Twin H replay (1:01) | https://platform.eu.hcompany.ai/agent-view/6c4df58a-5af1-40c0-b233-ee416e625857 |
| Twin Zendesk | **#7** (not_a_bug, severity low, "logged for the record"): https://student-99661.zendesk.com/agent/tickets/7 |
| Aborted take 1, twin only | Job `20261128-142739-da6b` ran to completion (not_a_bug). Zendesk **#6**: https://student-99661.zendesk.com/agent/tickets/6. H session: https://platform.eu.hcompany.ai/agent-view/f7abba05-2a4f-46cf-b943-457b791c300c |

## Stills (2× resolution, from the finished jobs)

- `hero-verdict-error-id.png`: Reproduced, Error ID 2a241d6f matches the server log, and the server-log evidence
- `hero-known-issue-banner.png`: page header with the amber known-issue banner (Zendesk #3, 2nd report)
- `hero-zendesk-ticket.png`: ticket card, Zendesk #3, severity high
- `hero-shortest-repro.png`: 12 → 4 steps, with the trial chips and the verified line
- `hero-customer-reply.png`: reply text and voice-note player
- `hero-vision-steps.png`: the 12 vision steps
- `hero-agent-replay.png`: the replay card with the "Watch live on H" button
- `twin-not-a-bug-verdict.png`: the twin's Not a bug verdict
- `twin-not-a-bug-help-rule.png`: the same card with Agent notes open. It quotes the Help rule: "Sale items and gift cards don't count towards the £50 free-delivery threshold."
- `twin-header.png`, `twin-customer-reply.png`

## Things to know (honest notes)

1. **The shortest repro is 12 → 4, not 13 → 5.** On this take, the vision model extracted 12 steps (other runs gave 13–14), so the leave-one-out search ended at 4. The pitch line "13 → 5" does not match this video. Say "twelve down to four" if you play it.
2. **The twin caption was patched in the edit.** On the live take, the recorder script showed "verdict: see README" on the twin beat. That was a bug in my script: it expected `reproduced=false`, but the agent returned `reproduced=true, expected_behavior=true` and the dashboard verdict was `not_a_bug`. The dashboard itself correctly showed **Not a bug** throughout. The edit overlays the correct caption, rendered with the same overlay code (`caption_fix` in `timeline.json`). The script is now fixed for future takes.
3. **The 1:01–1:16 verdict shot is re-filmed.** On the live take, the dashboard auto-scrolled to the Ticket card as soon as the verdict landed, so the "Reproduced" headline and the Error-ID match box scrolled out of view. Those 14 seconds come from `insert_verdict.webm`, a re-visit of the same finished hero job (no new H session). The tag at the top reads "same run · verdict card" instead of "LIVE". The live take is still in `raw.webm` at about 2:27–2:42. The script now keeps the verdict card in view during the hold.
4. **The hero's customer reply has the wrong workaround.** It says "if you change a quantity after adding a coupon, re-enter the coupon code…", which is advice for the SAVE50 coupon bug, not the delivery bug. The job log shows that Cognee first matched the older coupon report `20261128-110224-d933`, then corrected itself to Zendesk #3 using the error signature. The reply text appears to keep the coupon advice. You can see this in the video at 1:34.
5. **No Incident.io incident in this run.** The hero was a known issue (comment on #3), and the twin was not a bug, so the pipeline opened no incident. The earlier hero report behind #3 is where the incident would be.
6. **Known-issue count says "2nd report".** At least three reports today hit #3 (`131330-2732`, `131947-5c28`, which was interrupted by a server restart, and this one), so the counter seems to skip interrupted jobs.
7. **The twin's reply text is a bit garbled.** It reads "…designed to behave: reproduced the customer's exact flow. You'll find more details on our Help page." It doesn't quote the rule; the verdict card's Agent notes do.
8. **The twin filed a low-severity Zendesk ticket (#7, and #6 from take 1).** The dashboard labels these "logged for the record". Take 1 aborted because the form's submit button is hidden while a running job is open, so the twin from take 1 (`…-da6b`, #6) is an extra.

## Files

- `abp-demo.mp4`: the edited cut (tracked in git)
- `raw-v1.webm`: the full live take, 10:22, about 111 MB, gitignored through `*.webm`
- `insert_verdict-v1.webm`: the re-filmed verdict card, gitignored
- `timeline-v1.json`: beat marks (seconds into `raw-v1.webm`), the hold and fast-forward settings, job ids, verdicts and the edit plan
- `.run.log`, `.run1-failed.log`: recorder logs from take 2 and the aborted take 1

## Update 15:09: real Zendesk clip spliced in
- 1:34.5–1:57: **5b · The same ticket in Zendesk**: steps, Error ID, shortest repro, fix-PR note, H agent screenshots. It was recorded by hand in the agent UI, and the right sidebar (the requester's email) is cropped out.
- Everything after it moves 22.4 s later. Total length is now 3:05.
- The cut without the clip is kept locally as `abp-demo-pre-zendesk.mp4` (not tracked).

## 15:34: take 2 is now `abp-demo.mp4` (3:36), the full stage flow
0:00 intro · 0:05 submit · 0:13 keyframes · 0:22 steps · 0:27 live H replay · 0:45 **Reproduced + Error ID** ·
1:00 known issue (Cognee) · 1:06 ticket + voice reply · 1:12 Zendesk ticket (API card) · 1:30 **Propose fix** (Holo4) ·
1:48 **fix verified by H** · 2:04 **PR #3 on GitHub** · 2:22 diff · 2:33 **merged** · 2:44 `shop-restart.sh` ·
2:52 re-check on live shop · 3:07 **✅ bug gone** · 3:16 Zendesk note · 3:29 outro.
Take 1 with the real Zendesk clip is kept locally as `abp-demo-take1-zendesk.mp4`. After recording, `shop-reset-demo.sh` re-planted the bugs.

## 15:39: `abp-demo.mp4` is now the 2-minute cut (1:59)
It is take 2 sped up evenly by 1.8x for the 2-minute submission limit. The full-speed 3:36 cut is `abp-demo-full.mp4`.
