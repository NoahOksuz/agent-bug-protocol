"""Milestone check: an H agent reproduces a planted bug from hand-written steps.

    uv run python scripts/try_replay.py bug1|bug2|notabug|delivery_threshold|delivery_threshold_twin|
                                       giftcard_locale|kettle_resurrect|charge_mismatch|
                                       search_wrong_item [--agent h/web-surfer-pro] [--mock]
                                       [--shop http://localhost:8001] [--minimise] [--job-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import RUNS_DIR, settings  # noqa: E402  (loads .env)
from pipeline.models import ReproSteps, Step  # noqa: E402

SCENARIOS: dict[str, tuple[str, ReproSteps]] = {
    "bug1": (
        "I used the SAVE50 coupon on three blenders, then changed my mind and only wanted one. "
        "The total went weird and checkout just crashed with an error.",
        ReproSteps(
            summary="Applying SAVE50 then lowering a quantity gives a negative total and checkout fails",
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target="Shop home page", value="/"),
                Step(n=2, action="click", target="Add Pro Blender to cart"),
                Step(n=3, action="navigate", target="Shop home page", value="/"),
                Step(n=4, action="click", target="Add Pro Blender to cart"),
                Step(n=5, action="navigate", target="Shop home page", value="/"),
                Step(n=6, action="click", target="Add Pro Blender to cart"),
                Step(n=7, action="type", target="Coupon code", value="SAVE50"),
                Step(n=8, action="click", target="Apply coupon"),
                Step(n=9, action="type", target="Pro Blender Quantity", value="1"),
                Step(n=10, action="click", target="Update Pro Blender quantity"),
                Step(n=11, action="wait", target="Total on the cart page"),
                Step(n=12, action="click", target="Checkout"),
            ],
            expected="Total recalculates to £30.00 (50% of one blender) and checkout succeeds",
            actual="Total shows a negative amount and checkout shows 'Something went wrong'",
            error_text="Internal server error. Error ID",
        ),
    ),
    "bug2": (
        "I tried to book delivery for 30 December and the site broke with an error page.",
        ReproSteps(
            summary="Booking delivery on 2026-12-30 returns a server error",
            start_path="/",
            steps=[
                Step(n=1, action="click", target="Add Ceramic Mug to cart"),
                Step(n=2, action="type", target="Delivery date (YYYY-MM-DD)", value="2026-12-30"),
                Step(n=3, action="click", target="Book delivery"),
            ],
            expected="Delivery is booked for 2026-12-30",
            actual="'Something went wrong' error page",
            error_text="Internal server error. Error ID",
        ),
    ),
    "notabug": (
        "Your SAVE50 promo code doesn't work! It just says not recognised.",
        ReproSteps(
            summary="Coupon code rejected as not recognised",
            start_path="/",
            steps=[
                Step(n=1, action="click", target="Add Ceramic Mug to cart"),
                Step(n=2, action="type", target="Coupon code", value="SAVE5O"),
                Step(n=3, action="click", target="Apply coupon"),
            ],
            expected="50% discount applied",
            actual="Message: Coupon not recognised",
            error_text="Coupon not recognised",
        ),
    ),    "delivery_threshold": (
        "Your site literally says I've unlocked free delivery and then charges me £4.99 anyway. My basket is £53. And when I try to pay it just says 'Something went wrong'. Tried three times. Sort it out.",
        ReproSteps(
            summary='Choosing Standard delivery under £50 and then crossing £50 keeps the £4.99 fee and checkout fails',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="scroll", target='Product list'),
                Step(n=3, action="click", target='Add Smart Kettle to cart'),
                Step(n=4, action="click", target='Delivery information'),
                Step(n=5, action="click", target='Choose Express delivery (£9.99)'),
                Step(n=6, action="click", target='Choose Standard delivery (£4.99)'),
                Step(n=7, action="type", target='Coupon code', value='FREEDELIVERY'),
                Step(n=8, action="click", target='Apply coupon'),
                Step(n=9, action="click", target='Add Ceramic Mug to cart'),
                Step(n=10, action="type", target='Ceramic Mug Quantity', value='0'),
                Step(n=11, action="click", target='Update Ceramic Mug quantity'),
                Step(n=12, action="click", target='Add Coffee Beans 1kg to cart'),
                Step(n=13, action="click", target='Checkout'),
            ],
            expected='Delivery becomes free once eligible spend passes £50 and checkout succeeds',
            actual="Cart says free delivery is unlocked but still charges £4.99; checkout shows 'Something went wrong'",
            error_text='Internal server error. Error ID',
        ),
    ),
    "delivery_threshold_twin": (
        'Your site says free delivery over £50. My basket was £53 and you still charged me £4.99 delivery. Rip-off.',
        ReproSteps(
            summary='£53 basket including a sale toaster is still charged £4.99 standard delivery',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="click", target='Add Smart Kettle to cart'),
                Step(n=3, action="click", target='Choose Standard delivery (£4.99)'),
                Step(n=4, action="click", target='Shop link'),
                Step(n=5, action="click", target='Add Retro Toaster to cart'),
                Step(n=6, action="click", target='Checkout'),
                Step(n=7, action="click", target='Place order'),
            ],
            expected='Free standard delivery on a £53 basket',
            actual='Charged £4.99 delivery, total £57.99',
            error_text=None,
        ),
    ),
    "giftcard_locale": (
        "Tried to buy a 50 euro gift card for my sister. Your basket says 5 000,00 €?!? I pressed checkout anyway hoping it was a display glitch and got 'Something went wrong'. Is my card being charged 5000??",
        ReproSteps(
            summary='On the France site a gift card amount typed as 50,00 becomes 5 000,00 € and checkout fails',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="click", target='Ship to France (€ EUR)'),
                Step(n=3, action="scroll", target='Product list'),
                Step(n=4, action="click", target='Add Ceramic Mug to cart'),
                Step(n=5, action="click", target='Help link'),
                Step(n=6, action="click", target='Gift cards link'),
                Step(n=7, action="type", target='Recipient name', value='Sophie'),
                Step(n=8, action="type", target='Gift card amount', value='50,00'),
                Step(n=9, action="type", target='Message', value='Happy birthday'),
                Step(n=10, action="click", target='Add gift card to cart'),
                Step(n=11, action="type", target='Ceramic Mug Quantity', value='0'),
                Step(n=12, action="click", target='Update Ceramic Mug quantity'),
                Step(n=13, action="click", target='Checkout'),
            ],
            expected='A 50,00 € gift card in the basket and a working checkout',
            actual="Basket shows the gift card at 5 000,00 €; checkout shows 'Something went wrong'",
            error_text='Internal server error. Error ID',
        ),
    ),
    "kettle_resurrect": (
        "I took the kettle OUT of my basket. Twice. It keeps coming back on the order page. I nearly paid for a kettle I don't want. Your site is haunted.",
        ReproSteps(
            summary='Signed in, removing the saved-basket kettle via quantity 0 brings it back on the review page',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="scroll", target='Product list'),
                Step(n=3, action="click", target='Help link'),
                Step(n=4, action="click", target='Shop link'),
                Step(n=5, action="click", target='Add Pro Blender to cart'),
                Step(n=6, action="click", target='Add Ceramic Mug to cart'),
                Step(n=7, action="click", target='Sign in as demo customer (no password)'),
                Step(n=8, action="click", target='Remove Ceramic Mug'),
                Step(n=9, action="type", target='Smart Kettle Quantity', value='0'),
                Step(n=10, action="click", target='Update Smart Kettle quantity'),
                Step(n=11, action="click", target='Delivery information'),
                Step(n=12, action="click", target='Checkout'),
            ],
            expected='The kettle stays removed and is not on the order review page',
            actual="After 'Smart Kettle removed from your basket.' the Review your order page lists Smart Kettle x 1 again",
            error_text=None,
        ),
    ),
    "charge_mismatch": (
        "Hi, I ordered a kettle this morning. The website said thirty-nine ninety-nine, I've got the confirmation "
        "right here. But my banking app says forty-four ninety-nine has gone out. I'd picked express first, saw "
        "the price on the order page, went back and changed it to standard. I don't have a video or anything, "
        "I was on my phone.",
        ReproSteps(
            summary='Choosing Express, reviewing the order, then switching to Standard charges the card the '
                    'stale Express total (bank took £44.99, confirmation says £39.99)',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="click", target='Add Smart Kettle to cart'),
                Step(n=3, action="click", target='Add Ceramic Mug to cart'),
                Step(n=4, action="click", target='Choose Express delivery (£9.99)'),
                Step(n=5, action="click", target='Remove Ceramic Mug'),
                Step(n=6, action="click", target='Checkout'),
                Step(n=7, action="click", target='Back to cart'),
                Step(n=8, action="click", target='Delivery information'),
                Step(n=9, action="click", target='Choose Standard delivery (£4.99)'),
                Step(n=10, action="type", target='Coupon code', value='WINTER'),
                Step(n=11, action="click", target='Apply coupon'),
                Step(n=12, action="click", target='Checkout'),
                Step(n=13, action="click", target='Place order'),
            ],
            expected='The card is charged exactly the order total shown on the confirmation (£39.99)',
            actual="The order confirmation says 'Total charged: £39.99' but the customer's bank shows £44.99 taken",
            error_text=None,
        ),
    ),
    "search_wrong_item": (
        "I searched 'mug', clicked Add to cart on the Ceramic Mug, and my basket has a PRO BLENDER in it. "
        "Sixty quid! I nearly paid for it. When I add things without searching it's fine?!",
        ReproSteps(
            summary='Adding the Ceramic Mug from the "mug" search results puts a £60 Pro Blender in the basket',
            start_path="/",
            steps=[
                Step(n=1, action="navigate", target='Shop home page', value='/'),
                Step(n=2, action="type", target='Search products', value='mugg'),
                Step(n=3, action="click", target='Search'),
                Step(n=4, action="click", target='Shop link'),
                Step(n=5, action="click", target='Add Coffee Beans 1kg to cart'),
                Step(n=6, action="type", target='Search products', value='mug'),
                Step(n=7, action="click", target='Search'),
                Step(n=8, action="click", target='Add Ceramic Mug to cart'),
                Step(n=9, action="click", target='Delivery information'),
                Step(n=10, action="click", target='Remove Coffee Beans 1kg'),
                Step(n=11, action="scroll", target='Cart'),
                Step(n=12, action="click", target='Checkout'),
            ],
            expected='The Ceramic Mug (£8.00) is added to the basket and is the item on the review page',
            actual="Clicking 'Add Ceramic Mug to cart' on the search results says 'Added Pro Blender to cart.'; "
                   "the basket and Review your order page list Pro Blender £60.00",
            error_text=None,
        ),
    ),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=sorted(SCENARIOS))
    ap.add_argument("--agent", default=None, help=f"default {settings.H_AGENT}")
    ap.add_argument("--mock", action="store_true", help="REPLAY_MOCK=1: drive the shop over HTTP, no credits")
    ap.add_argument("--shop", default=None, help=f"shop base URL (default {settings.SHOP_URL})")
    ap.add_argument("--no-fallback", action="store_true")
    ap.add_argument("--minimise", action="store_true", help="also run leave-one-out minimisation")
    ap.add_argument("--job-dir", default=None)
    args = ap.parse_args()
    if args.mock:
        os.environ["REPLAY_MOCK"] = "1"

    from pipeline.replay import replay  # after env is set

    complaint, steps = SCENARIOS[args.scenario]
    job_dir = Path(args.job_dir) if args.job_dir else RUNS_DIR / f"try_{args.scenario}_{int(time.time())}"
    t0 = time.time()
    seen_view = set()

    def on_status(s: dict) -> None:
        if s.get("view_url") and s["view_url"] not in seen_view:
            seen_view.add(s["view_url"])
            print(f"\n>>> AGENT VIEW: {s['view_url']}\n", flush=True)
        shot = f"  [{s['screenshot']}]" if s.get("screenshot") else ""
        print(f"[{time.time() - t0:6.1f}s] {s.get('status', ''):<10} {s.get('message', '')}{shot}", flush=True)

    print(f"Scenario {args.scenario} | job dir {job_dir} | mock={os.environ.get('REPLAY_MOCK') == '1'}",
          flush=True)
    outcome = replay(steps, complaint, job_dir=job_dir, on_status=on_status, agent=args.agent,
                     shop_url=args.shop, fallback=not args.no_fallback)
    print("\n=== ReplayOutcome ===")
    print(outcome.model_dump_json(indent=2))
    print(f"\nwall time {time.time() - t0:.1f}s | reproduced={outcome.result.reproduced} "
          f"expected_behavior={outcome.result.expected_behavior} status={outcome.status} "
          f"server_errors={len(outcome.server_errors)}")

    if args.minimise:
        from pipeline.minimise import minimise
        print("\n=== minimise ===", flush=True)
        m = minimise(steps, complaint, job_dir=job_dir,
                     on_progress=lambda p: print(f"  trial {p['done']}/{p['total']}: without step "
                                                 f"{p['removed']} -> reproduced={p['reproduced']}",
                                                 flush=True))
        print(json.dumps(m.model_dump(), indent=2))
        print(f"minimal: {len(m.necessary)} of {m.original_count} steps")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
