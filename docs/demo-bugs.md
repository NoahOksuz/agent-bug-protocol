# ShopCo demo bugs: design spec

Status: **implemented** (recommended set: #1, #1-twin, #2, #3) in `shop/app.py`, alongside the old Bug 1, Bug 2 and SAVE5O set.
Bench ids: `delivery_threshold`, `delivery_threshold_twin`, `giftcard_locale`, `kettle_resurrect` (`bench/scenarios.json`, `scripts/try_replay.py`).

**Deviations from the sketches below (as built):**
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
Author's goal: replace the toy bugs with ones that a support lead or an e-commerce engineer recognises from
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

**Recommended demo set:** #1 (live) + its not-a-bug twin (live, side by side), #2 (pre-recorded), #3 (pre-recorded).
Keep the existing SAVE5O not-a-bug as a spare.

The narrative thread across all three is that the **step that matters is one the customer never mentioned**:
- #1: *when* they chose delivery.
- #2: the "Ship to France" click three seconds into the video.
- #3: *how* they removed the item (quantity 0 rather than the Remove button), and that they were signed in.

---

## 1. Design rules learned from the pipeline (read before inventing more bugs)

These rules come from `pipeline/minimise.py` and `build_instruction(strict=True)` in `pipeline/replay.py`. Every bug below obeys them.

1. **One round of leave-one-out, and strict trials can't navigate.** A trial drops exactly one step, and the agent is told
   "if the element is not on the current page, skip it; do not navigate elsewhere". This has two consequences:
   - **Noise that leaves the page needs care.** For example, take "Help link" followed by "Cart link". Drop "Cart link" and the agent is stranded on
     /help, so every later step is skipped and "Cart link" gets marked *necessary*. The minimal repro then contains glue.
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

Scores are 1–5 on the brief's criteria. R = Realistic, C = can't-reproduce-in-real-life, D = deterministic and agent-reachable,
E = visible symptom + server evidence, S = shortest-repro story, Dr = demo drama, Sev = severity.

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
- **Demo drama:**
  - The shop's own upsell ("spend £15 more…") is what triggers the bug, and the audience laughs.
  - The agent's note fits on one line: "delivery fee was priced when Standard was chosen (£35 basket) and never re-priced
    after the coffee took it over £50."
  - The minimise visual ("13 → 5") highlights that the *position* of "Choose Standard delivery" is the trigger.
  - **Twin below:** same complaint, same £53, opposite verdict.
- **Scores:** R5 · C5 · D5 · E5 · S5 · Dr5 · Sev High. **Total 30/30**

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
- **Why it's brilliant on stage:** two customers send the same sentence about the same £53 basket. The agent says "bug, here's the
  incident" to one and "working as documented, here's the policy" to the other. This directly answers a Zendesk judge's
  fear that an AI "just says bug to everything".

---

### #2. A €50,00 gift card shows up as 5 000,00 €, and checkout crashes

- **Complaint:** "Tried to buy a 50 euro gift card for my sister. Your basket says 5 000,00 €?!? I pressed checkout anyway
  hoping it was a display glitch and got 'Something went wrong'. Is my card being charged 5000??"
- **Real-world analogue:** decimal-comma locales (FR/DE/ES/IT/NL/PL…). Typical code is
  `float(s.replace(",", ""))` written for "1,000.00", or JS `parseFloat("12,50") === 12`, and the input is
  validated by one parser but priced by another. Every EU-facing team has shipped this. H Company (Paris) and Cognee (Berlin) judges will
  have personally seen "1.234,50".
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
- **Demo drama:**
  - The leave-one-out tile for **step 2 "Ship to France" turns red (necessary)**, the step everyone (and every human
    triager) would have dismissed as noise.
  - The agent's one-liner: "the validator reads 50,00 as 50 € but the cart parser strips the comma → 5000 €".
  - It plays very well to the European judges.
- **Scores:** R5 · C5 · D4 (comma must survive vision extraction, see §5) · E5 · S5 · Dr5 · Sev High. **Total 29/30**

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
- **Demo drama:**
  - The recording contains its own control experiment: the mug was removed with **Remove** and stayed gone, while the
    kettle was removed with **quantity 0** and came back.
  - The agent's note: "only the qty-0 path leaves the item in the saved basket; checkout re-syncs it".
  - It shows the system handles a no-crash bug and assigns *normal* severity rather than paging anyone.
- **Scores:** R5 · C5 · D4 (symptom oracle is an LLM judgement; qty-0 vs Remove must survive vision) · E3 · S5 · Dr4 · Sev Normal. **Total 26/30**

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
- **Drama:** a security angle (AWS and Incident.io judges like it). Leave-one-out can show the optional fields are irrelevant.
- **Scores:** R5 · C5 · D5 · E5 · S3 · Dr4 · High. **27/30.** *Best swap-in for #2 if you want a pure crash bug.*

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
- **Drama:** engineers nod, but a penny is hard to make dramatic in 20 s on stage.
- **Scores:** R4 · C4 · D5 · E5 · S3 · Dr3 · High. **24/30**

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
- **Drama:** it is great, but it overlaps with #2's "region switch was the hidden step", so pick one of the two for the pitch.
- **Scores:** R4 · C5 · D5 · E3 · S5 · Dr4 · Normal. **26/30.** *Swap-in for #3 if the symptom oracle proves flaky.*

### #7. Gift card balance wiped by a smaller order

- **Complaint:** "Used my £20 gift card on a £12 order and now it says the balance is £0. Where's my £8?"
- **Analogue:** a redemption amount frozen at apply time.
- **Trigger:** apply the gift card while the basket is ≥ £20, then remove items to £12, then pay.
- **Symptom:** "Gift card used £20.00 · Remaining balance £0.00".
- **Root cause:** the redemption amount is calculated when the card is applied and never capped to the new total.
- **Severity:** High (money).
- **Minimal (6):** `/`, add, add, apply card code, qty 0, Checkout.
- **Downside:** structurally it is the same stale-after-quantity-change bug as the old Bug 1, and needs gift-card code entry UI.
- **Scores:** R5 · C4 · D4 · E3 · S3 · Dr3 · High. **22/30**

### #8. "Only 2 left" → "Sorry, out of stock" after lowering quantity

- **Complaint:** "It said 2 left. I put 2 in, changed my mind to 1, then tried to add it back and it says out of stock. I only have one!"
- **Analogue:** a stock reservation not released on quantity decrease, only on full removal.
- **Trigger:** add 2 Limited Edition Mugs → qty 1 → Update → Add again.
- **Symptom:** "Sorry, only 0 left in stock" while the product page says "Only 1 left".
- **Evidence:** visible (per-sid simulated stock).
- **Severity:** Normal.
- **Minimal (5).**
- **Downside:** the step order is somewhat contrived, and the "reservation" concept takes explaining.
- **Scores:** R4 · C4 · D4 · E3 · S3 · Dr3 · Normal. **21/30**

**Considered and rejected**:
- **"Payment failed, so I used my other card, now charged twice"** is the most common real ticket, but the symptom lives in the
  bank statement, not the page.
- **Back-button double order** depends on browser history behaviour of the cloud agent, which is too risky.
- **Promo stacking loophole** makes the merchant lose money, but no customer complains about it.

---

## 3. Recommended final demo set (≈3 min pitch)

| Slot | What | Mode | Why |
|---|---|---|---|
| 0:00–0:20 | Hook: "the most expensive sentence in support…" | — | |
| 0:20 | Submit **#1 bug** and **#1-twin** at once, same complaint text | **LIVE, 2 H sessions side by side** (free plan allows 3) | The money shot: the same sentence gets opposite verdicts. Both runs fit in ~70–90 s while you narrate keyframes → steps |
| ~1:30 | Results: #1 shows the Error ID matched to the `/logs` traceback; twin shows "not a bug" and quotes /help | live | Proves evidence, not vibes |
| 1:45 | #1 minimise **13 → 5** | **pre-recorded** (≈5–6 min real time) | The highlighted step is "Choose Standard delivery *before* adding coffee" |
| 2:05 | #2 reel: 5 000,00 €, minimise **13 → 6**, "Ship to France" tile goes red | pre-recorded | "The step the customer never mentioned", for the EU judges |
| 2:25 | #3 reel: kettle resurrects, **12 → 5**, severity *normal*, Zendesk ticket only | pre-recorded | Shows a non-crash bug, a severity judgement and no false incident |
| 2:40 | Zendesk ticket + Incident.io incident for #1 + voiced customer reply | pre-rendered | Close the loop |

Why this set:
- **Mechanical variety:**
  - order of operations / stale derived state (#1);
  - a locale value × setting combination (#2);
  - hidden account state × which UI path (#3);
  - documented policy (twin).
- **Evidence variety:** two traceback-backed 500s with stable signatures, and one symptom-only bug.
- **Severity variety:** High, High, Normal and Low (not a bug).
- **Shared-sentence drama:** the twin pairs with the live hero, so the not-a-bug moment needs no extra explanation.
- **Live risk is lowest for #1**: plain buttons only, no typed values except a noise coupon. The two typed-value-sensitive bugs (#2's
  comma, #3's qty 0) are pre-recorded, so a vision slip can be re-run offline.
- Fallback: if the live sessions stall, cut to the pre-recorded #1 and twin runs (record them the night before).

---

## 4. Implementation sketches against `shop/app.py`

Nothing below is applied. It is written to drop into the current single-file FastAPI structure.
**Keep the old Bug 1 code path and SAVE50 / SAVE5O untouched**: `tests/` and `pipeline/replay.py` mock mode reference them.
Retire the old Bug 2 *form* from the cart page (see §4.8) so the cart isn't cluttered with two "delivery" sections.

### 4.1 Catalogue, constants and state

```python
PRODUCTS = {
    "blender": ("Pro Blender", 60.00),
    "kettle":  ("Smart Kettle", 35.00),
    "mug":     ("Ceramic Mug", 8.00),
    "beans":   ("Coffee Beans 1kg", 18.00),      # NEW: #1 upsell that crosses £50
    "toaster": ("Retro Toaster", 18.00),         # NEW: #1-twin, on sale
}
SALE = {"toaster": 30.00}                        # pid -> was-price. Sale items don't count toward free delivery
UPSELL = ["beans", "mug"]                        # "Popular add-ons" on the cart page (never sale items)
FREE_DELIVERY_OVER = 50.00
DELIVERY = {"standard": ("Standard delivery", 4.99), "express": ("Express delivery", 9.99)}
REGIONS = {"GB": ("United Kingdom", "£", 1.00), "FR": ("France", "€", 1.20)}   # display FX, base prices in GBP
GIFT_MIN, GIFT_MAX = 5, 500                      # in the shopper's currency
ACCOUNTS: dict[str, dict] = {}                   # sid -> {"name": "Alex", "saved": {pid: qty}}; per browser
SAVED_SEED = {"kettle": 1}                       # "Alex added a Smart Kettle on their phone last week"

class OrderTotalMismatch(Exception): ...         # #1 surfaces
class GiftCardIssueError(Exception): ...         # #2 surfaces


def cart_for(request: Request) -> tuple[str, dict]:
    sid = request.cookies.get("sid") or uuid.uuid4().hex
    cart = CARTS.setdefault(sid, {"items": {}, "discount": 0.0, "coupon": None,
                                  "delivery": None, "return_by": None, "msg": "",
                                  # NEW
                                  "region": "GB", "delivery_method": None, "delivery_fee": None,
                                  "gift_cards": [], "account": None})
    return sid, cart
```

`/reset` must also `ACCOUNTS.clear()`.

### 4.2 Money, subtotal and pricing helpers

```python
def money(cart: dict, gbp: float) -> str:
    _, sym, fx = REGIONS[cart["region"]]
    v = gbp * fx
    if sym == "£":
        return f"£{v:,.2f}"
    return f"{v:,.2f}".replace(",", " ").replace(".", ",") + " €"     # 5 000,00 €  (plain space: agent/VLM-safe)

def local_money(cart: dict, amount_local: float) -> str:             # for limits typed in local currency
    return money(cart, amount_local / REGIONS[cart["region"]][2])

def subtotal(cart: dict) -> float:                                    # REPLACES the old one (adds gift cards)
    return (sum(PRODUCTS[p][1] * q for p, q in cart["items"].items())
            + sum(g["gbp"] for g in cart["gift_cards"]))

def eligible_subtotal(cart: dict) -> float:                           # what counts toward free delivery
    return sum(PRODUCTS[p][1] * q for p, q in cart["items"].items() if p not in SALE)

def live_delivery_fee(cart: dict, method: str) -> float:
    if not cart["items"]:
        return 0.0                                  # e-gift-card-only orders are emailed: no delivery
    if method == "standard" and eligible_subtotal(cart) >= FREE_DELIVERY_OVER:
        return 0.0
    return DELIVERY[method][1]

def basket_total(cart: dict) -> float:              # what the cart shows and what we'd charge
    fee = cart["delivery_fee"] if cart["delivery_method"] else live_delivery_fee(cart, "standard")
    return subtotal(cart) - cart["discount"] + fee

def repriced_total(cart: dict) -> float:            # the "order service": prices from scratch
    return subtotal(cart) - cart["discount"] + live_delivery_fee(cart, cart["delivery_method"] or "standard")
```

Note the old Bug 1 still works unchanged. 3 blenders + SAVE50 + qty 1 gives `60 - 90 + 0 = -30`, the same
`ValueError: payment amount must be positive, got -30.00`, because standard delivery on £60 eligible spend is free.

### 4.3 Bug #1: delivery method (planted)

```python
@app.post("/cart/delivery-method")
def delivery_method(request: Request, method: str = Form(...)):
    sid, cart = cart_for(request)
    if method not in DELIVERY:
        method = "standard"
    cart["delivery_method"] = method
    # BUG #1: the fee is priced once, here, and stored. Adding or removing items later never re-prices it.
    cart["delivery_fee"] = live_delivery_fee(cart, method)
    cart["msg"] = f"{DELIVERY[method][0]} selected."
    return with_cookie(RedirectResponse("/cart", 303), sid)
```

The fix (for the ticket's "suggested fix"): drop `delivery_fee` and always use `live_delivery_fee(cart, method)`.

### 4.4 Bug #2: region and gift cards (planted)

```python
@app.post("/region")
def region(request: Request, region: str = Form(...)):
    sid, cart = cart_for(request)
    cart["region"] = region if region in REGIONS else "GB"
    name, sym, _ = REGIONS[cart["region"]]
    cart["msg"] = f"Now shipping to {name}. Prices shown in {sym}."
    return with_cookie(RedirectResponse("/", 303), sid)

def parse_amount(raw: str, region: str) -> float:          # new i18n helper, used by the validator (correct)
    s = raw.strip().replace("£", "").replace("€", "").replace(" ", "").replace(" ", "")
    s = s.replace(".", "").replace(",", ".") if region == "FR" else s.replace(",", "")
    return float(s)

def legacy_price_from_input(raw: str) -> float:            # pre-i18n helper, still used by the cart line builder
    # BUG #2: assumes en-GB, so every comma is a thousands separator: "50,00" -> 5000.0
    return float(raw.strip().replace("£", "").replace("€", "").replace(" ", "").replace(",", ""))

@app.get("/gift-card", response_class=HTMLResponse)
def gift_card_page(request: Request):
    sid, cart = cart_for(request)
    lo, hi = local_money(cart, GIFT_MIN), local_money(cart, GIFT_MAX)
    body = f"""<h1>Gift cards</h1>{flash(cart)}<p>Choose any amount from {lo} to {hi}. Sent by email.</p>
<form method="post" action="/gift-card">
 <p><label>Recipient name (optional) <input name="recipient"></label></p>
 <p><label>Gift card amount <input name="amount" type="text" inputmode="decimal" style="font-size:1.3rem;width:8rem"></label></p>
 <p><label>Message (optional) <input name="message"></label></p>
 <button>Add gift card to cart</button></form>"""
    return with_cookie(HTMLResponse(page("Gift cards", body, cart)), sid)

@app.post("/gift-card")
def add_gift_card(request: Request, amount: str = Form(""), recipient: str = Form(""), message: str = Form("")):
    sid, cart = cart_for(request)
    try:
        ok = GIFT_MIN <= parse_amount(amount, cart["region"]) <= GIFT_MAX
    except ValueError:
        ok = False
    if not ok:
        cart["msg"] = (f"Please enter an amount between {local_money(cart, GIFT_MIN)} "
                       f"and {local_money(cart, GIFT_MAX)}.")
        return with_cookie(RedirectResponse("/gift-card", 303), sid)
    local = legacy_price_from_input(amount)                 # BUG #2 (should be the parse_amount value)
    fx = REGIONS[cart["region"]][2]
    cart["gift_cards"].append({"to": recipient.strip() or "you", "local": local,
                               "currency": "EUR" if cart["region"] == "FR" else "GBP", "gbp": local / fx})
    cart["msg"] = "Gift card added to cart."
    return with_cookie(RedirectResponse("/cart", 303), sid)
```

**Important:** the amount input must be `type="text"`. A `type="number"` input in an en-US cloud browser silently rejects "50,00".

### 4.5 Bug #3: sign-in, saved basket and the two delete paths (planted)

```python
@app.post("/signin")
def signin(request: Request):
    sid, cart = cart_for(request)
    acct = ACCOUNTS.setdefault(sid, {"name": "Alex", "saved": dict(SAVED_SEED)})   # per-browser seed
    cart["account"] = "alex"
    restored = [p for p in acct["saved"] if p not in cart["items"]]
    for p, q in acct["saved"].items():
        cart["items"].setdefault(p, q)
    for p, q in cart["items"].items():          # guest items are now saved to the account too
        acct["saved"].setdefault(p, q)
    names = ", ".join(PRODUCTS[p][0] for p in restored)
    cart["msg"] = (f"Welcome back, Alex. We added {len(restored)} item from your saved basket: {names}."
                   if restored else "Welcome back, Alex.")
    return with_cookie(RedirectResponse("/cart", 303), sid)

@app.post("/signout")
def signout(request: Request):
    sid, cart = cart_for(request)
    cart["account"] = None
    cart["msg"] = "Signed out."
    return with_cookie(RedirectResponse("/", 303), sid)

def account(sid: str, cart: dict) -> dict | None:
    return ACCOUNTS.get(sid) if cart["account"] else None

@app.post("/cart/remove")                       # the Remove button: correct, deletes in both places
def remove(request: Request, pid: str = Form(...)):
    sid, cart = cart_for(request)
    cart["items"].pop(pid, None)
    if (acct := account(sid, cart)):
        acct["saved"].pop(pid, None)
    cart["msg"] = f"{PRODUCTS[pid][0]} removed from your basket."
    return with_cookie(RedirectResponse("/cart", 303), sid)

@app.post("/cart/update")                       # CHANGED (keeps old Bug 1 semantics: discount still not recalculated)
def update(request: Request, pid: str = Form(...), qty: int = Form(...)):
    sid, cart = cart_for(request)
    acct = account(sid, cart)
    if qty <= 0:
        cart["items"].pop(pid, None)
        # BUG #3: forgets acct["saved"]; the Remove button handles both
        cart["msg"] = f"{PRODUCTS[pid][0]} removed from your basket."
    else:
        cart["items"][pid] = qty
        if acct:
            acct["saved"][pid] = qty
        cart["msg"] = "Cart updated."
    return with_cookie(RedirectResponse("/cart", 303), sid)
```

The distinct "removed from your basket" message (versus "Cart updated.") is deliberate. In strict minimise trials, it lets the
agent tell whether a removal actually happened before the kettle came back (see §5, oracle risk).

### 4.6 Checkout → review → place order (where #1 and #2 surface, and #3 resurrects)

```python
@app.post("/checkout", response_class=HTMLResponse)
def checkout(request: Request):
    sid, cart = cart_for(request)
    if (acct := account(sid, cart)):
        # "pick up items added on other devices" -- runs BEFORE the empty check (realistic, and keeps #3's minimal small)
        for p, q in acct["saved"].items():
            cart["items"].setdefault(p, q)          # BUG #3 surfaces: a qty-0-removed line is still in saved
    if not cart["items"] and not cart["gift_cards"]:
        cart["msg"] = "Your cart is empty."
        return with_cookie(RedirectResponse("/cart", 303), sid)
    for g in cart["gift_cards"]:                    # gift-card issuer pre-check
        if not GIFT_MIN <= g["local"] <= GIFT_MAX:
            raise GiftCardIssueError(f"gift card amount outside allowed range, got {g['local']:.2f} {g['currency']}")  # BUG #2
    total = basket_total(cart)
    if total < 0:
        raise ValueError(f"payment amount must be positive, got {total:.2f}")          # old BUG 1, unchanged
    repriced = repriced_total(cart)
    if abs(total - repriced) > 0.005:
        raise OrderTotalMismatch(f"basket total does not match repriced order, "
                                 f"basket {total:.2f} vs repriced {repriced:.2f}")      # BUG #1
    body = f"<h1>Review your order</h1>{summary_table(cart)}" \
           f"<p class='total'>Total: {money(cart, total)}</p>" \
           f"<form method='post' action='/order'><button>Place order</button></form>" \
           f"<p><a href='/cart'>Back to cart</a></p>"
    return with_cookie(HTMLResponse(page("Review your order", body, cart)), sid)

@app.post("/order", response_class=HTMLResponse)
def place_order(request: Request):
    sid, cart = cart_for(request)
    total = basket_total(cart)
    order = uuid.uuid4().hex[:6].upper()
    lines = summary_table(cart)
    CARTS.pop(sid, None)
    if (acct := ACCOUNTS.get(sid)):
        acct["saved"].clear()
    return HTMLResponse(page("Order placed", f"<h1>Thanks!</h1><p>Order <b>{order}</b> placed.</p>{lines}"
                                             f"<p>Total charged: {money(cart, total)}</p>"))
```

**Behaviour change to flag to the pipeline owner:** a successful Checkout now lands on "Review your order", and only
"Place order" produces "Order placed". Old Bug 1 still 500s at `POST /checkout`. `REPLAY_MOCK` in `pipeline/replay.py`
maps step text to routes by keyword, so it needs entries for these targets:
- `/cart/delivery-method`, `/region`, `/gift-card`, `/signin`, `/cart/remove`, `/order`;
- "Add Coffee Beans" / "Add Retro Toaster" (handled by `_pid_in` if it matches product names).

### 4.7 Pages: nav, home, cart and help

**Nav** (`page(title, body, cart=None)`):
- Links: Shop · Cart · Gift cards · Help.
- On the right: "Shipping to: United Kingdom (£)", plus an inline form button **Sign in as demo customer (no password)**,
  or "Signed in as Alex" + **Sign out**.
- The middleware error page calls `page()` without a cart. Render the nav without the account widget there, not a misleading "Sign in".
- Widen the layout to `max-width: 980px`.

**Home** additions:
- `flash(cart)`, the same yellow `role=status` box as the cart. Today the home page drops messages.
- A "Ship to:" bar with two buttons: **Ship to United Kingdom (£ GBP)** and **Ship to France (€ EUR)**, as
  `<form method=post action=/region><button name=region value=FR>…`.
- Prices go through `money(cart, …)`.
- The toaster row shows `<b>SALE</b> £18.00 <s>£30.00</s>`.
- Buttons keep the existing label pattern `Add {name} to cart`.

**Cart** layout. Two columns, so the totals are always visible above the fold at 1280×800, which helps keyframes and the agent:

- **Left column:**
  - **Items table:** Item · Price · Quantity (the existing number input + **Update {name} quantity**) · a small, right-aligned
    **Remove {name}** button. Style it as a link-button far from Update, so the VLM doesn't conflate the two.
  - Gift card rows: "ShopCo Gift Card for {to}", `money()` and a **Remove gift card** button.
  - **Popular add-ons:** for each pid in `UPSELL`, a `POST /cart/add` form with the *same label as the home page*:
    **Add Coffee Beans 1kg to cart**, **Add Ceramic Mug to cart**.
  - **Coupon:** unchanged.
  - **Delivery method** section:
    - Two buttons: **Choose Standard delivery (£4.99)** and **Choose Express delivery (£9.99)**, priced via `money()`.
    - A persistent line "Selected: Standard delivery" once chosen. This is visual loudness for the keyframe extractor.
    - `<details><summary>Delivery information</summary>Free standard delivery on orders over £50. See Help for what
      counts towards it.</details>`. Keep the full rule on /help only, so the twin's agent has to read Help.
- **Right column, "Order summary":**
  - Subtotal.
  - Discount (only if a coupon is applied).
  - **Delivery line:**
    - If no method is chosen: "Delivery: Standard (not yet chosen) {live fee}".
    - If chosen: "Delivery (Standard): {frozen fee}". This is the bug line.
  - **Nudge** (only when there are physical items), computed *live* from `eligible_subtotal`. This makes the contradiction visible:
    - ≥ £50: "🎉 You've unlocked free standard delivery!"
    - otherwise: "Spend £15.00 more on eligible items for free standard delivery."
  - **Total**, `basket_total`.
  - **Checkout** button.

**Help** (`/help`). Keep the existing Promo codes section verbatim and add:

```html
<h3>Delivery</h3>
<p>Standard delivery £4.99, <b>free on orders over £50</b>. Express delivery £9.99.</p>
<p><b>Sale items and gift cards don't count towards the £50 free-delivery threshold.</b></p>
<h3>Gift cards</h3>
<p>Any amount from £5 to £500 (5 € to 500 € when shipping to France). E-gift cards are emailed, so there is no delivery charge.</p>
<h3>Your account</h3>
<p>When you're signed in, your basket is saved to your account and synced across your devices.</p>
<h3>Returns</h3>
<p>You can return items within one month of delivery.</p>
```

### 4.8 Legacy Bug 2 (delivery date)

There are now two "delivery" concepts on one page, which invites VLM confusion ("Book delivery" versus "Choose Standard delivery").
Take the date form off the cart page (keep the `/cart/delivery` route for old tests and recordings). If you want it in the UI, move it behind
`SHOP_LEGACY_BUGS=1` and relabel it **Preferred delivery date** / **Book delivery date**.

---

## 5. Risks and mitigations

### Agent wandering / minimise correctness
| Risk | Mitigation |
|---|---|
| Nav glue after a noise excursion becomes "necessary" in strict mode and inflates the minimal set | Recordings in §6 follow rule 1.1 (every excursion is checked step by step in §2). Optional pipeline idea (not ours to apply): let strict trials use the top nav (Shop/Cart/Gift cards/Help) to reach a step's element. Nav is semantically free and can't "complete" a dropped action |
| Customer repeats an essential step (e.g. Checkout twice), the one-round minimiser drops both, verify fails, and minimise returns the *full* list | Recording scripts stop at the first error page. Never re-click an essential button |
| Bugs interact | #1 is only armed when `delivery_method` is set, and only #1's recording sets it. #3's recording never chooses delivery: if it did, a trial that drops the blender chooses delivery on an empty basket (fee frozen at £0), the kettle resurrects at checkout, and you get an *OrderTotalMismatch* page instead of the review page. #2 is gift-card-only by the end (the mug is removed) and never chooses delivery. No recording applies a valid coupon, so old Bug 1 stays dormant |
| #3 has no 500, so the oracle is the strict agent's yes/no against the baseline symptom. Dropping "type 0" leaves the kettle in the basket, and a sloppy agent might say "kettle on review page → reproduced" | The removal message is unique ("Smart Kettle removed from your basket." versus "Cart updated."). The baseline `observed` will quote it, and `_with_symptom` feeds that into the strict prompt ("…listed again after the cart said 'Smart Kettle removed from your basket'"). Pre-record #3 and eyeball the trial table. Fallback: swap in #6 or #4 |
| Twin: the agent marks `reproduced=true` and forgets `expected_behavior` | The non-strict prompt already says "check the site's Help page if relevant". The nudge says "eligible items", a breadcrumb to Help. `classify()` checks `expected_behavior` first |
| H agent hesitates on "Sign in" (auth/safety heuristics) | Label: **Sign in as demo customer (no password)**. A single button with no form fields |
| H agent "helps" by re-choosing delivery after the basket changes (#1), or removing the kettle again (#3) | Non-strict instruction already forbids workarounds. Watch the first rehearsal run. If it happens, add "do not re-select options" to the complaint context |
| `/reset` during a minimise wipes all carts and logs for every concurrent trial | Don't. Use a fresh incognito window for recordings instead of `/reset` |
| Session quota: live bug + twin = 2 of 3 free slots | Don't start a minimise during the live segment (it grabs up to 3 slots and queues) |
| `is_severe()` keyword heuristics could mark #3 as High if the agent writes e.g. "order… doesn't work" | Check the pre-recorded ticket. If needed, tweak the complaint wording; there is no shop fix |

### Vision-model extraction
| Risk | Mitigation |
|---|---|
| #1: the "Choose Standard delivery" click is subtle, and its position (before the coffee) is the whole bug | The click produces three visible changes: yellow status box, persistent "Selected: Standard delivery", and the summary line changes from "Standard (not yet chosen)" to "Delivery (Standard): £4.99". Hold 2 s. Coffee is added only after a visible pause |
| #2: the comma in `50,00` is tiny, and the VLM may "normalise" it to `50.00` (which in FR mode is rejected, so no repro) | The amount field is 1.3 rem font. Record at 125% zoom. Type slowly and pause 2 s before clicking Add. The resulting cart line "5 000,00 €" is a strong consistency hint. `steps.py` already says "copy values exactly" |
| #2: the "Ship to France" click happens at second 3 and could be missed | The nav shows "Shipping to: France (€)" on every page and all prices are in €. `steps.py` says "if the recording starts mid-flow, add the steps to reach that state", so it can infer the step even from a missed frame |
| #3: the VLM may extract "click Remove Smart Kettle" instead of qty 0 + Update, which destroys the trigger | Remove buttons are small and far right. The customer clicks *into* the quantity field, selects "1", types `0`, pauses 1.5 s, hovers on **Update Smart Kettle quantity**, then clicks. The mug's Remove is a contrasting step; cut it if the VLM confuses the two in rehearsal |
| Yellow status messages disappear on the next page load (values only visible briefly) | Every essential effect also has a persistent on-page indicator (Selected:, cart lines, totals, nav region). The customer pauses ≥1.5 s on each new page |
| Typed non-ASCII (accents, €) breaks cloud-browser typing | No recording types non-ASCII. Recipient "Sophie", message "Happy birthday". The € only ever appears in shop output |
| Long recordings make long replays and slow minimise | Target 12–13 extracted steps. The live twin has 7 |

---

## 6. Recording scripts

### Global setup (all videos)
- Fresh **incognito/guest** Chrome window (new `sid`; no saved basket), **1280×800**, page zoom **125%**, bookmarks bar
  hidden, a clean URL bar showing the public shop URL. **Do not call `/reset`**; if a run is in progress elsewhere it will be wiped.
- Use an OS cursor highlighter if available. Move the mouse slowly (≈1 s per glide) and hover 0.5 s on a button before clicking.
- After every page load, hold **1.5–2 s** without moving. Before clicking a submit after typing, hold **1 s** with the
  value visible.
- Type at a human pace (≈6 chars/s). Never use autofill.
- End the recording **2 s after** the final screen (error page or review page). **Never retry**: no second Checkout.
- Target length ≈35–40 s. For a strict 30 s cut, drop the steps marked ✂.

### Video A: Bug #1 (hero, live)  ~38 s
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

### Video A-twin: not a bug (live)  ~25 s
Complaint: *"Your site says free delivery over £50. My basket was £53 and you still charged me £4.99 delivery. Rip-off."*

| t | Action | Hold |
|---|---|---|
| 0 | Home page | 2 s, let the SALE badge on Retro Toaster be visible |
| 2 | **Add Smart Kettle to cart** | 1.5 s |
| 5 | **Choose Standard delivery (£4.99)** | 1.5 s |
| 8 | **Shop** link → **Add Retro Toaster to cart** | hover over the summary: Subtotal £53.00 · Delivery £4.99 · "Spend £15.00 more on eligible items…" 3 s |
| 15 | **Checkout** → Review your order (Total £57.99) | 2 s |
| 19 | **Place order** → "Total charged £57.99" | 3 s, end |

### Video B: Bug #2 (pre-recorded)  ~40 s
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

### Video C: Bug #3 (pre-recorded)  ~40 s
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

### Rehearsal checklist (per video, before demo day)
1. Run the video through keyframes → steps. Diff `steps.json` against the step tables in §2: the essential steps must be present, in order,
   with exact values (`50,00`, `0`).
2. Do one full replay. Confirm the Error ID ↔ `/logs` match (#1, #2), or the quoted symptom (#3, twin).
3. Do one full minimise. Confirm the minimal set equals §2's, then save the job dir as the pre-recorded run.
4. Do a live dry run of A + A-twin side by side at the venue's network, twice.
