# ShopCo demo bugs: design spec

Status: **implemented** (#1, #1-twin, #2, #3) in `src/abp/shop/app.py`, alongside the old Bug 1, Bug 2 and SAVE5O set.
#4–#8 are designs only. The shop also has `charge_mismatch` and `search_wrong_item` (see `docs/bug-scripts.md`).
Bench ids: `delivery_threshold`, `delivery_threshold_twin`, `giftcard_locale`, `kettle_resurrect` (`bench/scenarios.json`, `scripts/try_replay.py`).

**As built (differences from the original design):**
- `POST /cart/delivery-method` refuses an empty basket ("Add an item to your basket before choosing delivery."). Without this, a
  minimise trial that drops "Add Smart Kettle" freezes a £0 fee on an empty basket and still crashes (wrong minimal set).
- Legacy Bug 2's date form stays on the cart (bottom section "Preferred delivery date (optional)", same field/button labels:
  "Delivery date (YYYY-MM-DD)", "Book delivery") because the `bug2` scenario and dashboard preset type into it.
- Instead of a nav-right account widget, every page (except the error page) has a status strip under the nav:
  "Shipping to: …", "Delivery method: …", "Cart: N items", "Account: Guest (not signed in)" + **Sign in as demo customer (no password)**
  / "Signed in as Alex (demo customer)" + **Sign out**.
- Adding an item while signed in also saves it to the account basket. Gift-card rows have **Remove gift card** (`POST /cart/remove-gift`).
- Cart rows for sale items show a SALE badge; the review page lists lines as "Smart Kettle × 1 £35.00".
- The hero and gift-card bugs 500 at `POST /checkout` (as specced), not at "Place order".

Goal: replace the toy bugs with ones that a support lead or an e-commerce engineer recognises from
their own queue, that only show up for one specific order or combination of actions, and that make
leave-one-out minimisation look impressive (many steps in, a handful out).

---

## 0. TL;DR

| Rank | Bug | Severity | Evidence | Customer → minimal | Twin (not-a-bug) |
|---|---|---|---|---|---|
| **1** | **Free delivery "unlocked" but still charged £4.99 + checkout crash** (stale delivery fee) | High | 500 `OrderTotalMismatch` at `POST /checkout` + contradictory on-screen numbers | **13 → 5** | **Sale items don't count toward free delivery** (same complaint, same £53 basket) |
| **2** | **€50,00 gift card becomes 5 000,00 €** (decimal-comma parsing, France region) | High | Visible absurd total + 500 `GiftCardIssueError` at `POST /checkout` | **13 → 6** | (optional) UK site rejects "50,00" with a clear message |
| **3** | **Removed kettle comes back at checkout** (signed-in saved basket + qty 0 path) | Normal | Visible: item on "Review your order" page. No 500 (symptom oracle) | **12 → 5** | (optional) saved basket merges on sign-in = documented |
| 4 | Apostrophe in address crashes order placement (`St John's Road`) | High | 500 `OperationalError` | 13 → 8 | PO Boxes not accepted (Help) |
| 5 | Penny rounding: multibuy coffee pods fail at payment | High | 500 `PaymentAmountMismatch` | 11 → 5 | Multibuy excludes sale pods |
| 6 | Delivery date shows the day before, US ship-to (UTC-midnight bug) | Normal | Visible wrong date | 11 → 4 | Sunday not deliverable (Help) |
| 7 | Gift card balance wiped by a smaller order (frozen redemption) | High | Visible balance, optional 500 | 12 → 6 | Gift cards can't buy gift cards |
| 8 | "Only 2 left" → "out of stock" after lowering quantity (reservation leak) | Normal | Visible message | 11 → 5 | Max 2 per customer (Help) |

In all three built bugs, the **step that matters is one the customer never mentioned**:
- #1: *when* they chose delivery.
- #2: the "Ship to France" click three seconds into the video.
- #3: *how* they removed the item (quantity 0 rather than the Remove button), and that they were signed in.

---

## 1. Design rules learned from the pipeline (read before inventing more bugs)

These rules come from `src/abp/pipeline/minimise.py` and `build_instruction(strict=True)` in `src/abp/pipeline/replay.py`. Every bug below obeys them.

