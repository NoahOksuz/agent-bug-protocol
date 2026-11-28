"""Shared data contracts between pipeline stages. Change only with care — every stage imports these."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# ---- [1] keyframes -------------------------------------------------------
class Keyframe(BaseModel):
    i: int                 # 1-based order in the final keyframe list ("Frame i")
    t: float               # seconds into the video
    path: str              # PNG path (relative to the job dir, e.g. "keyframes/frame_01.png")
    diff: float = 0.0      # change score vs previous kept frame


# ---- [2] steps -----------------------------------------------------------
class Step(BaseModel):
    n: int
    action: Literal["navigate", "click", "type", "select", "scroll", "wait"]
    target: str                    # human-readable, e.g. "Apply coupon button"
    value: str | None = None       # typed text, chosen option, URL path
    frame: int | None = None       # keyframe it came from


class ReproSteps(BaseModel):
    summary: str
    start_path: str = "/"
    steps: list[Step]
    expected: str
    actual: str
    error_text: str | None = None


# ---- [3] replay ----------------------------------------------------------
class ReproResult(BaseModel):
    """answer_schema given to the H agent."""
    reproduced: bool
    expected_behavior: bool        # true if it's intended (e.g. documented on /help)
    observed: str                  # what actually happened, values quoted exactly
    error_text: str | None = None  # exact error message / Error ID shown
    steps_taken: list[str] = Field(default_factory=list)
    notes: str = ""


class ServerError(BaseModel):
    ts: float
    method: str
    path: str
    status: int | None = None
    error: str | None = None
    error_id: str | None = None
    traceback: str | None = None
    run: str | None = None         # shop run tag (?run=) of the browser that hit it


class ReplayOutcome(BaseModel):
    result: ReproResult
    session_id: str | None = None
    agent: str = ""
    status: str = ""               # completed | failed | timed_out | interrupted | error
    started_at: float = 0.0
    duration_s: float = 0.0
    server_errors: list[ServerError] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)  # URLs or job-relative paths
    raw_answer: str | None = None  # stringified answer for debugging


# ---- [4] minimise --------------------------------------------------------
class MinimiseOutcome(BaseModel):
    original_count: int
    necessary: list[Step]          # the shortest repro, in order
    trials: list[dict] = Field(default_factory=list)  # [{"removed": n, "reproduced": bool}]


# ---- [5] tickets ---------------------------------------------------------
class TicketOutcome(BaseModel):
    verdict: Literal["reproduced", "not_a_bug", "not_reproduced"]
    severity: Literal["high", "normal", "low"]
    ticket_url: str | None = None        # Zendesk link, if filed
    ticket_path: str | None = None       # local ticket.md (always written)
    incident_url: str | None = None      # Incident.io link, if opened
    incident_preview: str | None = None  # job-relative incident_preview.json (high severity, no API key: not sent)
    reply: str = ""                      # customer-facing reply text
    reply_audio: str | None = None       # job-relative path to ElevenLabs mp3 (stretch)


# ---- job state (server) --------------------------------------------------
Stage = Literal["queued", "keyframes", "steps", "replay", "minimise", "tickets", "done", "error"]


class Job(BaseModel):
    id: str
    complaint: str
    created_at: float
    stage: Stage = "queued"
    error: str | None = None
    keyframes: list[Keyframe] = Field(default_factory=list)
    steps: ReproSteps | None = None
    replay_status: dict = Field(default_factory=dict)   # live progress from replay on_status
    replay: ReplayOutcome | None = None
    minimise: MinimiseOutcome | None = None
    ticket: TicketOutcome | None = None
    # pipeline/memory.py: {matched_job_id, ticket_url, ticket_id, similarity, explanation, count, source, confirmed}
    known_issue: dict | None = None
    # pipeline/fixer.py: {status, pr_url, branch, explanation, diff, verify: {...}, error} / live-shop re-check
    fix: dict | None = None
    recheck: dict | None = None
