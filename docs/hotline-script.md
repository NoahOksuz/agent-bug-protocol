# Hotline script: call Ava on stage

**Open:** `http://localhost:8000/hotline`. Push to talk: hold the button, speak, release. Ava speaks with ElevenLabs `eleven_v4_turbo`; your voice is transcribed with `scribe_v2`.
**Rules:** speak in short, clear sentences. Name the buttons the way the shop labels them. Ava asks **at most 2 follow-up questions**, then files the report and the H agent replay starts.

---

## Call 1 (main): "My bank took £44.99 but your site said £39.99"

Bug `charge_mismatch`. **Nothing on screen is wrong**; only the server log proves it, which is why this bug suits a phone call.

| Who | Line |
|---|---|
| **Ava** | "Hi, this is Ava from ShopCo support. Thanks for calling. What happened?" |
| **You** | "Hi. I ordered a Smart Kettle yesterday. Your site said the total was thirty-nine ninety-nine, but my banking app shows you took forty-four ninety-nine." |
| **Ava** | *(likely)* "Sorry about that. Can you walk me through what you clicked, in order?" |
| **You** | "I added the Smart Kettle to my cart. I chose Express delivery, then pressed Checkout. Then I went back to cart, switched to Standard delivery, pressed Checkout again, and placed the order." |
| **Ava** | *(maybe)* "What did the order confirmation say?" |
| **You** | "It said total charged thirty-nine ninety-nine. But the bank took forty-four ninety-nine, the Express price." |
| **Ava** | Wraps up: "Thanks, I've got everything I need. Our team is checking it now." |

**What to say while it runs (about 90 s):**
> "Ava turned my call into steps. Now an H agent is replaying them in a cloud browser. The page will look perfectly fine, so watch what it does: it checks the server log."

**Expected result:**
- **Reproduced.** The evidence is the logged `ChargeAmountMismatch: captured amount differs from order total, captured 44.99 vs order 39.99` on `POST /webhooks/payment`, plus its Error ID. Nothing on screen showed it.
- Zendesk ticket, Incident.io incident (high severity) and a voice reply. The shortest repro lands later, about 13 → 7.

**If Ava misheard:**
- Say the steps again, slower, using the button names: *"Add Smart Kettle to cart. Choose Express delivery. Checkout. Back to cart. Choose Standard delivery. Checkout. Place order."*
- Keep **"bank"** and **"charged"** in your words. They tell the agent to check the server log, and they keep Cognee from matching this to the free-delivery bug.

---

## Call 2 (backup / Cognee beat): "Free delivery said unlocked but I was still charged"

Bug `delivery_threshold`. It's already in Cognee memory (Zendesk #3), so this call shows **"Known issue · Nth report"**: a comment on #3 instead of a duplicate ticket.

| Who | Line |
|---|---|
| **Ava** | "Hi, this is Ava from ShopCo support. Thanks for calling. What happened?" |
| **You** | "I bought a Smart Kettle and chose Standard delivery for four ninety-nine. It suggested adding Coffee Beans to unlock free delivery. I did, and it said free delivery unlocked, but the total still charged four ninety-nine." |
| **Ava** | *(likely)* "What happened when you pressed Checkout?" |
| **You** | "It crashed. It said 'Something went wrong' and gave me an error number." |

**⚠️ The order matters.** Choose **Standard delivery first**, then add the Coffee Beans. If Ava asks "before or after", answer **"before: I picked Standard delivery, then added the coffee beans"**. Chosen after, the shop correctly gives free delivery, and ABP will say "not reproduced".

**Expected result:** reproduced, with the `OrderTotalMismatch` Error ID matched, and the amber known-issue banner reading "Zendesk #3".

---

## Before you go on stage
- [ ] Mic allowed in the browser for `localhost:8000`. Do one test call: say "test", then hang up.
- [ ] The live shop has the bugs: run `scripts/shop-reset-demo.sh` (it re-plants them and restarts the shop from GitHub main).
- [ ] Quiet spot or headset: Scribe transcribes whatever it hears.
- [ ] The tabs you'll show are open: dashboard, Zendesk, Incident.io, H agent view, the GitHub repo.
