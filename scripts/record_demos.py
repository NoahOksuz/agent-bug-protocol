"""Record realistic "customer" screen recordings of the demo shop for the ABP demo scenarios.

    uv run python scripts/record_demos.py                 # all four scenarios
    uv run python scripts/record_demos.py giftcard_locale # one (or several) by id
    uv run python scripts/record_demos.py --list

Follows the per-scenario recording scripts in docs/demo-bugs.md §6 (including the noise steps), against
the *local* shop (start it with `uv run abp shop`; default http://localhost:8001, never calls /reset). Each recording gets a fresh headless
browser context (own `sid` cart cookie), a `?run=rec-<scenario>` tag + `run` cookie so every server log line
is attributable, a 1280x720 viewport, and an injected fake cursor / click ripple / focus outline so the
vision model can see what was clicked and typed. Output: demo/recordings/<scenario>.mp4 (h264).

No browser download: uses an already-installed Chromium-family binary (--browser, $ABP_CHROME, or the first
of google-chrome-stable / google-chrome / chromium / chromium-browser / chrome / helium found on PATH).
"""
from __future__ import annotations

import argparse
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "demo" / "recordings"
W, H = 1280, 720

# ------------------------------------------------------------------ visible interaction overlay
OVERLAY_JS = r"""
(() => {
  if (window.__abpOverlay) return; window.__abpOverlay = true;
  const css = `
    #__abp_cursor{position:fixed;left:0;top:0;width:34px;height:34px;z-index:2147483647;pointer-events:none;
      transform:translate(-6px,-4px);transition:none}
    #__abp_cursor .halo{position:absolute;left:-14px;top:-14px;width:40px;height:40px;border-radius:50%;
      background:rgba(255,200,0,.35);border:2px solid rgba(230,120,0,.8)}
    .__abp_ripple{position:fixed;z-index:2147483646;pointer-events:none;width:16px;height:16px;margin:-8px 0 0 -8px;
      border-radius:50%;border:4px solid #e53935;background:rgba(229,57,53,.25);animation:__abp_r .9s ease-out forwards}
    @keyframes __abp_r{0%{transform:scale(1);opacity:1}100%{transform:scale(5);opacity:0}}
    input:focus,textarea:focus,select:focus{outline:4px solid #ff6d00 !important;outline-offset:2px;
      box-shadow:0 0 0 8px rgba(255,109,0,.25) !important}
    #__abp_keys{position:fixed;right:28px;bottom:28px;z-index:2147483645;pointer-events:none;display:none;
      font:700 30px/1.2 ui-monospace,Menlo,Consolas,monospace;color:#fff;background:rgba(20,20,20,.88);
      padding:10px 18px;border-radius:12px;box-shadow:0 4px 18px rgba(0,0,0,.35);white-space:pre}
    #__abp_keys small{font:600 15px system-ui,sans-serif;color:#ffcc80;display:block;margin-bottom:2px}
    button.__abp_hover,summary.__abp_hover,a.__abp_hover{outline:3px solid #ff6d00 !important;outline-offset:3px}
    button.__abp_press,summary.__abp_press,a.__abp_press{outline:4px solid #e53935 !important;outline-offset:3px;
      box-shadow:0 0 0 7px rgba(229,57,53,.3) !important}
  `;
  const svg = `<div class="halo"></div><svg width="28" height="34" viewBox="0 0 28 34" style="position:absolute;left:0;top:0">
    <path d="M2 2 L2 27 L8.5 21 L13 31.5 L17.5 29.5 L13 19.5 L22 19.5 Z" fill="#111" stroke="#fff" stroke-width="2.2"
    stroke-linejoin="round"/></svg>`;
  function install() {
    if (document.getElementById('__abp_cursor') || !document.body) return;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const c = document.createElement('div'); c.id = '__abp_cursor'; c.innerHTML = svg; document.body.appendChild(c);
    let pos = {x: 640, y: 360};
    try { pos = JSON.parse(sessionStorage.getItem('__abp_pos')) || pos; } catch (e) {}
    const place = (x, y) => { c.style.left = x + 'px'; c.style.top = y + 'px'; };
    place(pos.x, pos.y);
    const k = document.createElement('div'); k.id = '__abp_keys'; document.body.appendChild(k);
    let typed = '', keyTimer = null;
    // keystroke visualiser: shows what was typed once the customer pauses (debounced), like screencast key overlays
    let showTimer = null;
    const showKeys = () => {
      clearTimeout(showTimer); clearTimeout(keyTimer);
      showTimer = setTimeout(() => {
        k.innerHTML = '<small>Typed</small>'; k.appendChild(document.createTextNode(typed || ' '));
        k.style.display = 'block';
        keyTimer = setTimeout(() => { k.style.display = 'none'; typed = ''; }, 5000);
      }, 350);
    };
    document.addEventListener('keydown', e => {
      if (e.key === 'a' && (e.ctrlKey || e.metaKey)) { typed = ''; return; }
      if (e.key.length === 1) typed += e.key; else if (e.key === 'Backspace') typed = typed.slice(0, -1); else return;
      showKeys();
    }, true);
    let hovered = null;
    const hoverable = el => el && el.closest && el.closest('button, summary, a');
    document.addEventListener('mousemove', e => {
      place(e.clientX, e.clientY);
      try { sessionStorage.setItem('__abp_pos', JSON.stringify({x: e.clientX, y: e.clientY})); } catch (err) {}
      const h = hoverable(e.target);
      if (h !== hovered) { hovered && hovered.classList.remove('__abp_hover'); hovered = h; h && h.classList.add('__abp_hover'); }
    }, true);
    document.addEventListener('mousedown', e => {
      const r = document.createElement('div'); r.className = '__abp_ripple';
      r.style.left = e.clientX + 'px'; r.style.top = e.clientY + 'px'; document.body.appendChild(r);
      setTimeout(() => r.remove(), 1000);
      const h = hoverable(e.target); h && h.classList.add('__abp_press');
    }, true);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
})();
"""


