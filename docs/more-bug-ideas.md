# ShopCo: more demo bug ideas (design only)

Status: **ideas, nothing implemented.** This complements `docs/demo-bugs.md`. Read its §1 design rules first.
None of these duplicates the 8 ideas there (stale delivery fee, gift-card locale, kettle resurrect, apostrophe address,
multibuy penny, UTC date, gift-card balance, stock reservation).

Prices used below are the current catalogue: Pro Blender £60, Smart Kettle £35, Ceramic Mug £8, Coffee Beans 1kg £18,
Retro Toaster £18 (SALE, was £30). Standard delivery £4.99, Express £9.99.

---

## 0. TL;DR

| # | Idea | Category | Evidence mode | Noisy → minimal | Twin | Best intake |
|---|---|---|---|---|---|---|
| **A** | **Bank took £44.99, site said £39.99** (stale payment intent) | silent wrong data | **server log only** (hidden webhook 500) | 13 → 7 | – | **voice hotline** |
| **B** | **Searched "mug", basket got a £60 blender** (row index vs catalogue index) | search / filters | visible | 12 → 5 | – | recording |
| **C** | **Signed-out guest sees Alex's name and address at checkout** | permissions / privacy | visible (symptom) | 11 → 4 | **items kept after sign-out = documented** | recording or voice |
| D | "Processing your payment" never ends (Express + e-gift card) | performance-shaped | visible spinner + hidden worker 500 | 14 → 8 | big-order security check resolves | voice / recording |
| E | Enter in the coupon box jumps to checkout without the discount | accessibility / keyboard | visible | 10 → 3 | existing SAVE5O typo | recording (key badge) |
| F | With "Text size A++" there is no Checkout button | layout at size (a11y) | visible (absence) | 9 → 4 | – | **voice** (low-vision caller) |
| G | Sorting by price: Coffee Beans twice, sale toaster never shown | pagination | visible, cross-page | 11 → 4–5 | – | recording |
| H | Boss got the gift card that says "Happy birthday sis" | email content on a page | visible | 15 → 11 | – | voice |
| I | My WINTER20 code vanished when I signed in | promo stacking order | visible | 12 → 6 | **WELCOME5 replaced by better member 10% = documented** | recording |
| J | Faulty kettle refund docked £4.99 | returns / refund | visible | 12 → 8 | **changed-mind return docked £4.99 = documented** | recording |
| K | Two tabs, two orders, two charges | race / two tabs | visible + hidden worker 500 | 12 → 8 | – | voice |

**Top 3 for the next 30 minutes (§3):** A (new evidence mode: the screen says fine, the log says no; voice-first),
C (privacy incident + a twin grounded in the same Help paragraph), B (cheapest, loudest, cleanest minimise).

---

## 1. What is new compared with the existing set

- **Evidence modes.** Today there are page-visible 500s (hero, gift card) and symptom-only (kettle). A, D and K add a
  third mode: **a 500 that never reaches the customer's screen**, logged by a "background worker" or "payment
  webhook" with the browser's run tag. The minimise oracle (`_oracle` in `pipeline/minimise.py`) only needs
  `baseline.server_errors` to contain that signature. Trials then never depend on the agent's judgement.
- **Intakes.** A, F and H are calls where the customer has *nothing to record*: a bank statement, a low-vision caller,
  an embarrassing email. This is the honest reason the voice hotline exists.
- **Twins.** C, I and J each add a not-a-bug twin that is *not* "sale items don't count". That answers threat-to-validity
  "one kind of not-a-bug" in `docs/abp-bench.md` §7.
- **Severity spread.** A, C, D and K are incident-grade (money or personal data). B, E, F, G, H, I and J are Zendesk-grade.

### Shared helper used by A, D and K (not applied)

```python
def log_background_error(request: Request, path: str, text: str) -> None:
    """A 500 from a worker or webhook the customer never sees. It carries the browser's run tag (and UA, for mock mode)."""
    LOGS.append({"ts": time.time(), "method": "POST", "path": path,
                 "ua": request.headers.get("user-agent", "") + " (via shopco-worker)",
                 "status": 500, "error": text, "error_id": uuid.uuid4().hex[:8],
                 "traceback": f"Traceback (most recent call last):\n  File \"worker.py\", line 88, in handle\n{text}",
                 "run": request.query_params.get("run") or request.cookies.get("run")})
```

`fetch_server_errors(..., run=run_tag)` returns rows with `status >= 500`, so these rows flow into
`ReplayOutcome.server_errors`, the ticket, Cognee's signature match and the minimise oracle with no pipeline change.
**The one gap is the baseline verdict.** The agent must still say `reproduced=true` while the page looks fine. See A's risks.

---

## 2. The ideas

### A. "My bank took £44.99 but your site said £39.99" (stale payment intent)  ⭐ new evidence mode

- **Complaint (phone call, in their words):** "Hi, I ordered a kettle this morning. The website said thirty-nine
  ninety-nine, I've got the confirmation right here. But my banking app says forty-four ninety-nine has gone out. I'd
  picked express first, saw the price on the order page, went back and changed it to standard. I don't have a
  video or anything, I was on my phone."
- **Real-world analogue:** a Stripe PaymentIntent (or Adyen session) is created once per cart at the first checkout and reused.
  Nobody updates its `amount` when the customer goes back and changes the basket. It is a textbook incident.
