# Bug scripts: how to trigger each ShopCo bug and report it to ABP

For each bug: **clicks** to reproduce it by hand (the shortest path), the **complaint** to paste, upload with or say on the hotline, and **what ABP should show**.

**Shop:** `http://localhost:8001` (start it with `uv run abp shop`, and the dashboard with `uv run abp serve`). The H agents reach it through the tunnel URL in `.env` (`SHOP_URL`).

**Integrations:** tickets, incidents, voice replies and known-issue matches depend on what you configured (see `.env.example`).

**Never** call `/reset` while a replay is running.

| # | Bug | Kind | Best intake | Evidence ABP shows |
|---|---|---|---|---|
| 1 | Free delivery unlocked but still charged (hero) | bug | recording (`demo/recordings/delivery_threshold.mp4`) | `OrderTotalMismatch` 500 + Error ID, 13 → 5 |
| 2 | Same complaint, sale item (twin) | **not a bug** | recording (`delivery_threshold_twin.mp4`) | Help rule quoted |
| 3 | Bank took £44.99, site said £39.99 | bug | **hotline** | `ChargeAmountMismatch`, **server log only** |
| 4 | Searched "mug", got a £60 blender | bug | description or recording | "Pro Blender £60.00" in the cart, 12 → 5 |
| 5 | €50 gift card becomes 5 000,00 € | bug | recording (`giftcard_locale.mp4`) | `GiftCardIssueError` 500 + Error ID |
| 6 | Removed kettle comes back | bug | recording (`kettle_resurrect.mp4`) | kettle on the review page, 12 → 5 |
| 7 | SAVE50, then lower the quantity → crash | bug | description | `ValueError: payment amount must be positive` |
| 8 | Delivery date 30 December → error | bug | description | `ValueError: month must be in…` |
| 9 | "SAVE50 doesn't work" (typed SAVE5O) | **not a bug** | description | typo spotted, codes are case-sensitive |

---

## 1. Hero: "I unlocked free delivery but you still charged £4.99" (`delivery_threshold`)
**Clicks:**
1. Home.
2. **Add Smart Kettle to cart**.
3. **Choose Standard delivery (£4.99)**.
4. **Add Coffee Beans 1kg to cart**. The banner says free delivery unlocked, but the cart still shows £4.99.
5. **Checkout**. "Something went wrong" + Error ID.

**Order matters:** Standard delivery must be chosen **before** the basket passes £50. Chosen after, delivery is correctly free and ABP says "not reproduced".

**Complaint:**
> Your site literally says I've unlocked free delivery and then charges me £4.99 anyway. My basket is £53. And when I try to pay it just says 'Something went wrong'. Tried three times. Sort it out.

**ABP should show:**
- **Reproduced**, with `OrderTotalMismatch: basket total does not match repriced order` on `/checkout`, Error ID matched.
- On a repeat report: **Known issue** (known-bug memory), added to the existing Zendesk ticket.
- Voice reply.
- Shortest repro 13 → 5 (when the recording is used).

**Optional fix loop** (experimental, needs `FIX_REPO`, see `.env.example`):
1. **Propose fix → GitHub PR** (Holo4 writes it, H verifies it).
2. Merge on GitHub.
3. `scripts/shop-restart.sh` (restarts the shop from `NoahOksuz/shopco-demo` main; that URL is hard-coded).
4. **Re-check on live shop** → ✅ Bug gone.

## 2. Twin: same complaint, but it's documented behaviour (`delivery_threshold_twin`)
**Clicks:**
1. Home.
2. **Add Smart Kettle to cart**.
3. **Choose Standard delivery (£4.99)**.
4. **Shop**.
5. **Add Retro Toaster to cart** (it has a **SALE** badge).
6. **Checkout**, then **Place order**. Delivery is still £4.99.

**Complaint:**
> Your site says free delivery over £50. My basket was £53 and you still charged me £4.99 delivery. Rip-off.

**ABP should show:** **Not a bug**. It quotes the Help rule ("Sale items and gift cards don't count towards the £50 free-delivery threshold"). The ticket is low severity and logged for the record; no incident.

## 3. "My bank took £44.99 but your site said £39.99" (`charge_mismatch`): use the hotline
**Clicks:**
1. Home.
2. **Add Smart Kettle to cart**.
3. **Choose Express delivery (£9.99)**.
4. **Checkout**.
5. **Back to cart**.
6. **Choose Standard delivery (£4.99)**.
7. **Checkout**.
8. **Place order**.

The confirmation says "Total charged: £39.99". **Nothing on screen is wrong.**

**Say (hotline):**
> I ordered a Smart Kettle. Your site said thirty-nine ninety-nine, but my banking app shows you took forty-four ninety-nine. I chose Express delivery, pressed Checkout, went back to cart, switched to Standard, pressed Checkout again and placed the order.