# ------------------------------------------------------------------ human-ish actor
class Actor:
    def __init__(self, page: Page, slow: float = 1.0):
        self.page, self.slow = page, slow
        self.x, self.y = 640.0, 360.0

    def hold(self, s: float) -> None:
        self.page.wait_for_timeout(int(s * 1000 * self.slow))

    def glide_to(self, x: float, y: float, dur: float = 0.8) -> None:
        steps = max(8, int(dur * 40))
        x0, y0 = self.x, self.y
        # slight arc, ease-in-out
        bend = random.uniform(-40, 40)
        for i in range(1, steps + 1):
            t = i / steps
            e = 0.5 - 0.5 * math.cos(math.pi * t)
            px = x0 + (x - x0) * e + bend * math.sin(math.pi * t) * 0.3
            py = y0 + (y - y0) * e - bend * math.sin(math.pi * t) * 0.3
            self.page.mouse.move(px, py)
            self.page.wait_for_timeout(int(dur * 1000 / steps))
        self.x, self.y = x, y

    def _ensure_visible(self, loc: Locator) -> dict:
        loc.wait_for(state="visible", timeout=10_000)
        box = loc.bounding_box()
        assert box, "no bounding box"
        top_pad, bottom_pad = 60, 8
        if box["y"] < top_pad or box["y"] + box["height"] > H - bottom_pad:
            self.glide_to(W * 0.45, H * 0.55, 0.4)   # pointer to mid-page before scrolling, off any button
            target = self.page.evaluate("window.scrollY") + box["y"] - H * 0.42
            self.smooth_scroll_to(max(0, target))
            box = loc.bounding_box()
        return box

    def smooth_scroll_to(self, y: float, dur: float = 0.9) -> None:
        self.page.evaluate(f"window.scrollTo({{top:{y:.0f},behavior:'smooth'}})")
        self.hold(dur)

    def browse(self) -> None:
        """Customer skims the product list: wheel down/up (a no-op if the page fits) while the cursor wanders."""
        self.glide_to(560, 420, 0.5)
        self.scroll_by(300, 0.7)
        self.glide_to(520, 560, 0.5)
        self.scroll_by(-300, 0.7)
        self.hold(0.5)

    def scroll_by(self, dy: float, dur: float = 1.4) -> None:
        steps = max(6, int(dur * 12))
        for _ in range(steps):
            self.page.mouse.wheel(0, dy / steps)
            self.page.wait_for_timeout(int(dur * 1000 / steps))

    def point(self, loc: Locator, hover: float = 0.4, dur: float = 0.65) -> None:
        box = self._ensure_visible(loc)
        tx = box["x"] + box["width"] * random.uniform(0.35, 0.6)
        ty = box["y"] + box["height"] * random.uniform(0.4, 0.6)
        self.glide_to(tx, ty, dur)
        self.hold(hover)

    def click(self, loc: Locator, after: float = 1.3, hover: float = 0.4, nav: bool = True) -> None:
        self.point(loc, hover)
        self.page.mouse.down()
        self.page.wait_for_timeout(140)
        if nav:
            with self.page.expect_navigation(wait_until="load", timeout=10_000):
                self.page.mouse.up()
        else:
            self.page.mouse.up()
        self.hold(after)

    def type(self, loc: Locator, text: str, after: float = 1.5, cps: float = 6.0, select_all: bool = True) -> None:
        self.point(loc, hover=0.3)
        self.page.mouse.down(); self.page.wait_for_timeout(100); self.page.mouse.up()
        self.glide_to(self.x + 70, self.y + 45, 0.3)   # move the pointer off the field so the value stays readable
        self.hold(0.25)
        if select_all:
            loc.press("Control+a")
            self.hold(0.5)
        self.page.keyboard.type(text, delay=int(1000 / cps))
        self.hold(after)

    def look_at(self, loc: Locator, hold: float = 2.0, dur: float = 0.7) -> None:
        """Hover over an on-screen value (the customer 'reading' it)."""
        box = self._ensure_visible(loc)
        self.glide_to(box["x"] + min(box["width"] * 0.5, 160), box["y"] + box["height"] * 0.5, dur)
        self.hold(hold)


