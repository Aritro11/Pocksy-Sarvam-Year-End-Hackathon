# Pocksy

**Make your money last.**  
A mobile-first PWA built with **Python + FastAPI + SQLite** and **Sarvam AI** for Track 3 (*Save More Money*) of the Sarvam Year-End Hackathon.

> **Live demo:** https://pocksy.duckdns.org  
> **Core principle:** **Zero AI in financial arithmetic.** AI is used strictly for *perception, translation, speech, and read-only tool-backed phrasing*. Every rupee, allowance, bill deduction, reconciliation check, and `Buy?` simulation uses exact integer `paise` math in `app/domain/`.

---

## What Makes Pocksy Different

1. **One fixed morning daily number (`Safe today`):**  
   `(Spending Pool − User-chosen Set aside − Unpaid bills due before next inflow − Net unbilled credit card spends) ÷ days left`.  
   Overspending shows `₹X over` today instead of shifting the baseline; tomorrow adjusts cleanly.
2. **Real `Buy?` simulation (100% pure arithmetic, zero AI):**  
   Shows exact impact on `Safe today`, `Tomorrow ≈`, days of daily pace, and whether a purchase dips into `Set aside` or reserved bills.
3. **Closes the `Worth it?` → Insight → Promise loop:**  
   Tag spends `✓`/`✕` → Pocksy totals what was marked not worth it by category and late-night window (e.g., after 10 PM) → one tap turns a leak into next week's promise with factual progress counts (no streak shaming).
4. **Built for students and fixed-allowance budgets:**  
   One spending pot, one next-inflow date, unpaid bills held out, and pending invoices kept outside `Safe today` until marked received. Income labels change wording only — all modes use the same even-pace daily calculation.
5. **11 Indian languages + uniform display language:**  
   Supports English, Hindi, Bengali, Marathi, Tamil, Telugu, Odia, Kannada, Malayalam, Urdu (RTL), and Punjabi. Speak in Hindi or mix English + local language — Pocksy normalizes voice & typed entries into the app's **single selected display language** and stages an editable **Confirm & Save** preview before logging.
6. **Honest trust, corrections & data control:**  
   - `Money accounted for` displays `Pending check` until a real baseline balance check exists.
   - Strict **12-digit UTR-only auto-deduplication** (asks before merging same-amount, same-day spends like two ₹20 chais or equal same-day debit/credit transfers).
   - Plain non-AI manual entry, inline edit/delete for entries, profile & account management, JSON/CSV export, and full data deletion from `/settings`.
   - Recurring spend detector + inline SVG cumulative pacing chart (`actual` vs `even pace`).

---

## Sarvam AI Products Used

| Product | Role in Pocksy | Notes |
| :--- | :--- | :--- |
| **Document AI** (`Sarvam Vision`) | Extracts receipt fields + per-field confidence scores (`annotations`) from shared/uploaded screenshots and multi-page PDF bank statements (`transactions` array + `Opening + Credits − Debits = Closing` check). | Verified live on 5/6 UPI apps (Navi, PhonePe, GPay, Paytm, Slice; ~4.6–7.2s). Upload fallback works for BHIM. Includes one-tap **Try sample receipt**. |
| **Saaras v4** | Transcribes/translates voice notes with auto language detection and `translate` / `codemix` modes. | Normalizes mixed English + local-language speech into the chosen uniform display language. |
| **Sarvam 105B** | Structured JSON extraction from voice/typed notes, 1-line resolution summary, and **`Ask Pocksy`** read-only Q&A via V2 tool calling (`POST /v2/chat/completions`). | `105B` never calculates math itself — it invokes deterministic Python tools returning exact `paise` values. |
| **Mayura & Sarvam Translate** | Translates UI strings (SQLite-cached), dynamic briefs, and non-English voice transcripts (`POST /translate`). | Routes 10 Indic + English colloquial/code-mixed strings to `mayura:v1`, and Urdu (`ur-IN`) / longer inputs to `sarvam-translate:v1`. |
| **Bulbul v4-flash** | **`Listen (15s)`** spoken daily brief (`POST /text-to-speech`) in 10 Indic + English languages. | Honest fallback note shown for Urdu (`ur-IN`), which Bulbul does not currently support. |
| **Sarvam Prism** | Fast categorical merchant triage (`POST /v2/systemone`) into `Food / Transport / Bills / Shopping / Study / Health / Other` with confidence gating. | **Never** used in `Buy?` or financial advice. Low confidence prompts the user. |

