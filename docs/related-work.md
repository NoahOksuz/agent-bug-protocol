# Related work: Agent Bug Protocol (ABP)

Compiled 2026-11-28 for the H Company Computer Use Agents Hackathon. Every entry was checked against the arXiv abstract, the conference page, or the vendor's own page unless it is marked **[unverified]**. Scores are the numbers the authors or vendors report about themselves.

**ABP in one line:** a customer's screen recording or voice report goes in. A computer-use agent (H `repro-qa` on Holo4-35B-A3B) replays it live in a clean cloud browser and gives a verdict: *reproduced*, *not a bug (documented behaviour)* or *not reproduced*. The verdict is cross-checked against the server log by Error ID. ABP then finds the shortest repro by leave-one-out minimisation and files Zendesk and Incident.io tickets.

---

## 1. Bug reproduction from screen recordings, video or GIFs

**V2S.** Bernal-Cárdenas, Cooper, Moran, Chaparro, Marcus, Poshyvanyk. *Translating Video Recordings of Mobile App Usages into Replayable Scenarios.* ICSE 2020. https://arxiv.org/abs/2005.09057
- What it does: object detection and classification turn an Android screen recording into a replayable script of touches. The authors report replaying about 89% of 175 videos.
- How ABP differs: V2S is Android only, uses vision models trained for the task, and needs touch indicators in the video. It replays the recording but never decides whether the behaviour is a bug.

**V2S+.** *Translating Video Recordings of Complex Mobile App UI Gestures into Replayable Scenarios.* https://arxiv.org/abs/2301.01191 (journal extension; venue **[unverified]**)
- What it does: extends V2S to complex gestures such as multi-finger input.
- How ABP differs: the same differences as V2S.

**GIFdroid.** Feng, Chen. *GIFdroid: Automated Replay of Visual Bug Reports for Android Apps.* ICSE 2022. https://arxiv.org/abs/2112.04128 · [ICSE page](https://conf.researchr.org/details/icse-2022/icse-2022-papers/12/GIFdroid-Automated-Replay-of-Visual-Bug-Reports-for-Android-Apps)
- What it does: finds keyframes in a bug GIF or video, maps them to app states from a pre-built UI transition graph, and replays the path.
- How ABP differs: ABP picks keyframes in a similar way (OpenCV), but a VLM turns them into steps and a general agent executes them. ABP needs no app-specific transition graph. It works on the web, and it gives a verdict.

**ViBR.** Feng, Wang, Tomic, Yu, Aleti, Chen. *ViBR: Automated Bug Replay from Video-based Reports using Vision-Language Models.* FSE 2026. https://arxiv.org/abs/2604.19905 · [FSE page](https://conf.researchr.org/details/fse-2026/fse-2026-research-papers/88/ViBR-Automated-Bug-Replay-from-Video-based-Reports-Using-Vision-Language-Models)
- What it does: segments the video into action scenes with CLIP, then a VLM (GPT-4o) compares the recording with the live GUI region by region and picks the next action on Android (ADB plus UIAutomator). It reproduces 72.0% of 44 recordings in arXiv v1; the FSE listing and summaries say 73.7%. Baselines: V2S 47.7%, GIFdroid 45–55%, AdbGPT 41.4%.
- How ABP differs: ViBR is the **closest academic work**, but it is Android only, measures replay success alone, and does not judge bug vs. expected behaviour. ABP targets the web with a computer-use agent and adds the verdict, the server-log cross-check and minimisation.

**SeeAction.** *Towards Reverse Engineering How-What-Where of HCI Actions from Screencasts for UI Automation.* https://arxiv.org/abs/2503.12873 (2025; venue **[unverified]**)
- What it does: recovers action scripts from screencasts, including 100 Firefox bug-reproduction screencasts.
- How ABP differs: SeeAction extracts actions only. It does not replay live and gives no verdict.

**Bug frame retrieval from gameplay videos.** https://arxiv.org/abs/2508.04895 (2025)
- What it does: GPT-4o picks the frame that best shows a game bug.
- How ABP differs: it triages video and does not reproduce anything.

## 2. Bug reproduction from textual bug reports

**ReCDroid.** Zhao, Yu, Su, Liu, Zheng, Zhang, Halfond. *ReCDroid: Automatically Reproducing Android Application Crashes from Bug Reports.* ICSE 2019. https://par.nsf.gov/biblio/10166163 · [ICSE page](https://2019.icse-conferences.org/details/icse-2019-Technical-Papers/104/ReCDroid-Automatically-Reproducing-Android-Application-Crashes-from-Bug-Reports)
- What it does: combines NLP on the report with guided GUI exploration. It reproduced 33 of 51 crashes (63.5%).
- How ABP differs: ReCDroid is Android, crash-only and works from text. ABP handles non-crash logic bugs as well, such as wrong totals and rejected valid input.