**ABP should show:**
- **Reproduced from the server log**: `POST /webhooks/payment` → `ChargeAmountMismatch: captured amount differs from order total, captured 44.99 vs order 39.99`, with Error ID.
- High severity: a new Zendesk ticket and an Incident.io incident.

**Tip:** keep the words **"bank"** and **"charged"**. They tell the agent to check the log, and they stop Cognee matching this to the hero.

## 4. "I searched 'mug' and got a £60 blender" (`search_wrong_item`)
**Clicks:**
1. Home.
2. Type `mug` in **Search products**.
3. Click the **Search** button. Enter does nothing, on purpose.
4. **Add Ceramic Mug to cart**. You get "Added Pro Blender to cart", and the cart says Pro Blender £60.00.
5. **Checkout**.

**Complaint:**
> I searched 'mug', clicked Add to cart on the Ceramic Mug, and my basket has a PRO BLENDER in it. Sixty quid! I nearly paid for it. When I add things without searching it's fine?!

**ABP should show:** **Reproduced**, quoting "Pro Blender £60.00". There's no 500: the evidence is on screen. Shortest repro 12 → 5.

## 5. "€50 gift card shows 5 000,00 €" (`giftcard_locale`)
**Clicks:**
1. Home.
2. **Ship to France (€ EUR)**.
3. **Gift cards**.
4. Type `50,00` in **Gift card amount** (comma decimal).
5. **Add gift card to cart**. The basket shows 5 000,00 €.
6. **Checkout**. "Something went wrong" + Error ID.

**Complaint:**
> Tried to buy a 50 euro gift card for my sister. Your basket says 5 000,00 €?!? I pressed checkout anyway hoping it was a display glitch and got 'Something went wrong'. Is my card being charged 5000??

**ABP should show:** **Reproduced**, with `GiftCardIssueError: gift card amount outside allowed range` on `/checkout`, Error ID matched.

## 6. "I removed the kettle, it keeps coming back" (`kettle_resurrect`)
**Clicks:**
1. Home.
2. **Sign in as demo customer (no password)**. The saved basket brings a Smart Kettle.
3. Set **Smart Kettle Quantity** to `0`, then click **Update Smart Kettle quantity**. The kettle disappears from the cart.
4. **Checkout**. The kettle is back on the review page.

**Complaint:**
> I took the kettle OUT of my basket. Twice. It keeps coming back on the order page. I nearly paid for a kettle I don't want. Your site is haunted.

**ABP should show:** **Reproduced**, with the kettle on the review page after quantity 0. There's no 500. Shortest repro 12 → 5. Using **Remove** instead of quantity 0 works correctly; that's part of the bug.

## 7. "SAVE50 then fewer blenders, checkout crashed" (`bug1`, legacy)
**Clicks:**
1. **Add Pro Blender to cart**, three times (or set quantity 3).
2. Coupon `SAVE50`, then **Apply coupon**.
3. Set **Pro Blender Quantity** to `1`, then **Update**. The total goes negative.
4. **Checkout**. Error + Error ID.

**Complaint:**
> I used the SAVE50 coupon on three blenders, then changed my mind and only wanted one. The total went weird and checkout just crashed with an error.

**ABP should show:** **Reproduced**, with `ValueError: payment amount must be positive` on `/checkout`.

## 8. "Booking delivery for 30 December breaks" (`bug2`, legacy)
**Clicks:**
1. **Add Ceramic Mug to cart**.
2. Type `2026-12-30` in **Delivery date (YYYY-MM-DD)**.
3. **Book delivery**. Error page.

**Complaint:**
> I tried to book delivery for 30 December and the site broke with an error page.

**ABP should show:** **Reproduced**, with `ValueError: month must be in…` on `/cart/delivery`.

## 9. "Your SAVE50 code doesn't work" (`notabug`, legacy)
**Clicks:**
1. **Add Ceramic Mug to cart**.
2. Coupon `SAVE5O`: a letter **O**, not a zero.
3. **Apply coupon**. "Coupon not recognised. Codes are case-sensitive…"

**Complaint:**
> Your SAVE50 promo code doesn't work! It just says not recognised.

**ABP should show:** **Not a bug**. The reply points out the typo (O vs 0).

---

### Quick reference: intake channels
- **Customer page:** `localhost:8000/report`. Takes a recording, a description, or both, plus a **Call support** button.
- **Hotline:** `localhost:8000/hotline`, push-to-talk with Ava.
- **Dashboard (support view):** `localhost:8000`. It has a preset chip for every bug above.
- **Pre-recorded customer videos:** `demo/recordings/*.mp4` (hero, twin, gift card, kettle).