# ------------------------------------------------------------------ locator helpers
def btn(p: Page, name: str) -> Locator:
    return p.get_by_role("button", name=name, exact=True).first


def nav(p: Page, name: str) -> Locator:
    return p.locator("nav.top a", has_text=name).first


def text(p: Page, s: str) -> Locator:
    return p.get_by_text(s, exact=False).first


# ------------------------------------------------------------------ scenarios (docs/demo-bugs.md §6)
def delivery_threshold(a: Actor) -> None:          # Video A, ~38 s
    p = a.page
    a.hold(2.0)
    a.browse()  # noise: scroll products
    a.click(btn(p, "Add Smart Kettle to cart"), after=1.0)
    a.look_at(text(p, "more on eligible items"), 1.2)
    a.click(p.locator("summary", has_text="Delivery information").first, after=1.3, nav=False)  # noise
    a.click(btn(p, "Choose Express delivery (£9.99)"), after=1.3)                               # noise
    a.click(btn(p, "Choose Standard delivery (£4.99)"), after=0.6)                              # ESSENTIAL
    a.look_at(text(p, "Selected: Standard delivery"), 1.2)
    a.look_at(p.locator("aside.summary p", has_text="Delivery").first, 1.3)
    a.type(p.get_by_label("Coupon code"), "FREEDELIVERY", after=1.2, cps=10)                           # noise
    a.click(btn(p, "Apply coupon"), after=1.5)                                                   # noise
    a.click(btn(p, "Add Ceramic Mug to cart"), after=1.5)                                        # noise
    a.type(p.get_by_label("Ceramic Mug quantity"), "0", after=1.2)                              # noise
    a.click(btn(p, "Update Ceramic Mug quantity"), after=1.5)                                    # noise
    a.click(btn(p, "Add Coffee Beans 1kg to cart"), after=0.8)                                   # ESSENTIAL
    a.look_at(text(p, "unlocked free standard delivery"), 1.2)
    a.look_at(p.locator("aside.summary p", has_text="Delivery").first, 1.2)
    a.look_at(p.locator("aside.summary .total").first, 1.2)
    a.click(btn(p, "Checkout"), after=0.8)                                                       # ESSENTIAL
    a.look_at(p.locator("h1").first, 3.0)   # rest on the heading, away from "Back to cart"


