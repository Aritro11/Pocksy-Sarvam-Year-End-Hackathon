<div align="center">

<h1>Pocksy.</h1>
<h3>Your everyday money in one pocket.</h3>
<p>Know what you can spend, stay true to your savings goals, and make more thoughtful money decisions with Pip, your personal finance coach.</p>

<p>
  <a href="https://pocksy.duckdns.org"><strong>Live Demo</strong></a>
  &nbsp;&middot;&nbsp;
  Sarvam Year-End Hackathon &mdash; Track 3 (Save More Money)
</p>

<br />

<img src="docs/images/hero-banner.png" alt="Pocksy Home dashboard and Pip personal finance coach" width="860" />

</div>

---

## How Pocksy works

Pocksy is built around a simple idea: managing money should help you make better decisions **today**, not just analyse what happened yesterday.

Instead of treating tracking as an isolated bookkeeping exercise, Pocksy connects spending limits, savings commitments, upcoming bills, and conversational guidance into one everyday flow:

1. **Capture** — Record spending through voice, text, UPI receipts, or bank statement imports.
2. **Understand** — See account balances, spending patterns, and upcoming obligations in one place.
3. **Plan** — Set spending limits, savings goals, recurring bills, and weekly money promises.
4. **Decide** — Test purchases with **Before you buy** and ask **Pip** for guidance grounded in your real numbers.

---

## What problem it solves

Most expense trackers only tell you where your money *went* last month. That rarely helps when you are deciding whether to spend today.

- **Unclear spending boundaries:** With a fixed salary, allowance, or irregular income, it is hard to know what is actually safe to spend without dipping into upcoming bills or savings.
- **Fragmented tracking:** Everyday spending splits across UPI apps, cash, receipts, and bank statements, making manual logging easy to abandon.
- **Hard-to-maintain commitments:** Savings goals and spending limits are easy to set, but difficult to keep consistently without ongoing visibility and feedback.

Built for students, salaried earners, and freelancers in India who want a calm daily guide instead of a spreadsheet.

---

## What makes it different

- **Adapts to how you earn:** Handles fixed salaries, irregular freelance inflows, and mixed income, with both *save-first* and *overall spending cap* styles.
- **Quick voice logging:** Tap the centre **Speak** button from any screen in any of 11 languages (English + 10 Indian languages). Pocksy stages extracted items for confirmation before saving them to your records.
- **Before you buy:** Check whether a purchase fits your current spending capacity without compromising upcoming bills or savings goals. Choose **Buy**, **Wait** (revisit in two days), or **Skip**.
- **Bank statement import:** Import CSV or PDF statements directly under each account in **Review → Balances**. Pocksy extracts transactions, cleans merchant names, categorises spending, reconciles balances, and helps detect and merge duplicate entries.
- **Permissioned AI coach (Pip):** Pip's agent workflow lets it inspect records, manage transactions, track dues, compare scenarios, and identify patterns in your financial behaviour. You control its access, approve sensitive actions, and review every tool call in an activity log.
- **11 supported languages, including Urdu (RTL):** Full-app translation with curated finance glossaries, numeric-parity checks so amounts never drift, and spoken daily briefs in 10 languages (Urdu is text-only).

---

## App Walkthrough

<div align="center">

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/Landing.jpeg" alt="Pocksy onboarding landing screen" width="280" /><br />
      <strong>Onboarding</strong><br />
      <sub>No bank login required; start with a live demo or your own profile.</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/Quick%20Voice%20Logging.jpeg" alt="Quick voice logging bottom sheet" width="280" /><br />
      <strong>Quick voice logging</strong><br />
      <sub>Auto-detects 11 languages from the centre Speak button on any screen.</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/Transactions.jpeg" alt="Transactions history screen" width="280" /><br />
      <strong>Transactions</strong><br />
      <sub>Daily grouping, search, and category icons across accounts.</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/Account%20Balances.jpeg" alt="Account balances and statement import screen" width="280" /><br />
      <strong>Balances &amp; statement import</strong><br />
      <sub>Per-account reconciliation with direct CSV/PDF import triggers.</sub>
    </td>
  </tr>
</table>

</div>

---

## Architecture

Pocksy uses server-rendered HTML, vanilla CSS/JS, FastAPI, and SQLite (WAL mode) — no frontend framework or build step.

```mermaid
flowchart TB
    subgraph Client["Client (Browser / Installable PWA)"]
        UI["HTML / CSS / JS + Audio Capture"]
    end

    subgraph Server["Backend (FastAPI + Caddy in prod)"]
        R["HTTP Routers & Middleware (CSRF Origin check, i18n)"]
        Svc["Extraction & Agent Services (Pip 30 tools, pypdf pre-flight)"]
    end

    subgraph Core["Deterministic Domain Layer"]
        D["Python Budget & Rules Engine (integer-paise arithmetic)"]
    end

    subgraph Data["Server-side Persistence"]
        DB[("SQLite (WAL mode)")]
        FS["Uploads Dir (receipts)"]
    end

    subgraph External["External AI (Sarvam APIs)"]
        S["Document AI · Saaras v4 · Sarvam 105B · Mayura / Translate · Bulbul v4-flash · Prism"]
    end

    UI -->|"HTML / Form / Audio / Files"| R
    R --> Svc
    R --> D
    Svc --> D
    Svc <-->|"HTTPS API"| S
    D --> DB
    Svc --> DB
    Svc --> FS
```

### Sarvam AI Stack

