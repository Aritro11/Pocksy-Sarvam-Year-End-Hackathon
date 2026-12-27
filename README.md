# Pocksy

**A smarter way of managing finance pockets.**  

Mobile-first PWA built with Python, FastAPI, SQLite, and Sarvam AI for Track 3 (*Save More Money*) of the Sarvam Year-End Hackathon. It helps people track spending, stick to savings promises, and make calmer day-to-day money decisions.

>**Live demo:** https://pocksy.duckdns.org 
---

## Key Features

### Tailored logic for different income streams
Whether you get a regular salary, earn unpredictably from freelance work, or have a mix of both, Pocksy adjusts its budget math to match. If money arrives on a set date, it spreads what you have until the next payday; if your income is uneven, it helps you stretch your current cash over as many days as you choose. You can also save the way you prefer — put money aside first and spend what is left, or set one overall spending limit (including bills) and stay under it.

### Quick voice-based logging
Speak in any of 11 Indian languages or mixed English from the default **Voice** tab, with automatic language detection and no extra dropdowns. Pocksy extracts each item and shows an editable preview before anything hits the ledger.

### Personal agent (Pip)
Pip is a minimal chat coach that supports both text and voice, remembers durable preferences, and can read, log, edit, or delete single entries. Users can control access to sensitive data with layered permissions, approve or reject agent actions, and audit every action in a simple or detailed/JSON activity log. Users can also use Pip for planning a big purchase and for general personal finance advice.

### Promises, goals & reminders
Set structured promises (category limits, count limits with retry-before-ease step-down, staying under budget, savings targets, or daily habits) and mark surprise expenses as `One-off` so they skip habit rules while still updating real balances. Manage multiple savings goals and planned buys at once, and get calm, rule-based Home reminders with a 7-day snooze and one-tap repeat chips.

### Before you buy & Worth it? insights
Test any purchase against today's budget, tomorrow's estimate, bills, and savings goals before paying, then choose **Buy**, **Wait** (revisit in 2 days), or **Skip**. Tag past spends as worth it or not to surface leaks, spot repeat bills, and check spending pace over time.

### Receipts, statements & 11 languages
Scan UPI screenshots or PDFs (verified on Navi, PhonePe, Google Pay, Paytm, and Slice; upload fallback for BHIM) or import CSV/PDF bank statements with exact duplicate merging. Full-app translation covers 11 Indian languages (including Urdu RTL), backed by a shared global SQLite cache so translations stay consistent across users and turns.

---

## Sarvam Products Used

Internal model names are kept in documentation and code; the user-facing UI stays plain and jargon-free.

| Product | Role in Pocksy | Guardrail |
| :--- | :--- | :--- |
| **Document AI** | Extracts receipt fields with confidence scores and multi-page PDF bank statements. | Checks statement totals (`opening + credits − debits = closing`); stages low-confidence/pending receipts for confirmation. |
| **Saaras v4** | Transcribes voice logs and voice questions with automatic language detection. | Stages parsed items for review before saving. |
| **Sarvam 105B** | Parses typed/voice entries into structured items and powers Pip's multi-step tool calling. | Never computes rupee math itself; all numbers come from deterministic Python tools. |
| **Mayura & Sarvam Translate** | Translates UI copy across 11 languages (`formal` mode for native script; `sarvam-translate:v1` for Urdu/Odia/long text). | Global first-write-wins SQLite cache, `{placeholder}` validation, brand-term glossary, and skips `₹`+digit strings so amounts never change. |
| **Bulbul v4-flash** | Reads the daily brief and Pip replies aloud in 10 Indic languages and English. | Shows an honest text-only notice for Urdu (`ur-IN`), which is not supported by TTS. |
| **Sarvam Prism** | Assists merchant category triage and near-miss duplicate/self-transfer hints. | Never used in `Buy?`, balances, or financial advice; never auto-merges without user confirmation. |

---

## Installation

Requires Python `3.11+` and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env.local
# Add your SARVAM_API_KEY inside .env.local
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000`. Run tests anytime with:

```bash
uv run pytest -q
```

To install on Android with Share Target support over HTTPS:

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

---

## Privacy

- Local SQLite databases (`data/pocksy.db`) and uploaded receipts under `data/` are git-ignored.
- Profiles are linked to the browser session cookie; users can export their data as JSON or CSV, manage accounts, or permanently delete all data from `/settings`.
- The built-in sample receipt (`app/static/sample-receipt.png`) is synthetic and contains no personal data.
- Receipt debug JSON redacts presigned URLs and credential metadata.
- Pocksy and Pip keep copy factual and non-judgmental: no streak-shaming, and no stock, crypto, mutual fund, or loan advice.