def delivery_threshold_twin(a: Actor) -> None:     # Video A-twin, ~25 s
    p = a.page
    a.hold(1.2)
    a.look_at(p.locator(".sale").first, 1.2)        # let the SALE badge on Retro Toaster be seen
    a.click(btn(p, "Add Smart Kettle to cart"), after=1.5)
    a.click(btn(p, "Choose Standard delivery (£4.99)"), after=0.6)
    a.look_at(text(p, "Selected: Standard delivery"), 1.2)
    a.click(nav(p, "Shop"), after=1.2)
    a.click(btn(p, "Add Retro Toaster to cart"), after=0.8)
    a.look_at(p.locator("aside.summary p.row", has_text="Subtotal").first, 1.0)
    a.look_at(p.locator("aside.summary p", has_text="Delivery").first, 1.0)
    a.look_at(text(p, "more on eligible items"), 1.5)
    a.click(btn(p, "Checkout"), after=0.8)
    a.look_at(p.locator("p.total").first, 1.5)
    a.click(btn(p, "Place order"), after=0.8)
    a.look_at(text(p, "Total charged"), 3.0)


def giftcard_locale(a: Actor) -> None:             # Video B, ~40 s
    p = a.page
    a.hold(1.5)
    a.click(btn(p, "Ship to France (€ EUR)"), after=1.6)                                         # ESSENTIAL (casual)
    a.browse()          # noise
    a.click(btn(p, "Add Ceramic Mug to cart"), after=1.5)                                        # noise
    a.click(nav(p, "Help"), after=0.6)                                                           # noise
    a.look_at(text(p, "Any amount from"), 1.6)
    a.click(nav(p, "Gift cards"), after=1.5)                                                     # ESSENTIAL
    a.type(p.get_by_label("Recipient name"), "Sophie", after=1.0, cps=10)                               # noise
    a.type(p.get_by_label("Gift card amount"), "50,00", after=2.0, cps=4.0)                     # ESSENTIAL
    a.type(p.get_by_label("Message"), "Happy birthday", after=1.2, cps=12)                              # noise
    a.click(btn(p, "Add gift card to cart"), after=0.8)                                          # ESSENTIAL
    a.look_at(text(p, "ShopCo Gift Card for Sophie"), 1.2)
    a.look_at(p.locator("aside.summary .total").first, 1.5)
    a.type(p.get_by_label("Ceramic Mug quantity"), "0", after=1.2)                              # noise
    a.click(btn(p, "Update Ceramic Mug quantity"), after=1.5)                                    # noise
    a.click(btn(p, "Checkout"), after=0.8)                                                       # ESSENTIAL
    a.look_at(p.locator("h1").first, 3.0)   # rest on the heading, away from "Back to cart"


def kettle_resurrect(a: Actor) -> None:            # Video C, ~40 s
    p = a.page
    a.hold(1.5)
    a.browse()          # noise
    a.click(nav(p, "Help"), after=0.6)                                                           # noise
    a.look_at(p.locator("h3", has_text="Returns").first, 1.5)
    a.click(nav(p, "Shop"), after=1.2)                                                           # noise
    a.click(btn(p, "Add Pro Blender to cart"), after=1.5)                                        # noise
    a.click(btn(p, "Add Ceramic Mug to cart"), after=1.5)                                        # noise
    a.click(btn(p, "Sign in as demo customer (no password)"), after=0.6)                         # ESSENTIAL
    a.look_at(text(p, "saved basket"), 2.2)
    a.click(btn(p, "Remove Ceramic Mug"), after=0.1)                                             # noise (working path)
    a.look_at(text(p, "Ceramic Mug removed"), 1.4, dur=0.4)  # pointer off the row that slides up under it
    a.type(p.get_by_label("Smart Kettle quantity"), "0", after=1.5, cps=3.0)                    # ESSENTIAL
    a.point(btn(p, "Update Smart Kettle quantity"), hover=0.8)
    a.click(btn(p, "Update Smart Kettle quantity"), after=0.6, hover=0.2)                        # ESSENTIAL
    a.look_at(text(p, "Smart Kettle removed"), 1.2)
    a.look_at(p.locator("aside.summary .total").first, 1.2)
    a.click(p.locator("summary", has_text="Delivery information").first, after=1.3, nav=False)  # noise
    a.click(btn(p, "Checkout"), after=0.8)                                                       # ESSENTIAL
    a.look_at(text(p, "Smart Kettle ×"), 1.5)
    a.look_at(p.locator("p.total").first, 2.0)


SCENARIOS: dict[str, Callable[[Actor], None]] = {
    "delivery_threshold": delivery_threshold,
    "delivery_threshold_twin": delivery_threshold_twin,
    "giftcard_locale": giftcard_locale,
    "kettle_resurrect": kettle_resurrect,
}