- **Trigger:** reach "Review your order" once (Checkout) with Express, go **back to cart**, switch to Standard (or remove
  an item), Checkout again, Place order. A single checkout is always correct, and that is what support tests.
- **Root cause:** `checkout()` does `cart.setdefault("intent_amount", total)`, so only the first review page creates the intent.
  `place_order()` shows `basket_total` but "captures" the stale intent. The PSP webhook's reconciliation rejects the mismatch.
- **Visible symptom:** none. The order page says "Thanks! Order placed. … Total charged: £39.99".
  **Server log only:** `POST /webhooks/payment` 500,
  `ChargeAmountMismatch: captured amount differs from order total, captured 44.99 vs order 39.99`.
  Signature `('/webhooks/payment', 'ChargeAmountMismatch: captured amount differs from order total')`.
- **Steps (hotline transcript → steps, plus the noise a caller narrates):** 13 → **7**
  1. `/` (E)
  2. Add Smart Kettle (E)
  3. Add Ceramic Mug, from Popular add-ons (N)
  4. Choose Express delivery (E)
  5. Remove Ceramic Mug (N)
  6. Checkout (E)
  7. Back to cart (glue)
  8. Delivery information (N)
  9. Choose Standard delivery (E)
  10. Type `WINTER` into Coupon code (N)
  11. Apply coupon (N)
  12. Checkout (E)
  13. Place order (E, last step, always kept)

  Minimal: 1, 2, 4, 6, 9, 12, 13. Glue step 7 can be dropped because strict mode may use the Cart link. Drop 4: both
  checkouts are £39.99, so no bug. Drop 6: no early intent, so no bug. Drop 12: Place order isn't on the cart page, so it is skipped and there is no capture.
  Drop 3 or 5: the amounts change but they still mismatch.
  Interaction check: Express is frozen at £9.99 whatever the basket, and Standard is chosen at £35, so the frozen and live fees agree and the hero's
  `OrderTotalMismatch` never fires.
- **Twin:** none natural. *Don't* add a Help sentence about "temporary authorisation holds". That would legitimately turn
  this bug into documented behaviour, because the agent can't see the bank.
- **Why it's impressive:**
  - **Zendesk:** "you charged me more than you said" is the angriest, most common money ticket, and support cannot see the PSP.
  - **Incident.io:** money taken wrongly means High. The incident body carries captured vs order amounts and the hidden Error ID.
  - **ElevenLabs:** the customer *cannot* send a recording, and the call is the evidence.
  - **Cognee:** matched by exact signature, not wording.
  - **Pitch line:** "The screen said everything was fine. The server log said otherwise, and ABP believed the log."
- **Risks:**
  - Vision: n/a (voice). The hotline LLM must turn "went back and changed it to standard" into steps 6, 7 and 9, in that order. **Medium.**
  - **Verdict: High as-is.** The agent sees a correct page, and `repro-qa` instructions only call `fetch_server_logs()`
    "when an error page shows an Error ID". Fix it with one line in `scripts/create_agent.py`: *"If the complaint is about something
    off-screen (a bank charge, an email, a parcel), call fetch_server_logs() after the last step; a matching server error
    counts as reproduced."* `h/web-surfer-flash` has no tools; optionally show a "View card receipt (£44.99 captured)" link as a visible fallback.
  - Agent wandering: low (plain buttons). It might "help" by re-checking out once more: harmless.
  - Minimise: signature oracle, robust. Two Checkouts appear, but both are individually necessary, so rule 2 isn't broken.
  - Cognee vs hero ("charged £4.99 anyway"): **medium**. Steer the vocabulary to "bank / banking app took more than the
    confirmation" and "express then standard". The distinct path `/webhooks/payment` settles the match.
- **Sketch:**
  ```python
  class ChargeAmountMismatch(Exception): ...          # only named in the log text

  # checkout(), just before building the review page:
  cart.setdefault("intent_amount", total)              # BUG: PaymentIntent created once per cart, never updated

  # place_order(), after `total = basket_total(cart)`:
  captured = cart.get("intent_amount", total)
  if abs(captured - total) > 0.005:                    # customer still sees "Total charged: £39.99"
      log_background_error(request, "/webhooks/payment",
          f"ChargeAmountMismatch: captured amount differs from order total, "
          f"captured {captured:.2f} vs order {total:.2f}")
  ```

---

### B. "I searched for a mug and you put a £60 blender in my basket" (search result row index)

- **Complaint:** "Searched 'mug', clicked Add to cart on the Ceramic Mug, and my basket has a PRO BLENDER in it. Sixty quid! I
  nearly paid for it. Without searching it's fine?!"
- **Analogue:** a search results component posts its *row position* (`loop.index0`, a "position" field added for
  analytics) instead of the product id. The server maps position → catalogue order. Filtered row 0 is the mug, and catalogue
  row 0 is the blender. This is the "React key = index" bug class on the server.
- **Trigger:** any search that filters out earlier catalogue rows. An empty search, or no search, is correct because positions coincide.
- **Visible symptom:** status "Added Pro Blender to cart.", cart line Pro Blender £60.00. On review: "Pro Blender × 1 £60.00".
  No 500.
