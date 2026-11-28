"""Generate a synthetic "screen recording" of the demo shop for keyframe tests.

    uv run python scripts/make_test_video.py out.mp4

White page, cv2.putText "screens" (shop -> cart -> coupon -> qty change -> 500 page),
each held a few seconds, with a small cursor gliding between click targets.
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

W, H = 1280, 720
FONT = cv2.FONT_HERSHEY_SIMPLEX
NAV = [("Shop", 60), ("Cart", 150), ("Help", 240)]


def _cart(qty: int, msg: str, coupon: str, discount: float) -> list[tuple]:
    sub = 60.0 * qty
    total = sub - discount
    return [
        ("Your cart", 60, 130, 1.4, 3),
        *([(msg, 70, 185, 0.7, 1)] if msg else []),
        ("Item          Price      Quantity", 60, 240, 0.7, 1),
        (f"Pro Blender   £60.00     [ {qty} ]  [Update Pro Blender quantity]", 60, 280, 0.7, 1),
        (f"Coupon code [ {coupon:<8} ]  [Apply coupon]", 60, 350, 0.7, 1),
        ("Delivery date (YYYY-MM-DD) [          ]  [Book delivery]", 60, 400, 0.7, 1),
        (f"Subtotal: £{sub:.2f}", 60, 470, 0.7, 1),
        (f"Discount: -£{discount:.2f}", 60, 505, 0.7, 1),
        (f"Total: £{total:.2f}", 60, 560, 1.0, 2),
        ("[Checkout]", 60, 620, 0.7, 1),
    ]


# (name, seconds held, text lines (text, x, y, scale, thickness), cursor target at end)
SCREENS: list[tuple[str, float, list[tuple], tuple[int, int]]] = [
    ("products", 3.0, [
        ("ShopCo", 60, 130, 1.4, 3),
        ("Pro Blender     £60.00   [Add Pro Blender to cart]", 60, 220, 0.7, 1),
        ("Smart Kettle    £35.00   [Add Smart Kettle to cart]", 60, 270, 0.7, 1),
        ("Ceramic Mug     £8.00    [Add Ceramic Mug to cart]", 60, 320, 0.7, 1),
    ], (480, 215)),
    ("cart_3", 2.5, _cart(3, "Added Pro Blender to cart.", "", 0.0), (470, 345)),
    ("coupon", 2.5, _cart(3, "Coupon SAVE50 applied: 50% off.", "SAVE50", 90.0), (560, 275)),
    ("qty_1", 2.5, _cart(1, "Cart updated.", "SAVE50", 90.0), (110, 615)),
    ("error", 3.0, [
        ("Something went wrong", 60, 140, 1.4, 3),
        ("Internal server error. Error ID: ab12cd34", 60, 210, 0.8, 2),
        ("Back to cart", 60, 270, 0.7, 1),
    ], (110, 265)),
]


def render(lines: list[tuple]) -> np.ndarray:
    img = np.full((H, W, 3), 255, np.uint8)
    for label, x in NAV:
        cv2.putText(img, label, (x, 50), FONT, 0.7, (180, 60, 20), 1, cv2.LINE_AA)
    for text, x, y, scale, th in lines:
        cv2.putText(img, text, (x, y), FONT, scale, (20, 20, 20), th, cv2.LINE_AA)
    return img


def draw_cursor(img: np.ndarray, x: float, y: float) -> np.ndarray:
    out = img.copy()
    pts = np.array([[x, y], [x, y + 18], [x + 5, y + 14], [x + 12, y + 14]], np.int32)
    cv2.fillPoly(out, [pts], (0, 0, 0))
    return out


def make_test_video(path: Path, fps: int = 15, fourcc: str = "mp4v") -> list[tuple[float, float, str]]:
    """Write the video; return [(start_s, end_s, screen_name)] for assertions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), fps, (W, H))
    if not vw.isOpened():
        raise RuntimeError(f"VideoWriter could not open {path} with fourcc {fourcc}")
    spans, t, n = [], 0.0, 0
    cur = (W / 2, H / 2)
    for name, hold, lines, target in SCREENS:
        page = render(lines)
        frames = int(hold * fps)
        move = int(0.8 * fps)  # cursor glides for 0.8s after the page appears, then rests
        for k in range(frames):
            a = min(1.0, (k + 1) / move)
            x, y = cur[0] + (target[0] - cur[0]) * a, cur[1] + (target[1] - cur[1]) * a
            vw.write(draw_cursor(page, x, y))
            n += 1
        cur = target
        spans.append((t, n / fps, name))
        t = n / fps
    vw.release()
    return spans


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "test_recording.mp4")
    for s, e, name in make_test_video(out):
        print(f"{s:5.2f}-{e:5.2f}s  {name}")
    print("wrote", out)
