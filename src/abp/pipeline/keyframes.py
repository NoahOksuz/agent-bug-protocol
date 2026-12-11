"""[1] Video -> keyframes.

Samples the recording at ~4 fps, diffs small grayscale copies against the last *kept*
frame and keeps frames where the screen changed. Screen recordings of a mostly-white
site produce tiny global diffs (a total changing is a small region), so the score is
max(global mean diff, LOCAL_WEIGHT * worst block's mean diff).

    uv run python -m abp.pipeline.keyframes video.mp4 out_dir
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from abp.pipeline.models import Keyframe

# ---- tuning knobs ----------------------------------------------------------
SAMPLE_FPS = 4.0        # frames inspected per second of video
DIFF_WIDTH = 320        # grayscale diff resolution
NOISE_FLOOR = 12        # per-pixel abs diff below this is codec noise -> 0
BLOCK = 32              # px block (at DIFF_WIDTH) for the localized score
LOCAL_WEIGHT = 0.25     # weight of the max-block score vs the global mean
THRESHOLD = 1.2         # starting score threshold (cursor moves score ~0.5-0.9); halved until >= MIN_FRAMES kept
MIN_THRESHOLD = 0.3
MIN_FRAMES = 4
MIN_GAP_S = 0.5         # min seconds between kept frames
SETTLE_S = 1.0          # after a change, follow consecutive changes this long (typing, page load)
SAVE_WIDTH = 1280       # saved PNGs are downscaled to at most this width


@dataclass
class _Sample:
    t: float
    small: np.ndarray   # blurred grayscale at DIFF_WIDTH
    png: bytes          # encoded frame at <= SAVE_WIDTH


def _resize_max_w(img: np.ndarray, max_w: int) -> np.ndarray:
    h, w = img.shape[:2]
    if w <= max_w:
        return img
    return cv2.resize(img, (max_w, round(h * max_w / w)), interpolation=cv2.INTER_AREA)


def _sample(video_path: Path) -> list[_Sample]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not (1.0 <= fps <= 240.0):  # webm from MediaRecorder often reports 0 / 1000
        fps = 30.0
    samples: list[_Sample] = []
    idx, prev_t, next_t = -1, -1.0, 0.0
    while cap.grab():
        idx += 1
        msec = cap.get(cv2.CAP_PROP_POS_MSEC)
        t = msec / 1000.0 if msec > 0 and idx > 0 else idx / fps
        if t <= prev_t:  # garbage/non-monotonic timestamps -> frame-count clock
            t = max(idx / fps, prev_t + 1e-3)
        prev_t = t
        if t + 1e-6 < next_t:
            continue
        ok, frame = cap.retrieve()
        if not ok or frame is None:
            continue
        next_t = t + 1.0 / SAMPLE_FPS
        gray = cv2.cvtColor(_resize_max_w(frame, DIFF_WIDTH), cv2.COLOR_BGR2GRAY)
        if gray.shape[1] < DIFF_WIDTH:
            gray = cv2.resize(gray, (DIFF_WIDTH, round(gray.shape[0] * DIFF_WIDTH / gray.shape[1])))
        small = cv2.GaussianBlur(gray, (3, 3), 0)
        png = cv2.imencode(".png", _resize_max_w(frame, SAVE_WIDTH), [cv2.IMWRITE_PNG_COMPRESSION, 1])[1]
        samples.append(_Sample(t, small, png.tobytes()))
    cap.release()
    if not samples:
        raise RuntimeError(f"no frames decoded from {video_path}")
    return samples


def _score(a: np.ndarray, b: np.ndarray) -> float:
    d = cv2.absdiff(a, b)
    d[d < NOISE_FLOOR] = 0
    h, w = d.shape
    bh, bw = max(1, h // BLOCK), max(1, w // BLOCK)
    blocks = d[: bh * BLOCK, : bw * BLOCK].reshape(bh, BLOCK, bw, BLOCK).mean(axis=(1, 3)) \
        if h >= BLOCK and w >= BLOCK else d
    return max(float(d.mean()), LOCAL_WEIGHT * float(blocks.max()))


def _select(s: list[_Sample], thr: float) -> list[tuple[int, float]]:
    """Greedy pass -> [(sample index, score vs previous kept)]."""
    kept = [(0, 0.0)]
    i, n = 1, len(s)
    while i < n:
        last = kept[-1][0]
        sc = _score(s[last].small, s[i].small)
        if sc >= thr and s[i].t - s[last].t >= MIN_GAP_S:
            j = i  # settle: skip ahead while the screen is still changing
            while j + 1 < n and s[j + 1].t - s[i].t <= SETTLE_S and _score(s[j].small, s[j + 1].small) >= thr:
                j += 1
            kept.append((j, _score(s[last].small, s[j].small)))
            i = j + 1
        else:
            i += 1
    if kept[-1][0] != n - 1:  # always end on the final state
        if len(kept) > 1 and _score(s[kept[-1][0]].small, s[n - 1].small) < thr:
            kept.pop()  # final frame ~= last kept one (e.g. only the cursor moved): replace it
        prev = kept[-1][0]
        kept.append((n - 1, _score(s[prev].small, s[n - 1].small)))
    return kept


def extract_keyframes(video_path: Path, job_dir: Path, max_frames: int = 15) -> list[Keyframe]:
    video_path, job_dir = Path(video_path), Path(job_dir)
    samples = _sample(video_path)

    thr = THRESHOLD
    kept = _select(samples, thr)
    while len(kept) < MIN_FRAMES and thr / 2 >= MIN_THRESHOLD:
        thr /= 2
        kept = _select(samples, thr)

    if len(kept) > max_frames:  # keep first, last + biggest changes, in time order
        middle = sorted(kept[1:-1], key=lambda k: -k[1])[: max(0, max_frames - 2)]
        idxs = sorted({kept[0][0], kept[-1][0], *(k[0] for k in middle)})[:max_frames]
        kept = [(idxs[0], 0.0)] + [(b, _score(samples[a].small, samples[b].small)) for a, b in zip(idxs, idxs[1:])]

    out_dir = job_dir / "keyframes"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.png"):
        old.unlink()
    frames: list[Keyframe] = []
    for i, (si, sc) in enumerate(kept, 1):
        rel = f"keyframes/frame_{i:02d}.png"
        (job_dir / rel).write_bytes(samples[si].png)
        frames.append(Keyframe(i=i, t=round(samples[si].t, 2), path=rel, diff=round(sc, 3)))
    (out_dir / "keyframes.json").write_text(json.dumps([f.model_dump() for f in frames], indent=2))
    return frames


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: python -m abp.pipeline.keyframes video.mp4 out_dir [max_frames]")
    kfs = extract_keyframes(Path(sys.argv[1]), Path(sys.argv[2]), *(int(a) for a in sys.argv[3:4]))
    for k in kfs:
        print(f"Frame {k.i:2d}  t={k.t:6.2f}s  diff={k.diff:7.3f}  {k.path}")