- **Steps:** 12 → **5**
  1. `/` (E)
  2. Add Coffee Beans 1kg (N)
  3. Shop link (N)
  4. Type `mugg` into Search products (N)
  5. Search (N): "No products match 'mugg'"
  6. Type `mug` into Search products (E)
  7. Search (E): one row, Ceramic Mug
  8. Add Ceramic Mug to cart (E)
  9. Delivery information (N)
  10. Remove Coffee Beans 1kg (N)
  11. Scroll cart (N)
  12. Checkout (E)

  Minimal: 1, 6, 7, 8, 12.
  - Drop 7: the unfiltered home "Add Ceramic Mug to cart" uses the pid, so the mug is added correctly and the bug is gone. Step 7 is necessary.
  - Drop 6: Search with empty `q` lists everything, so positions coincide and the mug is correct. Step 6 is necessary.
  - Drop 4 or 5: the later search overwrites them.
  - Rule 1 check: the cart upsell "Add Ceramic Mug to cart" is pid-based and correct.
- **Twin:** none natural. (Optional: "searching 'gift card' finds nothing" with Help: "Gift cards are on the Gift cards page".
  It is weak and not recommended.)
- **Why it's impressive:**
  - **Zendesk:** "wrong item shipped" is an expensive returns category, and support "can't reproduce" because they add from the home page.
  - The agent's one-liner: "search result buttons submit their row number; row 0 of the filtered list is the mug, row 0 of
    the catalogue is the blender."
  - The minimise visual: "Search" turns red, the step nobody thinks matters.
- **Risks:**
  - Vision: low. Typing `mug` is short, and the blender line is loud. Avoid trailing spaces.
  - Agent: low.
  - Minimise: clean. The last step (Checkout) is kept, and the review page repeats the symptom.
  - **Cognee vs kettle_resurrect: medium** ("an item I didn't want is in my basket"). Keep the vocabulary on "searched", "clicked the mug, got
    the blender".
- **Sketch:**
  ```python
  # home(): add a GET search form and filter the rows when q is present
  q = request.query_params.get("q", "").strip().lower()
  search = ("<form method='get' action='/' class='shipbar'><label>Search products <input name='q' "
            f"value='{esc(q)}'></label> <button>Search</button></form>")
  if q:
      hits = [pid for pid, (n, _) in PRODUCTS.items() if q in n.lower()]
      rows = "".join(                                  # BUG: posts the row position, not the pid
          f"<tr><td><b>{PRODUCTS[p][0]}</b></td><td>{price_cell(cart, p)}</td><td><form method='post' "
          f"action='/cart/add' class='inline'><input type='hidden' name='pos' value='{i}'>"
          f"<button>Add {PRODUCTS[p][0]} to cart</button></form></td></tr>" for i, p in enumerate(hits)
      ) or f"<tr><td colspan=3>No products match '{esc(q)}'.</td></tr>"
  # add(): accept pid OR pos
  #   def add(request, pid: str = Form(""), pos: int | None = Form(None)):
  #       if pos is not None: pid = list(PRODUCTS)[pos]   # BUG: catalogue order, not the filtered list
  ```

---

### C. "I'm not signed in but checkout says it'll deliver to Alex Morgan, 14 Old Road" (guest sees another customer's details)

- **Complaint (from the *next* person on a shared computer):** "I'm on the library computer, NOT signed in, and your
  order page says 'Deliver to Alex Morgan, 14 Old Road, Bath'. Who is that? Whoever it is, I can see their home
  address. That's a data breach."
- **Analogue:** logout clears the "signed in" flag but not the server-side profile/session data. A template
  checks "does a profile exist for this session?" instead of "is someone signed in?". This is a shared-device leak, and every
  retailer's DPO has seen one.
- **Trigger:** Sign in → Sign out → Checkout in the same browser. Never signing in shows no address. Staying signed in shows it legitimately.
- **Visible symptom:** the status strip says "Account: **Guest (not signed in)**" while the review page says
  "Deliver to (saved address): **Alex Morgan, 14 Old Road, Bath BA1 2QX**". Both are on one screen, so it is visually unambiguous. No 500.
- **Steps:** 11 → **4**
  1. `/` (E)
  2. Add Ceramic Mug (N)
  3. Help link (N), reads "Your account"
  4. Sign in as demo customer (E). The strip button is on /help too, so there is no stranding.
  5. Delivery information (N)
  6. Remove Ceramic Mug (N)
  7. Sign out (E), which lands on `/`
  8. Cart link (glue)
  9. Choose Standard delivery (N). The kettle is £35, frozen £4.99 = live £4.99, so no hero interaction.
  10. Scroll (N)
  11. Checkout (E, last)

  Minimal: 1, 4, 7, 11. The sign-in kettle stays in the guest basket after sign-out (current behaviour), so Checkout has something to show.
  - Drop 4: no profile, so no address. Step 4 is necessary.
  - Drop 7: signed in, so the address shown is correct and the verdict is not reproduced. Step 7 is necessary.
- **Twin (NOT A BUG), same complaint shape:** "I signed out and my kettle was STILL in the basket on this public computer!"
  Add a Help "Your account" line: *"Signing out keeps this browser's basket so you don't lose items. Your saved address and
  details are never shown when you're signed out."* That one paragraph makes items-after-sign-out documented and
  address-after-sign-out a bug. The agent must read which part applies, the same skill the toaster twin tests.
