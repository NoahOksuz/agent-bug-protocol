"""Keyframe extraction on a synthetic shop recording.

    uv run python -m pytest tests/test_keyframes.py     (if pytest is installed)
    uv run python tests/test_keyframes.py               (plain script)
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.keyframes import extract_keyframes  # noqa: E402
from scripts.make_test_video import make_test_video  # noqa: E402


def _check(video_name: str, fourcc: str, max_frames: int = 15) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        spans = make_test_video(tmp / video_name, fourcc=fourcc)
        job = tmp / "job"
        kfs = extract_keyframes(tmp / video_name, job, max_frames=max_frames)
        print(f"{video_name}: " + ", ".join(f"#{k.i}@{k.t:.2f}s(d={k.diff:.2f})" for k in kfs))

        assert 1 <= len(kfs) <= max_frames
        assert [k.i for k in kfs] == list(range(1, len(kfs) + 1))
        assert all(a.t < b.t for a, b in zip(kfs, kfs[1:])), "keyframes must be in time order"
        for k in kfs:
            assert k.path == f"keyframes/frame_{k.i:02d}.png"
            assert (job / k.path).stat().st_size > 1000
        for start, end, name in spans:  # every distinct screen shows up at least once
            assert any(start - 0.05 <= k.t <= end + 0.05 for k in kfs), f"no keyframe for screen {name!r}"
        assert len(kfs) <= len(spans) + 2, "cursor movement should not produce many extra frames"


def test_mp4():
    _check("rec.mp4", "mp4v")


def test_webm():
    _check("rec.webm", "VP80")


def test_max_frames_trims_but_keeps_first_and_last():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        spans = make_test_video(tmp / "rec.mp4")
        kfs = extract_keyframes(tmp / "rec.mp4", tmp / "job", max_frames=3)
        assert len(kfs) == 3
        assert kfs[0].t < 0.3 and kfs[-1].t > spans[-1][0], [k.t for k in kfs]
        assert len(list((tmp / "job" / "keyframes").glob("frame_*.png"))) == 3


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