# ------------------------------------------------------------------ plumbing
def find_browser(explicit: str | None) -> str:
    for cand in [explicit, os.environ.get("ABP_CHROME")]:
        if cand:
            return cand
    for name in ["google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "chrome", "helium"]:
        if path := shutil.which(name):
            return path
    sys.exit("No Chromium-family browser found (set --browser or $ABP_CHROME). Not downloading one.")


def _ffmpeg_shim() -> None:
    """Playwright's record_video wants its own ffmpeg build under $PLAYWRIGHT_BROWSERS_PATH/ffmpeg-<rev>/.
    Instead of `playwright install ffmpeg` (a download), point a private browsers path at the system ffmpeg.
    We always pass executable_path, so no browser is looked up there."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    system_ffmpeg = shutil.which("ffmpeg")
    if not system_ffmpeg:
        sys.exit("ffmpeg not found on PATH (needed for record_video and the mp4 conversion)")
    shim = Path(tempfile.gettempdir()) / "abp-pw-ffmpeg-shim"
    for rev in range(1009, 1030):                  # cover whichever revision this playwright expects
        d = shim / f"ffmpeg-{rev}"
        d.mkdir(parents=True, exist_ok=True)
        link = d / "ffmpeg-linux"
        if not link.exists():
            link.symlink_to(system_ffmpeg)
        (d / "INSTALLATION_COMPLETE").touch()
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(shim)


def record(sid: str, base: str, browser_path: str, zoom: float, slow: float) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"rec-{sid}-"))
    run_tag = f"rec-{sid}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=browser_path, headless=True,
                                     args=["--hide-scrollbars", "--disable-extensions", "--no-first-run"])
        ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(tmp),
                                  record_video_size={"width": W, "height": H}, locale="en-GB")
        ctx.add_cookies([{"name": "run", "value": run_tag, "url": base}])
        ctx.add_init_script(OVERLAY_JS)
        if zoom != 1.0:
            ctx.add_init_script(f"document.addEventListener('DOMContentLoaded',()=>{{document.documentElement.style.zoom='{zoom}'}})")
        page = ctx.new_page()
        page.goto(f"{base}/?run={run_tag}", wait_until="load")
        actor = Actor(page, slow)
        page.mouse.move(actor.x, actor.y)
        t0 = time.time()
        try:
            SCENARIOS[sid](actor)
        finally:
            dur = time.time() - t0
            video = page.video
            ctx.close()
            browser.close()
            webm = Path(video.path()) if video else None
    if not webm or not webm.exists():
        sys.exit(f"[{sid}] no video produced")
    out = OUT_DIR / f"{sid}.mp4"
    # Playwright's webm starts with ~blank frames before the first paint; keep everything, re-encode to h264.
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "medium",
                    "-crf", "20", "-pix_fmt", "yuv420p", "-r", "25", "-movflags", "+faststart", str(out)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"[{sid}] {dur:.1f}s scripted -> {out.relative_to(ROOT)} ({out.stat().st_size / 1e6:.1f} MB)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenarios", nargs="*", help="scenario ids (default: all)")
    ap.add_argument("--list", action="store_true", help="list scenario ids and exit")
    ap.add_argument("--base", default=os.environ.get("ABP_SHOP_URL", "http://localhost:8001"))
    ap.add_argument("--browser", help="Chromium-family executable (default: auto-detect on PATH)")
    ap.add_argument("--zoom", type=float, default=1.0, help="CSS page zoom (1.25 = 125%%)")
    ap.add_argument("--slow", type=float, default=0.8, help="multiply all pauses by this factor")
    ap.add_argument("--seed", type=int, default=7, help="RNG seed for cursor jitter (reproducible videos)")
    args = ap.parse_args()
    if args.list:
        print("\n".join(SCENARIOS)); return
    ids = args.scenarios or list(SCENARIOS)
    bad = [s for s in ids if s not in SCENARIOS]
    if bad:
        sys.exit(f"unknown scenario(s): {bad}; choose from {list(SCENARIOS)}")
    random.seed(args.seed)
    _ffmpeg_shim()
    browser_path = find_browser(args.browser)
    print(f"browser: {browser_path}")
    for sid in ids:
        record(sid, args.base.rstrip("/"), browser_path, args.zoom, args.slow)


if __name__ == "__main__":
    main()