- **Why it's impressive:**
  - **Incident.io:** personal data exposure means High, a security/privacy incident with a GDPR 72-hour clock. Add a "notify DPO" line.
  - **Zendesk:** a *third-party* reporter (not the account owner).
  - **ElevenLabs:** a caller reading a stranger's address aloud shows ABP should **redact PII** in the ticket (a nice
    talking point; see the risk below).
  - **Twin:** two near-identical "I signed out and could still see…" reports get opposite verdicts.
- **Risks:**
  - Vision: low (three big buttons).
  - Agent: H agents may hesitate on sign-in. The existing "(no password)" label already works in kettle runs.
  - **Minimise oracle: medium.** It is symptom-only. In the drop-7 trial the strict agent sees the address while *signed in* and
    must say "not reproduced". The baseline's `observed` quotes "Guest (not signed in)", which `_with_symptom` feeds to
    trials. Optionally add a 200-status audit line `{"event": "profile_rendered_for_guest"}` for the ticket.
  - **Cognee vs kettle_resurrect: medium-high** (sign-in, saved basket). Use the vocabulary "not signed in", "someone else's name and
    address", "data breach". The symptom shares no words with "kettle came back".
  - PII: the ticket and the Cognee record will contain the fake address. It is fake, but say so on stage, or have tickets mask it.
- **Sketch:**
  ```python
  # signin(): the seed gains an address
  acct = ACCOUNTS.setdefault(sid, {"name": "Alex", "saved": dict(SAVED_SEED),
                                   "address": "Alex Morgan, 14 Old Road, Bath BA1 2QX"})

  # checkout(), in the review body:
  prof = ACCOUNTS.get(sid)            # BUG: "has this browser got a profile?"; should be account(sid, cart)
  ship = (f"<p>Deliver to (saved address): <b>{esc(prof['address'])}</b></p>" if prof
          else "<p class='muted'>Guest checkout: you'll enter a delivery address after payment.</p>")
  body = f"<h1>Review your order</h1>...{ship}{summary_table(cart)}..."
  # help_page(), "Your account": add the sign-out sentence from the twin above.
  ```

---

### D. "Processing your payment… forever" (Express + e-gift card)

- **Complaint:** "It's been on 'Processing your payment' for ten minutes, the little wheel just keeps going round. Has it
  taken my money? Should I order again? I don't want to pay twice."
- **Analogue:** the web tier returns "pending" and polls. A background fulfilment job crashes on an unhandled case. Nobody
  sets the order to failed, and the UI has no timeout. This is the classic "stuck in processing" incident.
- **Trigger:** an order with **Express delivery** *and* **an e-gift card**. The order splitter can't split an Express shipment from
  emailed items. Standard + gift card, or Express without a gift card, both work.
- **Visible symptom:** after Place order, `/order/status?o=ABC123` shows "Processing your payment… (checked 6 times)".
  It uses `<meta http-equiv="refresh" content="3">` and never resolves.
  **Server log:** `POST /jobs/fulfilment` 500, `FulfilmentSplitError: cannot split express shipment from e-gift items, order ABC123`.
- **Steps:** 14 → **8**
  1. `/`
  2. Add Smart Kettle (E)
  3. Help (N)
  4. Gift cards link (E)
  5. Type `Sam` into Recipient name (N)
  6. Type `20` into Gift card amount (E)
  7. Type `Enjoy` into Message (N)
  8. Add gift card (E)
  9. Add Ceramic Mug (N)
  10. Remove Ceramic Mug (N)
  11. Choose Express (E)
  12. Checkout (E)
  13. Place order (E)
  14. Wait on the processing page (N, last; kept)

  The minimal set is 1, 2, 4, 6, 8, 11, 12, 13 (+14 kept). The ratio is modest.
- **Twin (optional):** Help: "Orders over £250 get a quick security check: you'll see 'Processing' for a few seconds."
  Four blenders + kettle = £275, then "Processing… security check" for 2 refreshes, then "Order placed". It is the same screen
  but it resolves. The agent must wait ≥3 refreshes before judging (a good "patience" test, but it costs session time).
- **Why it's impressive:**
  - **Incident.io:** orders stuck in pending, and customers may double-pay. High.
  - **ElevenLabs:** the anxious "should I pay again?" call. Ava can answer "don't reorder; we've found the fault".
  - **Agent quality:** it doesn't just wait forever. It reports "never resolved after N checks" and the log explains why.
- **Risks:**
  - Agent wandering: **medium**. It might reload or go back and Place order again. The status page has no buttons except "Back
    to shop". Put "checked N times" on the page so the agent can quote it.
  - Session time: refresh 3 s, judge after ~5 checks.
  - Minimise: signature oracle, robust.
  - Cognee: distinct vocabulary ("stuck", "processing", "spinning").
  - Interactions: Express's frozen £9.99 always equals live Express, so there is no hero mismatch. The gift amount is typed the UK way, so there is no locale bug.