**AdbGPT.** Feng, Chen. *Prompting Is All You Need: Automated Android Bug Replay with Large Language Models.* ICSE 2024. https://arxiv.org/abs/2306.01987
- What it does: an LLM with few-shot and chain-of-thought prompts extracts the steps (S2R), then maps them to GUI actions. It reproduces 81.3% of reports in about 254 s on average.
- How ABP differs: AdbGPT works on Android from text. ABP extracts steps from **video** with a VLM and runs them through a general computer-use agent.

**CrashTranslator.** Huang, Wang, et al. *CrashTranslator: Automatically Reproducing Mobile Application Crashes Directly from Stack Trace.* ICSE 2024. https://arxiv.org/abs/2310.07128
- What it does: explores the app from a stack trace alone, with an LLM scoring which widget to try next. It reproduces 61.3% of 75 crashes in 68.7 s on average.
- How ABP differs: CrashTranslator needs a stack trace and is mobile only. ABP starts from what the customer saw and uses the server log only to confirm the verdict.

**BugRepro.** https://arxiv.org/abs/2505.14528 (2025, Android; venue **[unverified]**)
- What it does: RAG over similar reports plus GUI exploration. It reports beating ReCDroid and AdbGPT.
- How ABP differs: BugRepro is Android and text-only.

**TreeMind.** *Automatically Reproducing Android Bug Reports via LLM-empowered Monte Carlo Tree Search.* https://arxiv.org/abs/2509.22431 (2025, Android)
- What it does: multi-agent LLM plus MCTS over UI actions.
- How ABP differs: TreeMind is Android and text-only.

**LTGDroid.** Xiao, Huang, Wu. *Enhancing LLM-Based Bug Reproduction for Android Apps via Pre-Assessment of Visual Effects.* arXiv, March 2026. https://arxiv.org/abs/2603.29623
- What it does: tries every action to see its visual effect, then guides GPT-4.1. It reports 87.5% on 75 reports, at about 20 min and $0.27 per success.
- How ABP differs: LTGDroid is Android and text-only, and slow. ABP's median is 77 s per replay.

**ReBug.** Zhang, Pei, Papadakis. *From Bug Reports to Browser-Executable Procedures: An LLM-Driven Agent for Web GUI Bug Reproduction.* arXiv preprint, 4 Aug 2026. https://arxiv.org/abs/2608.03598
- What it does: an LLM agent rebuilds missing prerequisites from a **web** bug report, drives a real browser, and checks the final state against what the report expects. On 667 reports from 4 open-source web apps it reports a 49.96% average reproduction success rate.
- How ABP differs: ReBug is the **closest web work**, but its input is **text** reports, not recordings. It does not issue an explicit "documented behaviour, not a bug" verdict, cross-check the server log or minimise the repro.

## 3. Issue-reproduction benchmarks for code agents

These measure **test generation or code fixing** from an issue, not replaying a UI.

**SWT-Bench.** Mündler, Müller, He, Vechev. *SWT-Bench: Testing and Validating Real-World Bug-Fixes with Code Agents.* NeurIPS 2024. https://arxiv.org/abs/2406.12952 · [proceedings](https://proceedings.neurips.cc/paper_files/paper/2024/hash/94f093b41fc2666376fb1f667fe282f3-Abstract.html)
- What it does: the agent writes a test that fails before the gold patch and passes after it, on Python GitHub issues.
- How ABP differs: ABP's "reproduction" is a live UI replay plus a verdict, not a unit test.

**TDD-Bench Verified.** Ahmed et al. (IBM). *TDD-Bench Verified: Can LLMs Generate Tests for Issues Before They Get Resolved?* arXiv, Dec 2024. https://arxiv.org/abs/2412.02883
- What it does: 449 issues filtered from SWE-bench Verified; the agent writes fail-to-pass tests.
- How ABP differs: the same as SWT-Bench. It is code-level, Python and text.

**SWE-bench Multimodal.** Yang, Jimenez, et al. *SWE-bench Multimodal: Do AI Systems Generalize to Visual Software Domains?* ICLR 2025. https://arxiv.org/abs/2410.03859 · https://swebench.com/multimodal
- What it does: about 617 JavaScript frontend issues, each with an image in the issue or tests. The task is to **fix** the code. The best system, SWE-agent, resolved 12%.
- How ABP differs: ABP does not touch code. It confirms or rejects the customer's report against the running product, upstream of any fix.

## 4. General web and computer-use agent benchmarks, and H's published numbers