| Product / Model | Role in Pocksy |
| :--- | :--- |
| **Document AI** | Extracts receipt fields (with confidence scores) and multi-page PDF bank statements. |
| **Saaras v4** | Transcribes voice logs and voice questions with automatic language detection. |
| **Sarvam 105B** | Parses typed/voice entries into structured items and powers Pip's 30-tool agent workflow. |
| **Mayura** & **Sarvam Translate** | Translates UI copy across 11 languages (`ur-IN` and text `>950` chars use `sarvam-translate:v1`; others use `mayura:v1`). |
| **Bulbul v4-flash** | Reads daily briefs and Pip answers aloud in 10 languages. |
| **Sarvam Prism** | Assists merchant category triage and near-miss duplicate/self-transfer hints. |

Sarvam's language and speech models form a central part of Pocksy's interaction layer, allowing users to capture financial activity through natural speech, interact with Pip, and access spoken financial summaries across supported Indian languages.

### Testing and Evaluation

- **Automated test suite:** 53 passing tests covering integer-paise arithmetic, application workflows, and selected safety guards.
- **Pip tool-calling evaluation:** 30 passing cases across five language categories (`en`, `hing`, `hi`, `bn`, `ta`) against live `sarvam-105b` (`temperature=0.2`, `reasoning_effort="low"`).

```bash
uv run python scripts/eval_pip_tools.py --dry-run
uv run python scripts/eval_pip_tools.py --live
```

### Known limitations

- No live bank connectivity or Account Aggregator integration; balances are updated through manual edits and statement imports.
- Spoken Urdu summaries are unavailable because the current Bulbul integration does not support the required TTS output.
- Some server-generated summary fragments still appear in English inside non-English views.
- PDF password unlocking happens in memory per upload; passwords are never stored.

---

## Setup

Requires Python `3.11+` and [`uv`](https://docs.astral.sh/uv/) (or Docker).

### Local development

```bash
git clone https://github.com/Aritro11/Pocksy-Sarvam-Year-End-Hackathon.git
cd Pocksy-Sarvam-Year-End-Hackathon
uv sync
cp .env.example .env.local
```

Add your `SARVAM_API_KEY` to `.env.local`. Pocksy's own IP-based application rate limit has no cap on localhost during development; non-local IPs default to `50/day` via `POCKSY_DAILY_IP_LIMIT` (this is separate from any quotas or rate limits imposed by Sarvam's API).

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000`. Run tests with:

```bash
uv run pytest -q
```

### Mobile PWA preview (HTTPS)

For home-screen install and Android Share Target, expose your local server over HTTPS:

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

### Docker Compose

Runs as a non-root container behind Caddy 2 with automatic TLS, `zstd`/`gzip`, and a `12MB` request body limit.

```bash
cp .env.example .env
# Set SARVAM_API_KEY and POCKSY_DOMAIN in .env
docker compose up -d --build
```

---

## Privacy & Security

### Session and data ownership
- Profiles are tied to an `HttpOnly`, `SameSite=Lax` cookie (`pocksy_sid`, 1-year max age, `Secure` over HTTPS), with no account password or bank login required.
- Closing a browser tab does **not** erase your data — it remains in SQLite on the server. However, there is currently no username/password login or recovery flow; clearing browser cookies or switching devices starts a new session and cannot re-attach to the previous profile.

### Data export and deletion
- Export profile data as JSON or CSV from `/settings`.
- Selecting **Delete all data** unlinks profile-owned receipt files referenced by `capture_jobs` under `data/uploads/`, deletes the `profiles` row (cascading to profile-scoped tables), removes the active `sessions` row, and clears the `pocksy_sid` cookie.
- The shared global UI translation cache is retained because it stores static UI strings only, not user financial data.

### PDF and document processing
- Password-protected PDFs and passwords are read in memory (`io.BytesIO`), decrypted, and optionally page-sliced via `pypdf`. Passwords are never stored, logged, or forwarded to external APIs.
- The unlocked PDF bytes are transmitted over HTTPS to Sarvam Document AI (`https://api.sarvam.ai/doc-ai/v1/job/extract`) for table extraction and are **not** persisted to disk.
- Extracted transaction rows (without Page 1 KYC/customer headers) are stored temporarily in `statement_import_jobs.result_json` for user review until committed or discarded; confirmed transactions are saved to the relevant account.
- The bundled sample receipt (`app/static/sample-receipt.png`) is synthetic, and debug payloads redact presigned URLs and credential metadata.

### Security controls
- **CSRF protection:** On `POST`, `PUT`, `PATCH`, and `DELETE` requests, if an `Origin` header is present, its host must match `X-Forwarded-Host` / `Host` (otherwise FastAPI returns `403`). Requests without an `Origin` header rely on `SameSite=Lax` cookie semantics.
- **Production vs local headers:** In Docker deployments, `Caddyfile` enforces TLS, a `12MB` request body limit, `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and a `Content-Security-Policy` (which permits `'unsafe-inline'` scripts/styles for the server-rendered frontend). Those headers are not applied automatically during bare local `uvicorn` dev runs.
- **Hardened defaults:** OpenAPI/docs routes stay disabled unless `POCKSY_ENABLE_DOCS=1`, the Docker image runs as non-root (`appuser`), and local databases and uploads under `data/` are git-ignored.
- **Advice boundary:** Pocksy and Pip avoid streak-shaming and do not recommend stocks, crypto, mutual funds, or loans.

---

## Acknowledgements

- **[Sarvam AI](https://www.sarvam.ai/)** — for the hackathon platform, APIs, and AI credits that power Pocksy's voice, vision, translation, speech, and agent stack.