- **Sketch:**
  ```python
  # place_order(): before CARTS.pop
  if cart["delivery_method"] == "express" and cart["gift_cards"]:
      log_background_error(request, "/jobs/fulfilment",
          f"FulfilmentSplitError: cannot split express shipment from e-gift items, order {order}")
      PENDING[sid] = order                              # never resolved
      CARTS.pop(sid, None)
      return RedirectResponse(f"/order/status?o={order}", 303)

  @app.get("/order/status", response_class=HTMLResponse)
  def order_status(request: Request, o: str = "", n: int = 1):
      return HTMLResponse(page("Processing", f"<meta http-equiv='refresh' content='3;url=/order/status?o={o}&n={n+1}'>"
          f"<h1>Processing your payment…</h1><p>Order {esc(o)} · checked {n} times. Please don't refresh.</p>"))
  ```

---

### E. "Pressing Enter in the coupon box takes me to checkout without my discount" (keyboard-only)

- **Complaint:** "I can't use a mouse (RSI), I tab around and press Enter. I typed SAVE50, pressed Enter, and it jumped
  straight to the order page at full price. My partner did it with the mouse and got 50% off. Your checkout isn't
  accessible."
- **Analogue:** HTML implicit submission. Enter in a text field submits the form with its **first submit button in tree
  order**. The coupon field was moved into the summary form (with `formaction="/cart/coupon"` on Apply), and Checkout comes
  first in the DOM. This is very common in real carts, and a WCAG 2.1.1 failure.
- **Trigger:** Enter in Coupon code. Clicking **Apply coupon** works.
- **Visible symptom:** the "Review your order" page has no "Discount (SAVE50)" row. Total £39.99 instead of £22.49. No 500.
- **Steps:** 10 → **3**: `/` → Add Smart Kettle → type `SAVE50` + Enter into Coupon code (the review page appears).
  Noise: scroll, Delivery information, the add-on mug added and removed, a first attempt `save50` + **Apply coupon**
  ("Coupon not recognised…").
- **Twin:** the existing `notabug` (SAVE5O typo), whose complaint is "your SAVE50 code doesn't work". It is the same sentence.
- **Why it's impressive:** an accessibility judge or a public-sector buyer instantly recognises it. "The bug is a key, not a click" is the
  most extreme form of "the step the customer never mentioned".
- **Risks:**
  - **Pipeline: High.** `Step.action` has no `press` action. You need either a `press` action (`value="Enter"`) or a convention that
    `type` values ending in `⏎` press Enter. The recorder already has a keystroke badge, so it would show "Typed SAVE50 ⏎".
  - **Vision: high.** The VLM may normalise "type + Enter" to "click Apply coupon", which works, so the verdict becomes "not reproduced".
  - Cognee vs `bug1`/`notabug` (both SAVE50): **high**. Use the vocabulary "Enter key", "keyboard", "mouse works".
  - It moves the coupon box. Old gold steps still find "Coupon code" / "Apply coupon" by label.
- **Sketch:**
  ```python
  # view_cart(): delete the left-column Coupon <section>, and wrap the summary's Checkout + coupon in ONE form:
  summary = f"""<aside class="summary"><h2>Order summary</h2>...
  <form method="post" action="/checkout">
    <button class="primary">Checkout</button>          <!-- BUG: first submit in tree order = Enter target -->
    <p><label>Coupon code <input name="code"></label>
       <button formaction="/cart/coupon">Apply coupon</button></p>
  </form></aside>"""
  # checkout() needs no change: FastAPI ignores the extra `code` form field, so the code is silently dropped.
  ```

---

### F. "With big text on there is no Checkout button" (layout at a size)

- **Complaint (voice):** "I've got poor eyesight so I press the big-text button on your site. Then there's no checkout
  button. I've looked everywhere. My grandson had to order for me."
- **Analogue:** a fixed `max-height` + `overflow:hidden` on the sticky order summary was added to stop it covering the footer.
  At 200% text the box clips its own Checkout button (WCAG 1.4.4 Resize text / 1.4.10 Reflow).
- **Why not a real "width" bug:** the H cloud browser's viewport is fixed, so the agent can't resize the window. A text-size toggle
  is the agent-reachable equivalent. `.cols` keeps two columns while the 360 px summary overflows.