| Benchmark | Citation | Link |
|---|---|---|
| WebVoyager | He et al., ACL 2024 (live sites, 15 websites) | https://arxiv.org/abs/2401.13919 |
| Online-Mind2Web | Xue et al., *An Illusion of Progress? Assessing the Current State of Web Agents*, COLM 2025 (300 tasks on 136 live sites; finds WebVoyager results overstate progress) | https://arxiv.org/abs/2504.01382 |
| WebArena | Zhou et al., 2023; ICLR 2024 **[venue from memory, not shown on arXiv page]** (self-hosted shop, forum, GitLab, CMS) | https://arxiv.org/abs/2307.13854 |
| OSWorld | Xie et al., 2024; NeurIPS 2024 D&B **[venue from memory]** (369 desktop tasks) | https://arxiv.org/abs/2404.07972 |
| AndroidWorld | Rawles et al., ICLR 2025 (116 tasks, 20 apps) | https://arxiv.org/abs/2405.14573 |

How ABP differs: these benchmarks score whether a task was **completed**. ABP's task is diagnostic: follow a customer's possibly noisy steps and judge whether the *outcome* is a defect. A "successful" run can end in "not a bug".

**H Company's published results** (self-reported, from H's own pages):

| Source | System | Result |
|---|---|---|
| [Holo4 post, 28 Sep 2026](https://hcompany.ai/holo4) | Holo4-35B-A3B (the model behind ABP's `repro-qa`) | OSWorld 80.8% ($0.05/task); AndroidWorld 77.6%; H's own "Agentic Task Factory" Web suite (47 web apps) 70.8% |
| same | Holo4-27B | OSWorld 85.2% ($0.08/task); OSWorld 2.0 61.7% score / 41.5% success; AndroidWorld 85.1%; Task Factory Web 80.2% |
| [Surfer 2 post, 17 Oct 2025](https://hcompany.ai/surfer-h) | Surfer 2 (Holo1.5 plus frontier models) | WebVoyager 97.1% pass@1; WebArena 69.6% pass@1; OSWorld 60.1% pass@1; AndroidWorld 87.1% |
| [Surfer-H paper, Jun 2025](https://arxiv.org/abs/2506.02865) | Surfer-H + Holo1 | WebVoyager 92.2% |
| [Computer-use Agents launch, 16 Jul 2026](https://hcompany.ai/computer-use-agents-api) | managed agents incl. `h/web-surfer-flash` | names one score, OSWorld-Verified 80.4%; other numbers are in images only |

Not found: any H result on **Online-Mind2Web**, and any published benchmark score for `h/web-surfer-flash` or `h/web-surfer-pro` specifically. The Holo4 post does not report WebVoyager or WebArena. The Holo2 post (13 Nov 2025) shows those only in bar charts I could not read.

## 5. Commercial tools, and the key question

**Jam.dev.** https://jam.dev · https://jam.dev/docs/jam-ai
- What it does: a browser extension that captures recordings, console and network data. "Jam AI" (Gemini) writes the title and repro steps, and a Jam MCP server hands everything to coding agents.
- How ABP differs: Jam documents the bug. Its docs show no agent re-running the report.

**Sentry Session Replay + Seer.** https://sentry.io/product/seer/ · https://docs.sentry.io/guides/session-replay
- What it does: replays are linked to errors and get AI summaries. Seer does root-cause analysis and auto-fix PRs from traces, logs and replays.
- How ABP differs: in Sentry the replay is evidence for root-cause analysis. I found no case of Seer re-executing the user's session.

**LogRocket Galileo.** https://logrocket.com/features/galileo
- What it does: an LLM watches recorded sessions, ranks issues by severity, and "delivers reproduction steps" (vendor wording).
- How ABP differs: Galileo writes steps from telemetry and does not replay live.

**Birdie.** https://www.birdie.so
- What it does: a support-side screen recorder that captures logs and network data. It creates Linear, Jira or GitHub issues, and its MCP feeds AI tools.
- How ABP differs: Birdie captures only; there is no automated reproduction.

**BugHerd, Marker.io.** https://bugherd.com · https://marker.io
- What it does: visual feedback widgets. BugHerd suggests AI tags (third-party review), and Marker.io has session replay plus an MCP.
- How ABP differs: neither reproduces bugs. Their AI features are thinly documented **[partly unverified]**.

**QA.tech "Bug Reproduction".** https://qa.tech/changelog/bug-reproduction-made-effortless (Apr 2025)
- What it does: AI turns a *text* bug description into a test case for its AI test agent.
- How ABP differs: QA.tech works from text and outputs a test. Its page says nothing on a bug vs. expected verdict.

**Amplitude MCP.** https://amplitude.com/blog/mcp-bug-investigation
- What it does: a coding agent searches and views session replays before fixing.
- How ABP differs: it investigates replays and does not reproduce.

**Warp computer-use "reproduce-bug-report".** https://docs.warp.dev/agents/capabilities/computer-use/testing-and-recordings/
- What it does: an agent replays a GitHub issue (text) in a sandboxed Warp build and records video proof.
- How ABP differs: Warp works from text, on its own app, and the human reads the video.

**dejabug** (OSS, 2026). https://github.com/ferreyadinarta/dejabug
- What it does: turns a web-bug screen recording into steps and, in beta, a Playwright test. It self-reports missing its own step-recall target: 0.29 median recall on 20 videos.
- How ABP differs: dejabug generates scripts, with no agentic replay and no verdict.

**Repro, Studio1-OSS** (OSS, 2026; **strongest counter-example**). https://github.com/Studio1-OSS/Repro
- What it does: a Chrome extension records a tab, with an optional 60 s instant-replay buffer, plus console and network data. MiniMax-M3.1-Flash writes the report, then a computer-use loop replays the bug in the user's browser, proposes a fix and checks it in a Docker sandbox. The authors' benchmark has 6 seeded bugs plus 1 working control on a test store, and the control was correctly "not reproduced".
- How ABP differs:
  - Repro has a tiny self-reported sample and a 4-commit, 0-star repo.
  - It replays in the reporter's own signed-in browser, not a clean cloud session.
  - It has no "documented behaviour / not a bug" class, no server-log Error-ID check, no step minimisation, no voice or desktop intake and no support-desk or incident output.

### Is this a gap? (honest answer)

**A partial gap, not an empty field.**
- **Research:** video-based replay exists on **Android** (V2S, GIFdroid, ViBR at FSE 2026). Agentic replay of **web** bugs exists from **text** (ReBug, Aug 2026 preprint). I found **no paper or benchmark that combines recording → web computer-use agent → verdict**, and none that scores false positives on intended behaviour. Existing benchmarks score replay success only.
- **Commercial:** the major capture and replay vendors (Jam, Sentry, LogRocket, Birdie, Marker.io, BugHerd) capture recordings, write steps and feed coding agents. Their public docs show **no live agentic re-run with a verdict**.
- **Strongest counter-example:** the open-source **Studio1-OSS/Repro** already records a tab, replays it with a computer-use agent and benchmarks a "should not reproduce" control. ABP must therefore **not** claim to be the first to replay a recording with an agent.
- **What ABP can defend as distinct:**
  1. an explicit three-way verdict that includes **"documented behaviour"**, measured as a false-positive rate;
  2. **server-side Error-ID confirmation**;
  3. **leave-one-out minimisation**;
  4. **multi-channel intake** (desktop buffer and voice);
  5. a support-desk and incident workflow.

The searches covered standard and one extended pass; papers or products that are not indexed may exist.

---

## Pitch-safe claims

Say these as written:

1. "Replaying bug videos has been studied for Android, from V2S in 2020 and GIFdroid in 2022 to ViBR at FSE 2026, and LLM agents have reproduced web bugs from *text* reports. We take the next step: a computer-use agent reproduces a **web** bug from the customer's **screen recording or voice call**."
2. "Existing bug-reproduction benchmarks score whether a replay succeeds. ABP-Bench also measures the **false-positive rate**: how often the agent wrongly calls documented, intended behaviour a bug."
3. "Session-replay tools like Jam, Sentry and LogRocket capture the recording and write steps for a developer or coding agent. ABP **re-runs** the report live in a clean cloud browser and returns a verdict, confirmed against the server log by Error ID."
4. "On our demo shop, across 30 real H replays, median time to verdict was 77 seconds, and every run that completed gave the correct verdict." (Say "on our demo shop"; it is a small, self-built set.)
5. "Our repro agent runs on Holo4-35B-A3B, which H reports at 80.8% on OSWorld and 77.6% on AndroidWorld."

**Do not say:**
- "first ever" or "nobody has done this". Studio1-OSS/Repro and ViBR undercut that.
- "solves bug reproduction".
- any H WebVoyager number for Holo4 or web-surfer-flash; none is published.
- percentages from ABP-Bench before it has been run with real sessions.

## Unverified or flagged

- WebArena's ICLR 2024 and OSWorld's NeurIPS 2024 D&B venues are from memory; the arXiv pages don't state them.
- ViBR's headline number is 72.0% in arXiv v1 and 73.7% on the FSE listing and in summaries.
- SWE-bench Multimodal's size varies by source: 617 (abstract), 619 or 517.
- Venues for V2S+, SeeAction, BugRepro and TreeMind are not confirmed. ReBug and LTGDroid are preprints.
- Details from the full ReBug paper were not checked, so whether it has any verdict beyond the report's expected outcome is unknown.
- BugHerd and Marker.io AI features come from third-party reviews only.
- QA.tech does not say whether its agent executes the generated test.
- There are no H numbers on Online-Mind2Web and no benchmark numbers for `h/web-surfer-flash` or `h/web-surfer-pro`.