---

## Verified Real UPI App Share Sheet Matrix

| App | Android Web Share Target | Extraction |
| :--- | :--- | :--- |
| **Navi** | Shown | Amount, direction, UTR, date, account extracted |
| **PhonePe** | Shown | Amount, direction, UTR, date, account extracted |
| **Google Pay** | Shown | Amount, direction, UTR, date, account extracted |
| **Paytm** | Shown | Amount, direction, UTR, date, account extracted |
| **Slice** | Shown | Amount, direction, UTR, date, `slice CC xx3171` extracted |
| **BHIM** | Not shown in Android Share Sheet | Handled via Upload fallback on `/capture` |

---

## Architecture

```mermaid
flowchart LR
  User["Mobile PWA / Browser"] --> Routes["app/routes/* (FastAPI routers)"]
  Routes --> Domain["app/domain/* (Pure Python paise math, zero AI)"]
  Routes --> Services["app/services.py (Orchestration & CSV parser)"]
  Services --> Sarvam["app/sarvam_client.py"]
  Sarvam --> DocAI["Document AI (receipts + PDF statements)"]
  Sarvam --> Saaras["Saaras v4 (STT translate / codemix)"]
  Sarvam --> LLM["Sarvam 105B (extraction + tool-calling Q&A)"]
  Sarvam --> Trans["Mayura / Sarvam Translate (11 languages)"]
  Sarvam --> TTS["Bulbul v4-flash (15s spoken brief)"]
  Sarvam --> Prism["Sarvam Prism (merchant category only)"]
  Routes --> DB["SQLite (data/pocksy.db, WAL)"]
```

### Project Layout

```text
app/
  domain/
    __init__.py      # Exact integer paise parsing & Indian digit formatting
    parsing.py       # UTR, account keys, receipt dates & HH:MM timestamps
    daily_budget.py  # Morning-locked Safe today, bills, Buy? ledger impact
    rules.py         # UTR-only dedupe, self-transfers, Money accounted for
    insights.py      # Worth it? leaks, recurring detector, pacing, spoken brief
  i18n.py            # 11-language registry (incl. Urdu RTL), routing & UI catalog
  db.py              # SQLite schema, non-destructive migrations, ledger queries
  demo_seed.py       # Rich Demo Mode (SBI, UPI Lite, Slice CC, bills, leaks, invoice)
  sarvam_client.py   # Thin async client for all 6 Sarvam AI products
  services.py        # Pipelines, SQLite translation cache, Ask Pocksy tools, CSV parser
  ui.py              # Matte obsidian design system, gauges, SVG pacing chart, RTL
  routes/            # Modular FastAPI routers: onboarding, home, capture, buy, review, ask
  static/            # PWA icons + synthetic sample-receipt.png
  main.py            # Clean app entrypoint mounting routers
scripts/
  smoke_sarvam.py    # CLI smoke test for Sarvam APIs
tests/
  test_domain.py     # Pure domain, i18n routing & client helper tests
  test_integration.py # End-to-end route tests across Demo, bills, Buy?, CSV, staging, Undo
```

---

## Local Setup

Requires Python `3.11+` and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env.local
# Add your SARVAM_API_KEY inside .env.local (never commit it)
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000` and tap **Try Live Demo** to explore pooled accounts, upcoming bills, Slice Card rail handling, `Worth it?` leak analysis, recurring detection, SVG cycle pacing, and the **Try sample receipt** button.

### Run Tests
```bash
uv run pytest -v
```

### Android Share Target (HTTPS via Cloudflare Tunnel)

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

Open the printed `https://*.trycloudflare.com` URL on Android Chrome → **⋮ → Install app**.

---

## Privacy, Tone & Safety Notes

- `SARVAM_API_KEY` stays strictly server-side in `.env.local` (git-ignored).
- Local SQLite databases and uploaded receipts live under `data/` (git-ignored).
- `app/static/sample-receipt.png` is synthetic with zero personal data.
- Strictly factual and non-judgmental copy: no streak-shaming, no guilt alerts, no investment or ranking advice.