- **Trigger:** the "Text size A++" button in the strip, with any item in the cart. A and A+ are fine.
- **Visible symptom:** the Order summary is cut off just below "Total:". There is no Checkout button anywhere. No 500.
- **Steps:** 9 → **4**: `/` → Add Smart Kettle → Text size A++ → Checkout (the customer's final attempt; kept, reported "not found").
  Noise: A+, A (trying sizes), Help, Delivery information, scroll.
- **Twin:** none natural.
- **Why it's impressive:** the hotline becomes the accessible channel for customers who can't record a screen. It is a legal-risk accessibility bug
  (Zendesk + "accessibility" tag), and the visual evidence is an *absence*.
- **Risks:**
  - Vision: the A++ click is very loud (everything grows).
  - **Agent: medium.** It might Tab to the clipped button or zoom out. The instruction already forbids workarounds.
  - **Oracle: medium.** Absence is a judgement, and trials need "Checkout button not visible" quoted from the baseline.
  - Cognee: distinct.
- **Sketch:**
  ```python
  CSS += ".summary{max-height:560px;overflow:hidden}"           # BUG: clips at large text
  SIZES = {"A": "18px", "A+": "22px", "A++": "28px"}
  # page(): add to the strip, and set the root font size from the cart
  sizes = "".join(f"<form method='post' action='/textsize'><button name='s' value='{k}'>Text size {k}</button></form>"
                  for k in SIZES)
  style = f"<style>body{{font-size:{SIZES[cart.get('ts', 'A')]}}}</style>"
  @app.post("/textsize")
  def textsize(request: Request, s: str = Form("A")):
      sid, cart = cart_for(request); cart["ts"] = s if s in SIZES else "A"
      return with_cookie(RedirectResponse(request.headers.get("referer", "/cart"), 303), sid)
  ```

---

### G. "Sorting by price, Coffee Beans shows twice and the sale toaster isn't anywhere" (pagination)

- **Complaint:** "Your email says the Retro Toaster is on sale. I sorted by cheapest and went through every page. No
  toaster. The coffee beans are on there twice though."
- **Analogue:** OFFSET pagination over a non-unique sort key. Beans and toaster are both £18, and without a tie-breaker each
  page's query may order ties differently. This is a real Postgres/Elasticsearch class.
- **Trigger:** "All products" page, **Sort: Price low → high**, 2 per page. Page 1 is Mug and Coffee Beans. Page 2 is
  **Coffee Beans** and Smart Kettle. Page 3 is Pro Blender. The default "Featured" sort is correct.
- **Visible symptom:** beans on pages 1 and 2, and the toaster on no page. No 500.
- **Steps:** 11 → **4–5**: `/` → All products → Sort: Price low→high → Page 2 (→ Page 3, last).
- **Why it's impressive:** merchandising impact. A SALE item is invisible, so revenue is lost while marketing promotes it.
- **Risks:**
  - **Oracle: high.** The symptom spans pages, and the strict agent must remember page 1 to call page 2 a duplicate.
  - It adds a nav link to every page. That is a small risk to existing recordings' keyframes.
  - Cognee: distinct.
- **Sketch:**
  ```python
  @app.get("/products", response_class=HTMLResponse)
  def products(request: Request, sort: str = "featured", page_no: int = 1):
      sid, cart = cart_for(request)
      ids = list(PRODUCTS)
      if sort == "price":
          base = ids if page_no % 2 else ids[::-1]       # BUG: tie order differs per page query (no id tie-break)
          ids = sorted(base, key=lambda p: PRODUCTS[p][1])
      chunk = ids[(page_no - 1) * 2: page_no * 2]
      # render chunk with add_form(pid) + "Sort: Featured | Price low→high" + "Page 1 2 3" links
  ```

---

### H. "My boss got the gift card that says 'Happy birthday sis'" (email content shown on a page)

- **Complaint (voice):** "I bought two e-gift cards, one for my sister Sophie and one for my boss Tom. Tom's email says
  'Happy birthday sis, love you loads'. I'm mortified. Sophie's says 'Congratulations on the promotion'."
- **Analogue:** a late-binding closure or reused loop variable in the email renderer (`[lambda: render(g, msg) for g in cards]`).
  Messages are swapped or overwritten when the order has more than one card.
- **Trigger:** two gift cards with different messages in one order. One card, or two with the same message, is fine.
- **Visible symptom:** the Order placed page gets an "Emails we've sent" section with each recipient's preview. Tom's preview
  shows Sophie's message. No 500.
- **Steps:** 15 → **11**. Almost everything is essential: two fill-ins, two adds, checkout, place order. The minimise story is weak.
- **Why it's impressive:** a very human Zendesk story, and a voice caller who is embarrassed rather than angry.
- **Risks:**
  - Vision: **medium-high**. Two typed messages must be extracted exactly. Use short ASCII messages.
  - **Cognee vs giftcard_locale: high** ("gift card"). Keep the vocabulary on "message", "wrong person", "email".
- **Sketch:**
  ```python
  # place_order(): build the previews before CARTS.pop
  msg = ""
  for g in cart["gift_cards"]:
      msg = g["message"]                                # loop var leaks...
  emails = "".join(f"<li>To <b>{esc(g['to'])}</b>: 'You've received a ShopCo gift card for {money(cart, g['gbp'])}. "
                   f"Message: {esc(msg)}'</li>" for g in cart["gift_cards"])   # BUG: uses the last card's message
  # append f"<h2>Emails we've sent</h2><ul>{emails}</ul>" to the Order placed page
  ```

---

### I. "My WINTER20 code disappeared when I signed in" (promo stacking order)

- **Complaint:** "Applied WINTER20, 20% off, lovely. Signed in to use my saved details and now it says member discount
  10%. My code just vanished. If I sign in first it works. Ridiculous."
- **Analogue:** "member price and codes don't stack; best one wins". The comparison is written in the coupon handler only.
  The sign-in handler blindly applies the member discount, so the result depends on order.
- **Trigger:** code first, then sign in. Sign in first, then code: best-of keeps 20%.
- **Visible symptom:** the summary line changes from "Discount (WINTER20): -£12.00" to "Discount (Member 10%): -£9.50". Blender
  £60 + kettle from the saved basket £35 = £95. No 500.
- **Steps:** 12 → **6**: `/` → Add Pro Blender → type `WINTER20` → Apply coupon → Sign in → Checkout (last).
- **Twin (NOT A BUG):** the same story with `WELCOME5` (5%). Sign-in switches to Member 10%, which is better for the customer.
  Help: "Promo codes and the member discount don't combine; **we apply whichever saves you more**." The agent has to do the
  arithmetic, a good counterpart to the toaster twin.
- **Why it's impressive:** order dependency again, but customer-visible and money-relevant. The twin pair shows policy reasoning.
- **Risks:**
  - Interplay: legacy Bug 1's frozen discount. Recompute on sign-in, and never lower a quantity in these recordings.
  - Sign-in adds the kettle (fine, documented).
  - **Cognee vs notabug/bug1/kettle: medium-high** (coupon + sign-in).
- **Sketch:**
  ```python
  COUPONS.update({"WINTER20": 0.20, "WELCOME5": 0.05})
  MEMBER = 0.10
  # coupon(): if signed in, keep the better of the code and MEMBER (correct path)
  # signin(), after restoring saved items:
  cart["coupon"], cart["discount"] = "Member 10%", round(subtotal(cart) * MEMBER, 2)   # BUG: no best-of check
  # discount label already renders f"Discount ({cart['coupon']})"; coupon() message must say "20% off" (not "50%")
  ```

---

### J. "My kettle arrived broken and you docked £4.99 from the refund" (returns)

- **Complaint:** "The kettle arrived with the lid snapped off. You're refunding £30.01, not £35. Why am I paying £4.99 delivery for
  YOUR faulty kettle?"
- **Analogue:** the free-delivery clawback rule ("if a return takes the order below £50, we deduct delivery") should skip
  faulty items. The check compares `reason == "faulty"`, but the select's value was renamed to `"damaged"` in a copy change.
- **Trigger:** order over £50 with free delivery (kettle + beans £53), return the kettle with reason **Faulty or damaged**.
- **Visible symptom:** "Refund: £30.01 (Smart Kettle £35.00 − delivery adjustment £4.99) · Reason: Faulty or damaged". No 500.
- **Steps:** 12 → **8**: `/` → Add Smart Kettle → Add Coffee Beans → Checkout → Place order → Return: select Smart Kettle → Reason:
  select "Faulty or damaged" → Request refund.
- **Twin (NOT A BUG):** reason "Changed my mind". Help: "If a change-of-mind return takes your order below £50 we deduct the
  £4.99 standard delivery. Faulty items are always refunded in full." The complaint is the same ("where's my £4.99?") with the opposite verdict.
- **Why it's impressive:** Zendesk's returns queue, plus consumer law (UK CRA: faulty goods are refunded in full). The twin pair is clean.
- **Risks:**
  - Needs an `ORDERS[sid]` store and a returns form.
  - `select` steps are fine for agents.
  - **Cognee vs hero: medium** ("£4.99"). Use the vocabulary "refund", "faulty", "return".
- **Sketch:**
  ```python
  # place_order(): ORDERS[sid] = {"items": dict(cart["items"]), "fee": shown_delivery_fee(cart), "elig": eligible_subtotal(cart)}
  #   and render a <form action=/return> with <select name=pid> + <select name=reason>
  #   (options: value "mind" "Changed my mind", value "damaged" "Faulty or damaged")
  @app.post("/return", response_class=HTMLResponse)
  def ret(request: Request, pid: str = Form(...), reason: str = Form(...)):
      sid, _ = cart_for(request); o = ORDERS.get(sid) or {"items": {}, "elig": 0}
      price = PRODUCTS[pid][1]
      left = o["elig"] - (price if pid not in SALE else 0)
      clawback = 4.99 if o["elig"] >= FREE_DELIVERY_OVER > left and reason != "faulty" else 0.0  # BUG: value is "damaged"
      return HTMLResponse(page("Refund", f"<h1>Refund: £{price - clawback:.2f}</h1>"
          f"<p>{PRODUCTS[pid][0]} £{price:.2f} − delivery adjustment £{clawback:.2f}</p>"))
  ```

---

### K. "Two tabs, two orders, charged twice" (race / two tabs)

- **Complaint (voice):** "I got two confirmation numbers and two charges for one kettle. I had checkout open in two tabs because
  the first one seemed slow. Please refund one."
- **Analogue:** the review page embeds an order *draft* snapshot, and Place order accepts any draft. There is no idempotency key per
  basket, and it doesn't check whether the basket was already ordered. This is the most common real "charged twice" ticket.
- **Trigger:** Checkout in tab 1 → open the cart in tab 2 → Checkout → Place order → back to tab 1 → Place order.
- **Visible symptom:** the second "Thanks! Order placed" has a different order number, and the strip shows "Orders: 2".
  **Server log:** `POST /jobs/fraud-check` 500, `DuplicateOrderSuspected: same basket ordered twice in one session, orders A1B2C3 and D4E5F6`.
- **Steps:** 12 → **8**. Every tab operation is essential.
- **Why it's impressive:** it is the only scenario that needs two tabs, and it has a hidden-log signature for the oracle (the same mode as A).
- **Risks:**
  - **Agent: high.** `Step.action` has no tab operations. The H cloud browser's tab handling is untested here.
  - Mitigate with a review-page link "Edit basket (opens in a new tab)" (`target=_blank`) and the step "Click the
    'Review your order' browser tab". Single-tab fallback: make the review a GET page and use the browser Back button. `demo-bugs.md`
    already rejected Back as risky.
  - Cognee vs A: medium.
- **Sketch:**
  ```python
  # checkout(): draft = uuid.uuid4().hex[:6]; DRAFTS[draft] = (sid, copy.deepcopy(cart))
  #   render <input type=hidden name=draft value=draft> in the Place order form
  #   and "<a href='/cart' target='_blank'>Edit basket (opens in a new tab)</a>"
  @app.post("/order", response_class=HTMLResponse)
  def place_order(request: Request, draft: str = Form("")):
      sid, live = cart_for(request)
      _, cart = DRAFTS.pop(draft, (sid, live))          # BUG: an old draft is still placeable after the basket was ordered
      prev = ORDERED.setdefault(sid, [])
      order = uuid.uuid4().hex[:6].upper(); prev.append(order)
      if len(prev) > 1:
          log_background_error(request, "/jobs/fraud-check",
              f"DuplicateOrderSuspected: same basket ordered twice in one session, orders {prev[0]} and {order}")
  ```

---

## 3. Ranked top 3 for the next 30 minutes

1. **A. Bank took £44.99, the site said £39.99.** It adds the one thing the set lacks: a bug only the server log can prove. The
   customer calls the hotline because there is nothing to record. Cost: about 12 shop lines plus the helper and one `repro-qa` instruction line.
   The minimise oracle needs no change. Rehearse that the baseline agent actually calls `fetch_server_logs()`.
2. **C. A signed-out guest sees Alex's name and address.** A privacy incident (High, Incident.io + DPO) plus a not-a-bug twin
   from the *same* Help paragraph (the basket is kept after sign-out, which is documented). It reuses the existing sign-in. Cost: about 8 lines.
   Watch the Cognee distance to kettle_resurrect, and steer the complaint vocabulary.
3. **B. Searched "mug", got a £60 blender.** The cheapest and most deterministic idea, with the loudest symptom, 12 → 5, and the "Search" step goes red.
   It doesn't touch any existing code path. A good bench addition, because each replay is short.

The runner-up is **D** (stuck "Processing", another hidden-log bug with a very good voice story). Pick it over C if the team
prefers a second showcase of the hidden-500 mode to a second twin.

### Bench and memory hygiene for whatever ships
- Add each one to `bench/scenarios.json` as `status: "pending"` with `error_signature` (A: `/webhooks/payment`; B and C: `null`)
  and the `essential_steps` above. Flip to `ready` after one rehearsal replay.
- Cognee: run `uv run python -m pipeline.memory search "<new complaint>"` against the existing records before the demo. Each
  new complaint should land at distance > 0.52 from the existing bugs (the measured "different bug" band is 0.57+).
- All new state is per `sid`. A, D and K's log rows carry the run tag, so parallel minimise trials stay isolated. Never `/reset`.

---

## 4. Considered and not recommended

| Idea | Why not (or folded into) |
|---|---|
| Session expiry loses form data | Time-based expiry isn't deterministic for an agent. The deterministic variant (a CSRF token rotated on sign-in kills an open form) needs two tabs, so it is K's risk without K's payoff |
| DST / timezone (e.g. a 01:00–02:00 slot on 2027-03-28 raising `NonExistentTimeError`) | Overlaps `demo-bugs.md` #6 and legacy Bug 2's "delivery date crashed" vocabulary, so it is a Cognee collision risk. Also needs a slot picker |
| Multi-currency rounding | Overlaps #5 (penny rounding), and France is already the hidden step in the gift-card bug |
| Stock reservation leak (another flavour) | #8 exists. Per-sid stock makes "someone else bought it" unrealistic |
| Address validation (French postcode rejected by the UK regex; "parcel went to my old address" from a stale cached address) | Both need a new address form. The stale-address one is a strong voice story but mechanically repeats the hero's "frozen at first read". Revisit if an address step is added for #4 |
| Width-only layout at the 820 px breakpoint | The agent can't resize the cloud browser. F is the reachable version |
| Double-click Place order | No `double_click` action, and server-rendered POST + redirect makes it browser-dependent |

---

## 5. Stretch: ABP on a non-shop page (staff back-office)

**"ShopCo Back Office: bulk markdown"** (`/admin/prices`, a demo staff sign-in button, per-`sid` price overrides that
the storefront reads). A merchandiser reports the bug with the **desktop tray recorder**: "I put a 20 markdown on Kitchen and
the toaster is showing £0.00 on the live site." The page is a data table with category filter checkboxes, a "Markdown %" field
and a "This will change 3 live prices — Confirm" modal, all unlike any shop page. The bug: the field accepts "20%" (parsed as 0.20) and
"20" (parsed as 20, so `price * (1 - 20)` is clamped to £0.00). Only the bare number breaks. The not-a-bug twin is the
admin help panel's "Markdowns don't apply to items already on SALE". The replay is the impressive part: the H agent works an
internal tool, then **crosses to the storefront** to prove the customer-facing impact ("Retro Toaster £0.00, Add to cart
works"). Minimise drops the filter fiddling, and Incident.io gets a revenue SEV ("products live at £0"), not a customer
ticket. That shows ABP is a bug-repro engine for any web UI, not a shop gimmick.