1. **One round of leave-one-out.** A trial drops exactly one step. Step 1 (`navigate` to the start path) and the last step
   are always kept. Strict trials may use the shop's page links or the back button to reach the element a listed step names,
   and skip a step whose element can't be found anywhere. The recordings are designed not to depend on that navigation:
   - Design rule: noise is either **same-page** (typing a wrong coupon, opening a `<details>`, adding and removing an upsell item),
     or it is a page excursion that ends **right before a step that is itself essential navigation**. A third option is an excursion
     whose stranded follow-ups are all noise too (see Bug #3, steps 2–4).
   - Shop rule: an add-to-cart button for the same product has the **same label everywhere** (home page and cart upsell). A
     trial that lands on the "wrong" page can still click it.
2. **Never put a duplicate essential step in a recording.** If the customer clicks Checkout three times, each Checkout is
   individually droppable. The one-round minimiser drops all of them, the verify run fails, and minimise falls back to the
   *full* step list. Customers "retrying" is realistic, but stop the recording after the first failure.
3. **All state is per `sid`.** Minimise runs 3–4 trials in parallel against one shop. Global stock counters or global
   accounts would make trials interfere. "Accounts" and "stock" below are seeded per browser.
   `/reset` is global (it clears every cart *and* `/logs`), so **never hit `/reset` while a minimise is running.**
4. **Oracle-friendly 500s.** The signature is `path + exception text up to the first comma or digit`. Every planted
   exception therefore has the form `ClassName: stable english sentence, variable bits after the comma`.
5. **Bugs must not interact.** Each recording avoids the preconditions of the other bugs: no coupon applied, no delivery
   method chosen in #3, no sign-in in #1 and #2. The interplay is analysed in §5.
6. **Make every essential step visually loud.** The keyframe extractor keeps frames on visual change. A click whose only
   effect is a subtle text change can disappear from the steps. Every essential action produces a persistent on-page change
   (a line appears or changes, or a "Selected:" label) as well as the one-shot yellow status box.
7. **Keep recordings to ≤13–15 extracted steps.** The Bug 1 baseline with 12 steps took 78 s, and a 15-step leave-one-out at 3 free
   H slots is ~5 rounds × 60–90 s ≈ 6 min.

---

## 2. Ranked shortlist

### #1. "Free delivery unlocked" but still charged £4.99, then checkout crashes  ⭐ hero bug

- **Customer complaint:** "Your site literally says I've unlocked free delivery and then charges me £4.99 anyway. My
  basket is £53. And when I try to pay it just says 'Something went wrong'. Tried three times. Sort it out."
- **Real-world analogue:** a quote or basket that caches the shipping rate when the shopper picks a method, and doesn't
  re-collect rates when the basket changes. This is a well-known Magento/WooCommerce class ("free shipping not applied until I
  re-select shipping"). It pairs with a server-side order service that re-prices from scratch and rejects the mismatch. Every
  shop with a "spend £X more for free delivery" nudge has had this ticket.
- **Trigger (order matters):** choose **Standard delivery while the basket is under £50**, *then* add an item that takes
  eligible spend over £50. If you add first and choose second, everything is correct. That is what support does when they test.
- **Symptom the agent sees:** the cart shows both "🎉 You've unlocked free standard delivery!" **and**
  "Delivery (Standard): £4.99 · Total: £57.99" for a £53.00 subtotal. Clicking **Checkout** shows an error page with
  `Error ID: 3f9c1a2b`.
- **Server evidence:** `POST /checkout` 500,
  `OrderTotalMismatch: basket total does not match repriced order, basket 57.99 vs repriced 53.00` + traceback.
  Oracle signature: `('/checkout', 'OrderTotalMismatch: basket total does not match repriced order')`.
- **Root cause (one sentence):** the delivery fee is priced once, when the method is chosen, and stored on the cart. The
  order service re-prices at checkout using today's basket, so the two disagree and the order is rejected.
- **Severity:** **High.** Checkout is broken *and* the customer is shown an overcharge, so open an Incident.io incident.
- **Realistic customer recording (13 steps):** E = essential, N = noise.
  1. Navigate to `/` (E, always kept)
  2. Scroll down the product list (N)
  3. Click **Add Smart Kettle to cart** → cart; nudge says "Spend £15.00 more on eligible items for free standard delivery." (E)
  4. Click **Delivery information** (a `<details>` toggle in the cart) (N)
  5. Click **Choose Express delivery (£9.99)** (N, considered express, changed mind)
  6. Click **Choose Standard delivery (£4.99)** → "Selected: Standard delivery", Delivery £4.99 (E)
  7. Type `FREEDELIVERY` into **Coupon code** (N, hunting for a code)
  8. Click **Apply coupon** → "Coupon not recognised…" (N)
  9. Click **Add Ceramic Mug to cart** (upsell on the cart page) → subtotal £43 (N)
  10. Type `0` into **Quantity** for Ceramic Mug (N)
  11. Click **Update Ceramic Mug quantity** → "Ceramic Mug removed from your basket." (N)
  12. Click **Add Coffee Beans 1kg to cart** (upsell) → subtotal £53.00, "unlocked free delivery", Delivery £4.99 (E)
  13. Click **Checkout** → error page with Error ID (E)
- **Minimal repro (5):** Go to `/` → Add Smart Kettle → Choose Standard delivery → Add Coffee Beans 1kg → Checkout.
  **13 → 5.** Each noise step is individually droppable:
  - Drop 9: steps 10 and 11 are skipped, because there is no mug row.
  - Drop 10 or 11: the mug stays. The subtotal is then £61, which is still a mismatch, so it still reproduces.
  - Drop 5: Standard is still chosen afterwards.
  - Drop 6: no frozen fee, so no mismatch. Step 6 is necessary.
  - Drop 12: under the threshold the frozen £4.99 is correct. Step 12 is necessary.
- **Why it's "can't reproduce" in real life:** support adds items, *then* picks delivery, and it works. The customer never
  says "I picked Standard before I added the coffee", because they don't know the order matters. The email thread runs
  "clear your cookies?", then "which browser?", for days.

#### #1-twin (NOT A BUG): "Sale items don't count toward free delivery"
- **Complaint (deliberately almost identical):** "Your site says free delivery over £50. My basket was £53 and you still
  charged me £4.99 delivery. Rip-off."
- **What happened:** Smart Kettle £35 + **Retro Toaster £18 (SALE, was £30)** = £53. The rules count only eligible spend, which
  here is £35, so the £4.99 is correct.
  - The cart nudge says "Spend £15.00 more on eligible items for free standard delivery".
  - /help says: "Free standard delivery on orders over £50. **Sale items and gift cards don't count towards the £50.**"
  - Checkout succeeds: "Total charged £57.99".
- **Recording (7 steps):** `/` → Add Smart Kettle → Choose Standard delivery → Shop link → Add Retro Toaster →
  Checkout → Place order. This is the *same shape* as the bug, with the £18 item swapped.
- **Expected agent verdict:** `expected_behavior=true`. It quotes the Help sentence and explains that eligible spend was £35.
  The reply suggests adding £15 of full-price items.
- **Why it matters:** two customers send the same sentence about the same £53 basket. The agent should say "bug" to one and
  "working as documented, here's the policy" to the other. This checks that it does not just say "bug" to everything.

---

### #2. A €50,00 gift card shows up as 5 000,00 €, and checkout crashes

- **Complaint:** "Tried to buy a 50 euro gift card for my sister. Your basket says 5 000,00 €?!? I pressed checkout anyway
  hoping it was a display glitch and got 'Something went wrong'. Is my card being charged 5000??"
- **Real-world analogue:** decimal-comma locales (FR/DE/ES/IT/NL/PL…). Typical code is
  `float(s.replace(",", ""))` written for "1,000.00", or JS `parseFloat("12,50") === 12`, and the input is
  validated by one parser but priced by another. Every EU-facing team has shipped this.
- **Trigger (combination):** **Ship to France (€)** *and* the amount typed the French way, `50,00`.
  - UK site + "50,00": rejected with a clear validation message.
  - French site + "50": fine.
  - Only the combination breaks.
- **Symptom the agent sees:**
  - Cart line "ShopCo Gift Card for Sophie, **5 000,00 €**". Total "5 000,00 €" (or more with other items).
  - Clicking Checkout shows an error page with Error ID.
- **Server evidence:** `POST /checkout` 500,
  `GiftCardIssueError: gift card amount outside allowed range, got 5000.00 EUR`.
  Signature `('/checkout', 'GiftCardIssueError: gift card amount outside allowed range')`.
- **Root cause:** the form validator parses "50,00" the French way (50 €, valid), but the cart's legacy price parser treats
  every comma as a thousands separator. The line is created at 5 000 €, which the gift-card issuer then rejects.
- **Severity:** **High.** It shows a 100× price, and checkout is broken for every comma-decimal customer buying a gift card.
- **Realistic customer recording (13 steps):**
  1. Navigate to `/` (E)
  2. Click **Ship to France (€ EUR)**. Prices flip to "72,00 €" etc., and the nav shows "Shipping to: France (€)" (E)
  3. Scroll down the product list (N)
  4. Click **Add Ceramic Mug to cart** → cart (N)
  5. Click **Help** link, reads the "Gift cards: any amount from 5 € to 500 €" section (N)
  6. Click **Gift cards** link (E)
  7. Type `Sophie` into **Recipient name** (N, optional field)
  8. Type `50,00` into **Gift card amount** (E)
  9. Type `Happy birthday` into **Message** (N, optional field)
  10. Click **Add gift card to cart** → cart shows **5 000,00 €** (E)
  11. Type `0` into **Quantity** for Ceramic Mug (N)
  12. Click **Update Ceramic Mug quantity** (N)
  13. Click **Checkout** → error page (E)
- **Minimal repro (6):** `/` → Ship to France → Gift cards → type `50,00` into Gift card amount → Add gift card to cart → Checkout.
  **13 → 6.** Drops:
  - Drop 4: the Help link is in the nav, so the excursion still works.
  - Drop 5: the Gift cards link is in the nav, so the agent still gets there.
  - Drop 7 or 9: these fields are optional.
  - Drop 11 or 12: the mug stays, which is irrelevant.
  - Drop 2: the UK site rejects "50,00", so step 2 is **necessary**.
- **Why it's "can't reproduce":** UK support opens the UK site and types "50". Nobody thinks to say "I switched the site to
  France" (it was three seconds into the video) or "I typed a comma", because that is just how you write money in France.

---

### #3. "I removed the kettle and it came back at checkout"

- **Complaint:** "I took the kettle OUT of my basket. Twice. It keeps coming back on the order page. I nearly paid for a
  kettle I don't want. Your site is haunted."
- **Real-world analogue:** "zombie" basket items. A guest basket and a saved account basket are merged on login, and one
  delete path forgets to delete from the saved basket. That is a classic Magento, SFCC and custom-headless bug class. Two delete code
  paths behaving differently (the **Remove** button versus **quantity 0 + Update**) is the textbook way it happens.
- **Trigger (combination):** **signed in** (the account has a Smart Kettle in its saved basket "from your phone last
  week") + remove the kettle via **quantity 0 → Update** (not the Remove button) + **Checkout**.
- **Symptom the agent sees:**
  - After the update the cart says "Smart Kettle removed from your basket.", Total £60.00.
  - After Checkout, the "Review your order" page lists **Smart Kettle × 1, £35.00** and Total £95.00.
- **Server evidence:** none as a 500. This is a deliberately different evidence mode. The baseline replay reproduces it with no
  500s, so `minimise._oracle` falls back to the strict agent verdict against the baseline's observed symptom. Optional: the shop
  can log a JSON line `{"event": "saved_basket_sync", "restored": ["kettle"]}` in `/logs` (status 200) for the ticket.
  It is not used by the oracle.
- **Root cause:** setting quantity to 0 removes the line from the session basket only. The Remove button also deletes it from the
  saved account basket. Checkout re-syncs the saved basket ("pick up items added on other devices"), which resurrects it.
- **Severity:** **Normal.** The customer catches it on the review page, so no money moves, but it erodes trust and generates
  returns. A Zendesk ticket, no incident.
- **Realistic customer recording (12 steps):**
  1. Navigate to `/` (E)
  2. Scroll the product list (N)
  3. Click **Help** link, reads Returns (N)
  4. Click **Shop** link (N)
  5. Click **Add Pro Blender to cart** → cart (N)
  6. Click **Add Ceramic Mug to cart** (cart upsell) (N)
  7. Click **Sign in as demo customer (no password)** → cart; banner "Welcome back, Alex. We added 1 item from your
     saved basket: Smart Kettle." (E)
  8. Click **Remove Ceramic Mug** → "Ceramic Mug removed from your basket." (N, the *working* delete path)
  9. Type `0` into **Quantity** for Smart Kettle (E)
  10. Click **Update Smart Kettle quantity** → "Smart Kettle removed from your basket." Total £60.00 (E)
  11. Click **Delivery information** (N)
  12. Click **Checkout** → Review your order: Pro Blender £60.00 · **Smart Kettle × 1 £35.00** · Total £95.00 (E)
- **Minimal repro (5):** `/` → Sign in as demo customer → type 0 in Smart Kettle quantity → Update Smart Kettle quantity →
  Checkout. **12 → 5.**
  - Drop 3 or 4: the agent is stranded on /help or the home page, but the stranded steps (5, 6, 8) are all noise. "Sign in" is in the nav on every page.
  - Drop 5: checkout re-syncs *before* the empty-basket check, so the review page shows just the kettle, which still reproduces.
  - Drop 7: no saved basket, so no kettle. Step 7 is necessary.
- **Why it's "can't reproduce":**
  - Support tests as a guest, so there is no saved basket.
  - Or they use the Remove button, which works.
  - The customer only says "I removed it". The hidden state is an account basket from another device.
- **Built-in control:** the mug was removed with **Remove** and stayed gone, while the kettle was removed with
  **quantity 0** and came back.

---

### #4. Apostrophe in the address crashes order placement

- **Complaint:** "Checkout crashes every single time I enter my address. Tried two cards and two browsers. I need this by
  Friday!!"
- **Analogue:** the "O'Brien problem". Names and addresses with apostrophes (St John's Road, O'Connell Street, Land's End)
  break hand-built SQL, CSV or courier-label payloads. It is also a security finding.
- **Trigger:** `14 St John's Road` in **Address line 1** (a straight ASCII apostrophe).
- **Symptom:** "Place order" shows an error page with Error ID.
- **Evidence:** `POST /order` 500, `OperationalError: near "s": syntax error`, from an sqlite3 courier-label insert built with an
  f-string.
- **Root cause:** the courier-label service interpolates the address into a SQL string, so the apostrophe closes the literal.
  Anyone who can do that can also inject SQL.
- **Severity:** High.
- **Customer recording (13):** `/` → Add Smart Kettle → Add Ceramic Mug (upsell, N) → qty 0 mug (N) → Update (N) →
  Checkout → type `Siobhan Kelly` (Full name) → type `14 St John's Road` (Address line 1) → type `Flat 2` (Line 2, N) →
  type `Bath` (Town) → type `BA1 2QX` (Postcode) → type `Leave with no. 16` (Delivery instructions, N) → Place order.
- **Minimal (8):** `/`, Add kettle, Checkout, name, line 1, town, postcode, Place order. **13 → 8.** Required fields can't be
  dropped, so the shrink is weaker. The insight ("it's the apostrophe") comes from the agent's notes, not from minimise.
- **Can't-repro:** support types "1 Test Street".

### #5. Multibuy coffee pods fail at payment (1p rounding mismatch)

- **Complaint:** "Checkout fails whenever I buy the coffee pods. Bought one pack last month no problem, today I want three and it just errors."
- **Analogue:**
  - Cart and payment provider amounts disagree by a penny.
  - Per-line versus per-order rounding.
  - Python `round()` uses banker's rounding.
  - Stripe amounts are in minor units.
- **Trigger:** Coffee Pods £4.30 × (qty ≥ 2) with the automatic "15% off 2+ packs" multibuy.
- **Symptom:** error page.
- **Evidence:** `PaymentAmountMismatch: payment intent amount differs from order total, 1096 vs 1095`.
- **Root cause:** the cart rounds the 15% discount per unit, half-up (0.645 → 0.65). The payment service rounds the line total,
  half-even (1.935 → 1.94), so multibuy baskets differ by 1p and the provider rejects them.
- **Severity:** High.
- **Recording (11):** `/` → Add Pro Blender (N) → Shop (N) → Add Coffee Pods → qty `3` → Update → Help (N) → Cart → Apply
  coupon `WELCOME` (N, not recognised) → … → Checkout.
- **Minimal (5):** `/`, Add Coffee Pods, qty 3, Update, Checkout.
- **Can't-repro:** depends on product × quantity × promo.

### #6. Delivery date shows the day before (US ship-to)

- **Complaint:** "I picked Saturday 5 December for delivery and the confirmation says Friday 4 December. I'm not home Friday!"
- **Analogue:** `new Date("2026-12-05")` is UTC midnight, which displays as 4 Dec in New York. A date-only value is stored as a timestamp.
- **Trigger:** **Ship to United States** + book any delivery date.
- **Symptom:** "Delivery booked for Friday 4 December 2026" after typing 2026-12-05.
- **Evidence:** visible only (symptom oracle).
- **Root cause:** the date-only choice is stored as midnight UTC and rendered in the shopper's timezone, so it lands on the previous day everywhere west of London.
- **Severity:** Normal.
- **Recording (11 → 4):** `/`, Ship to United States, (noise: add items, Help, coupon, qty…), type date, Book delivery date.
- **Can't-repro:** London support sees the right date.

### #7. Gift card balance wiped by a smaller order

- **Complaint:** "Used my £20 gift card on a £12 order and now it says the balance is £0. Where's my £8?"
- **Analogue:** a redemption amount frozen at apply time.
- **Trigger:** apply the gift card while the basket is ≥ £20, then remove items to £12, then pay.
- **Symptom:** "Gift card used £20.00 · Remaining balance £0.00".
- **Root cause:** the redemption amount is calculated when the card is applied and never capped to the new total.
- **Severity:** High (money).
- **Minimal (6):** `/`, add, add, apply card code, qty 0, Checkout.
- **Downside:** structurally it is the same stale-after-quantity-change bug as the old Bug 1, and needs gift-card code entry UI.

### #8. "Only 2 left" → "Sorry, out of stock" after lowering quantity

- **Complaint:** "It said 2 left. I put 2 in, changed my mind to 1, then tried to add it back and it says out of stock. I only have one!"
- **Analogue:** a stock reservation not released on quantity decrease, only on full removal.
- **Trigger:** add 2 Limited Edition Mugs → qty 1 → Update → Add again.
- **Symptom:** "Sorry, only 0 left in stock" while the product page says "Only 1 left".
- **Evidence:** visible (per-sid simulated stock).
- **Severity:** Normal.
- **Minimal (5).**
- **Downside:** the step order is somewhat contrived, and the "reservation" concept takes explaining.

**Considered and rejected**:
- **"Payment failed, so I used my other card, now charged twice"** is the most common real ticket, but the symptom lives in the
  bank statement, not the page.
- **Back-button double order** depends on browser history behaviour of the cloud agent, which is too risky.
- **Promo stacking loophole** makes the merchant lose money, but no customer complains about it.

---

## 3. What the built set covers

- **Mechanical variety:**
  - order of operations / stale derived state (#1);
  - a locale value × setting combination (#2);
  - hidden account state × which UI path (#3);
  - documented policy (twin).
- **Evidence variety:** two traceback-backed 500s with stable signatures, and one symptom-only bug.
- **Severity variety:** High, High, Normal and Low (not a bug).

---

## 4. Implementation

The bugs are implemented in `src/abp/shop/app.py`, with a comment on each planted line. The gift-card amount input must
stay `type="text"`: a `type="number"` input in an en-US cloud browser silently rejects "50,00".

---

## 5. Risks and mitigations

### Agent wandering / minimise correctness
| Risk | Mitigation |
|---|---|
| Nav glue after a noise excursion becomes "necessary" in strict mode and inflates the minimal set | Recordings in §6 follow rule 1.1 (every excursion is checked step by step in §2). Strict trials may also use the shop's links or back button to reach a step's element (`build_instruction` in `src/abp/pipeline/replay.py`) |
| Customer repeats an essential step (e.g. Checkout twice), the one-round minimiser drops both, verify fails, and minimise returns the *full* list | Recording scripts stop at the first error page. Never re-click an essential button |
| Bugs interact | #1 is only armed when `delivery_method` is set, and only #1's recording sets it. #3's recording never chooses delivery: if it did, a trial that drops the blender chooses delivery on an empty basket (fee frozen at £0), the kettle resurrects at checkout, and you get an *OrderTotalMismatch* page instead of the review page. #2 is gift-card-only by the end (the mug is removed) and never chooses delivery. No recording applies a valid coupon, so old Bug 1 stays dormant |
| #3 has no 500, so the oracle is the strict agent's yes/no against the baseline symptom. Dropping "type 0" leaves the kettle in the basket, and a sloppy agent might say "kettle on review page → reproduced" | The removal message is unique ("Smart Kettle removed from your basket." versus "Cart updated."). The baseline `observed` will quote it, and `_with_symptom` feeds that into the strict prompt ("…listed again after the cart said 'Smart Kettle removed from your basket'"). Check the trial table |
| Twin: the agent marks `reproduced=true` and forgets `expected_behavior` | The non-strict prompt already says "check the site's Help page if relevant". The nudge says "eligible items", a breadcrumb to Help. `classify()` checks `expected_behavior` first |
| H agent hesitates on "Sign in" (auth/safety heuristics) | Label: **Sign in as demo customer (no password)**. A single button with no form fields |
| H agent "helps" by re-choosing delivery after the basket changes (#1), or removing the kettle again (#3) | Non-strict instruction already forbids workarounds. Watch the first run. If it happens, add "do not re-select options" to the complaint context |
| `/reset` during a minimise wipes all carts and logs for every concurrent trial | Don't. Use a fresh incognito window for recordings instead of `/reset` |
| `is_severe()` keyword heuristics could mark #3 as High if the agent writes e.g. "order… doesn't work" | Check the ticket. If needed, tweak the complaint wording; there is no shop fix |

### Vision-model extraction
| Risk | Mitigation |
|---|---|
| #1: the "Choose Standard delivery" click is subtle, and its position (before the coffee) is the whole bug | The click produces three visible changes: yellow status box, persistent "Selected: Standard delivery", and the summary line changes from "Standard (not yet chosen)" to "Delivery (Standard): £4.99". Hold 2 s. Coffee is added only after a visible pause |
| #2: the comma in `50,00` is tiny, and the VLM may "normalise" it to `50.00` (which in FR mode is rejected, so no repro) | The amount field is 1.3 rem font. Record at 125% zoom. Type slowly and pause 2 s before clicking Add. The resulting cart line "5 000,00 €" is a strong consistency hint. `steps.py` already says "copy values exactly" |
| #2: the "Ship to France" click happens at second 3 and could be missed | The nav shows "Shipping to: France (€)" on every page and all prices are in €. `steps.py` says "if the recording starts mid-flow, add the steps to reach that state", so it can infer the step even from a missed frame |
| #3: the VLM may extract "click Remove Smart Kettle" instead of qty 0 + Update, which destroys the trigger | Remove buttons are small and far right. The customer clicks *into* the quantity field, selects "1", types `0`, pauses 1.5 s, hovers on **Update Smart Kettle quantity**, then clicks. The mug's Remove is a contrasting step; cut it if the VLM confuses the two |
| Yellow status messages disappear on the next page load (values only visible briefly) | Every essential effect also has a persistent on-page indicator (Selected:, cart lines, totals, nav region). The customer pauses ≥1.5 s on each new page |
| Typed non-ASCII (accents, €) breaks cloud-browser typing | No recording types non-ASCII. Recipient "Sophie", message "Happy birthday". The € only ever appears in shop output |
| Long recordings make long replays and slow minimise | Target 12–13 extracted steps. The twin has 7 |

---

## 6. Recording scripts

`scripts/record_demos.py` records these four automatically, at 1280×720 and 100% zoom (see `demo/recordings/README.md`).
The setup below is for recording by hand.

### Global setup (all videos)
- Fresh **incognito/guest** Chrome window (new `sid`; no saved basket), **1280×800**, page zoom **125%**, bookmarks bar
  hidden, a clean URL bar showing the public shop URL. **Do not call `/reset`**; if a run is in progress elsewhere it will be wiped.
- Use an OS cursor highlighter if available. Move the mouse slowly (≈1 s per glide) and hover 0.5 s on a button before clicking.
- After every page load, hold **1.5–2 s** without moving. Before clicking a submit after typing, hold **1 s** with the
  value visible.
- Type at a human pace (≈6 chars/s). Never use autofill.
- End the recording **2 s after** the final screen (error page or review page). **Never retry**: no second Checkout.
- Target length ≈35–40 s. For a strict 30 s cut, drop the steps marked ✂.

### Video A: Bug #1 (hero)  ~38 s
Complaint: *"Your site literally says I've unlocked free delivery and then charges me £4.99 anyway. My basket is £53. And
when I try to pay it just says 'Something went wrong'. Tried three times."*

| t (s) | Action | Hold on / why |
|---|---|---|
| 0 | Home page loaded | 2 s |
| 2 | ✂ Scroll down slowly over the products, then back up | noise |
| 5 | Click **Add Smart Kettle to cart** | cart: "Spend £15.00 more…", 2 s |
| 8 | ✂ Click **Delivery information** (it expands) | noise, 1.5 s |
| 10 | Click **Choose Express delivery (£9.99)** | noise (changed mind), 1.5 s |
| 12 | Click **Choose Standard delivery (£4.99)** | **essential**: hover over "Selected: Standard delivery" and the summary line for 2 s |
| 15 | Click Coupon code, type `FREEDELIVERY`, click **Apply coupon** | noise: "Coupon not recognised", 1.5 s |
| 20 | Click **Add Ceramic Mug to cart** (Popular add-ons) | noise, 1.5 s |
| 22 | Mug quantity: select, type `0`, click **Update Ceramic Mug quantity** | noise: "Ceramic Mug removed…", 1.5 s |
| 26 | Click **Add Coffee Beans 1kg to cart** (Popular add-ons) | **essential**: hover over "🎉 unlocked free standard delivery!", then "Delivery (Standard): £4.99", then "Total: £57.99", 3 s |
| 31 | Click **Checkout** | error page: hover over **Error ID**, 3 s, end |

### Video A-twin: not a bug  ~25 s
Complaint: *"Your site says free delivery over £50. My basket was £53 and you still charged me £4.99 delivery. Rip-off."*

| t | Action | Hold |
|---|---|---|
| 0 | Home page | 2 s, let the SALE badge on Retro Toaster be visible |
| 2 | **Add Smart Kettle to cart** | 1.5 s |
| 5 | **Choose Standard delivery (£4.99)** | 1.5 s |
| 8 | **Shop** link → **Add Retro Toaster to cart** | hover over the summary: Subtotal £53.00 · Delivery £4.99 · "Spend £15.00 more on eligible items…" 3 s |
| 15 | **Checkout** → Review your order (Total £57.99) | 2 s |
| 19 | **Place order** → "Total charged £57.99" | 3 s, end |

### Video B: Bug #2  ~40 s
Complaint: *"Tried to buy a 50 euro gift card for my sister. Your basket says 5 000,00 €?!? I pressed checkout anyway
hoping it was a display glitch and got 'Something went wrong'."*

| t | Action | Hold |
|---|---|---|
| 0 | Home page (UK, £) | 1.5 s |
| 2 | Click **Ship to France (€ EUR)** | **essential** but casual: don't linger on it (that is the point), but let the € prices load for 1.5 s |
| 4 | ✂ Scroll the products slowly | noise |
| 7 | **Add Ceramic Mug to cart** | noise, 1.5 s |
| 9 | ✂ **Help** link, hover over "Gift cards: 5 € to 500 €" | noise, 2 s |
| 12 | **Gift cards** link | 1.5 s |
| 14 | Recipient name: type `Sophie` | noise |
| 17 | Gift card amount: type `50,00` | **essential**: hold 2 s with the value clearly visible |
| 21 | ✂ Message: type `Happy birthday` | noise |
| 25 | **Add gift card to cart** | hover over the line "5 000,00 €" and the Total, 3 s |
| 29 | Mug quantity: type `0` → **Update Ceramic Mug quantity** | noise, 1.5 s |
| 33 | **Checkout** | error page, Error ID visible for 3 s, end |

### Video C: Bug #3  ~40 s
Complaint: *"I took the kettle OUT of my basket. It keeps coming back on the order page. I nearly paid for a kettle I
don't want. Your site is haunted."*

| t | Action | Hold |
|---|---|---|
| 0 | Home page | 1.5 s |
| 2 | ✂ Scroll products | noise |
| 4 | ✂ **Help** link, hover over Returns | noise, 1.5 s |
| 7 | **Shop** link → **Add Pro Blender to cart** | noise, 1.5 s |
| 10 | **Add Ceramic Mug to cart** (Popular add-ons) | noise, 1.5 s |
| 12 | **Sign in as demo customer (no password)** | **essential**: hover over the banner "We added 1 item from your saved basket: Smart Kettle", 2.5 s |
| 16 | **Remove Ceramic Mug** | noise (the working delete path), 1.5 s |
| 19 | Smart Kettle quantity: click into the field, select, type `0`, pause 1.5 s, hover over **Update Smart Kettle quantity**, click | **essential**: hover over "Smart Kettle removed from your basket." and Total £60.00, 2 s |
| 26 | ✂ **Delivery information** | noise |
| 28 | **Checkout** | Review your order: hover over **Smart Kettle × 1 £35.00** and Total £95.00, 3 s, end |

### Checking a recording
1. Run the video through keyframes → steps. Diff `steps.json` against the step tables in §2: the essential steps must be present, in order,
   with exact values (`50,00`, `0`).
2. Do one full replay. Confirm the Error ID ↔ `/logs` match (#1, #2), or the quoted symptom (#3, twin).
3. Do one full minimise. Confirm the minimal set equals §2's.
