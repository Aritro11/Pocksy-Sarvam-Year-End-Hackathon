# Pocksy Design System (`DESIGN.md`)

Single source of truth for Pocksy's UI tokens, components, layout geometry, motion, copy, and Android-first accessibility rules. Code tokens in `app/static/app.css` must match this document.

---

## 1. Product Direction

- **Concept:** A calm, everyday pocket passbook for Indian phones — crisp paper ground, legible ink, one confident number per screen, and Indic-ready typography.
- **Target qualities:** Calm · Legible (Latin + 10 Indic scripts incl. Urdu RTL) · Tactile-yet-flat.
- **Anti-qualities:** No fintech neon/gradients · No nested card-inside-card boxes · No narrating subtitles or filler copy.
- **Reference principles:**
  - *Indian UPI apps (GPay / BHIM):* Familiar 4-column thumb-friendly action rows on Home.
  - *Classic passbook / editorial ledger:* Open typographic hierarchy, hairline horizontal rules, tabular numerals, zero decorative clutter.
  - *Focused chat tools (Claude / ChatGPT):* Minimal chrome on Pip with sticky action bar and calm approval cards.

---

## 2. Color Roles

Restrained **paper + ink + single indigo signal**. Color never conveys state alone (always paired with text, dot/icon, or label).

| Token | Hex | Role | Contrast Notes |
|---|---|---|---|
| `--sf` | `#fcfcfc` | App ground / page paper | — |
| `--sf-white` | `#ffffff` | Card, sheet, input, nav surface | — |
| `--sf-2` | `#f4f5f8` | Subtle hover / muted row / tab rail | — |
| `--st` | `#e4e6ed` | Decorative hairline divider & card border | Decorative only (1.25:1) |
| `--st-2` | `#eef0f5` | Inner row divider | Decorative only |
| `--st-strong` | `#cfd3de` | Subtle resting container edge (non-essential) | 1.50:1 on white — decorative only |
| `--st-control` | `#8b90a0` | Identifiable input/select/focus control border | ≥ 3.2:1 on white (WCAG 1.4.11) |
| `--tx` | `#161822` | Primary ink, headlines, amounts | **17.23:1** on `--sf` |
| `--tx-2` | `#404352` | Body copy, secondary labels | **9.55:1** on `--sf` |
| `--tx-3` | `#5d6172` | Muted metadata, captions, timestamps | **5.99:1** on `--sf` · **5.64:1** on `--sf-2` |
| `--accent` | `#393cc1` | Primary brand action, active tab, meter fill | **8.11:1** white on accent |
| `--accent-soft` | `#eef0fc` | Active row tint, subtle chip fill | **7.14:1** accent on soft |
| `--pos` | `#2f6b2f` | On track, kept, income credit | **6.43:1** on white · **5.82:1** on soft |
| `--pos-soft` | `#edf6ed` | Subtle positive badge background | — |
| `--warn` | `#b84f0a` | Over limit, near cap, needs review | **5.05:1** on white · **4.56:1** on soft |
| `--warn-soft` | `#fef1e8` | Warning callout background | — |
| `--err` | `#b81514` | Destructive action, active recording | **6.66:1** on white · **5.82:1** on soft |
| `--err-soft` | `#fdeceb` | Error banner background | — |

**Removed decorative residue:** No top orange-to-indigo `.horizon-aura` radial wash on interior pages, no SVG print grain, no `MANDALA_SVG` watermarks, and no pastel `.twilight-card` gradients.

---

## 3. Typography & Font Performance

- **Webfonts loaded (Google Fonts, `display=swap`):**
  - `Newsreader` (400, 500) — strictly for page `<h1>` titles and hero figures.
  - `Plus Jakarta Sans` (400, 500, 600, 700) — UI, body, labels, buttons.
  - `IBM Plex Mono` (400, 500) — tabular numerals, dates, and short kickers only.
- **Indic & RTL rendering:** Use **Android system Indic fallbacks** (`Noto Sans Devanagari`, `Noto Sans Bengali`, `Noto Sans Tamil`, `Noto Sans Telugu`, `Noto Sans Oriya`, `Noto Sans Kannada`, `Noto Sans Malayalam`, `Noto Sans Gurmukhi`, `Noto Nastaliq Urdu`) without shipping 10 extra remote webfonts — keeps mobile LCP fast while rendering crisply on Android.

| Role | Size | Weight | Line-height | Usage |
|---|---|---|---|---|
| `hero` | `44px` | `500` | `1.06` | Home safe-limit figure (`₹X`) |
| `stat-lg` | `32px` | `500` | `1.10` | Plan saved total, Buy? impact figure |
| `h1` | `26px` | `500` | `1.15` | Page titles (consistent on every screen) |
| `h2` | `16px` | `600` | `1.30` | Section headings |
| `body` | `14px` | `400` | `1.50` | Primary prose, inputs, chat messages |
| `label` | `13px` | `600` | `1.35` | Row titles, buttons, form labels |
| `meta` | `12px` | `400` | `1.40` | Sub-lines, due dates, helper constraints (**hard floor for body/meta copy**) |
| `kicker` | `11px` | `500` | `1.20` | Uppercase short kicker (`SAFE TODAY`, `BALANCE CHECK`) & bottom-nav label |

**Rules:**
- Minimum readable size for metadata and Indic text is **`12px`** (no `9px`–`10.5px` micro-labels).
- All rupee figures use `font-variant-numeric: lining-nums tabular-nums`.
- Never put serif display fonts inside buttons.

---

## 4. Spacing, Radii & Control Sizes

**Spacing scale (closed):** `4, 8, 12, 16, 20, 24, 32px`  
**Radii (closed):**
- `--r-sm`: `8px` (compact buttons, tags, inputs)
- `--r-md`: `12px` (grouped tiles, callouts, banners)
- `--r-card`: `16px` (white bordered cards, status sheets)
- `--r-pill`: `9999px` (primary CTA, segmented tabs, nav capsule, circular icons)

**Control heights (closed):**
- `sm`: `32px` (compact row actions, chips, inline inputs)
- `md`: `40px` (search inputs, segmented tabs, secondary row buttons)
- `lg`: `48px` (primary form submit CTA, text inputs, minimum comfortable touch target)

**Android touch ergonomics (hit targets):**
- **Target minimum `48 × 48px` hit area** for all primary controls, icon buttons (avatar, audio brief, drawer close, center Mic), nav tabs, and standalone row links.
- Compact visual controls (`sm: 32px` chips, text actions like `Skip`/`Remove`, `5-star` rating buttons, checkboxes) must expand their tap target via padding or a transparent pseudo-element (`min-height: 44–48px` hit zone) with ≥ `8px` spacing between adjacent destructive/opposing actions so thumbs don't mis-tap.

**Responsive mobile matrix (`320px`–`432px` + desktop frame):**
- Validate at **`320`, `360`, `375`, `390`, `412`, and `432px`** widths (plus `1280px` desktop centered frame).
- Zero horizontal scroll at `320px` (allow 4-column tile labels like `Transactions` and `5-star` rows to wrap/reflow cleanly rather than clipping).
- Single column, centered at `max-width: 480px` on wide screens.
- Horizontal page padding: `16px` (`12px` permitted at `<= 340px`).

**Android PWA & virtual keyboard:**
- Viewport meta should include `viewport-fit=cover, interactive-widget=resizes-content` so Android Chrome shrinks the viewport cleanly above the soft keyboard (critical for Pip chat composer & forms).
- Respect safe areas on **all fixed/edge elements**: `env(safe-area-inset-top)` on topbar/drawer/Pip sticky bar, and `env(safe-area-inset-bottom)` on bottom nav, Pip composer, and Voice sheet.
- Use `min-height: 100dvh`, `overscroll-behavior-y: contain`, and `scroll-padding-bottom` matching the floating bar height (`104px` standard, `204px` Pip) so focused inputs never hide behind fixed chrome.
- Fixed overlays (Profile Drawer, Voice Sheet, Bottom Nav) stay constrained inside the `480px` centered frame.

---

## 5. Layout & Navigation Architecture

### Primary Bottom Bar (5 slots)
`Home` (`/`) · `Plan` (`/plan`) · **Mic (`#globalVoiceBtn`)** · `Review` (`/review`) · `Pip` (`/ask`)

### Consistent Sub-page Back Navigation
Every non-tab page (`/logs`, `/dues`, `/buy`, `/buy/confirm`, `/settings`, `/ask/settings`, `/ask/activity`, `/transactions/{id}/edit`, `/capture/stage/{id}`, `/receipts/{job_id}`) renders a consistent topbar `‹ Back` link on the left (48×48 hit target) targeting its logical parent — never relying solely on browser Back.

### Screen Differentiation (Avoid Repetitive Templates)
Each primary tab has a distinct structural archetype matching its job:
- **Home (`/`):** Glance & act — open limit hero, 2×4 thumb-action matrix, single compact status sheet, 3 recent items.
- **Plan (`/plan`):** Commit & adjust — monthly saved/consistency summary + segmented tabs (`Goals` · `Promises` · `Recurring`) + separated interactive item cards.
- **Capture (`/capture`):** Fast input — minimal header + segmented input modes (`Type` · `Receipt` · `Income`), single primary form or dropzone per pane.
- **Review (`/review`):** Inspect & verify — diagnostic ring bar / pacing chart / 5-star rating rows (data-dense, analytical).
- **Pip (`/ask`):** Conversation — full-height sticky action bar + scrollable chat thread + pinned quick-prompt strip & composer.

### Canonical Vocabulary
| Concept | UI Label | Route |
|---|---|---|
| Full searchable history | `Transactions` | `/logs` |
| Recent Home preview | `Recent` (with `See all ›`) | `/` |
| Checking/updating balances & statement import | `Balances` (via `Accounts` tile) | `/review?tab=balances` |
| Managing/adding/deleting accounts | `Accounts` | `/settings` |
| Manual fixed monthly commitments | `Recurring` | `/plan?tab=recurring` |
| Auto-detected repeat expenses | `Repeat spends` | `/review?tab=insights` |
| Lent/borrowed ledger | `Dues` | `/dues` |

### Open-Editorial Screen Pattern
1. **Topbar:** Brand mark (`Pocksy.`) · Language selector · Avatar button (opens centered Profile Drawer).
2. **Hero / Summary Zone:** Open on `--sf` paper with a `1px solid var(--st)` bottom rule — no filled box wrapper.
3. **Content Zone:** Either hairline-divided flat rows (`.flat-list`) or crisp single-layer white bordered cards (`.card`). **Never nest cards inside cards.**
4. **Add / Edit Forms:** Tucked behind a single collapsible `+ Add ...` trigger on list pages; persistent `<label>` above every field.

---

## 6. Motion & Interaction

- **Tempo:** Crisp and grounded — zero bouncy/sluggish curves.
- **Tokens:**
  - `--ease: cubic-bezier(0.2, 0, 0, 1)`
  - `--t-fast: 110ms` (press compression, hover fill)
  - `--t-med: 180ms` (tab/drawer/sheet transitions)
  - `--t-slow: 280ms` (meter fill changes, progress updates)
- **Press feedback:** Primary buttons and tiles respond immediately (`transform: scale(0.97)` in `≤ 90ms`).
- **Reduced motion:** `@media (prefers-reduced-motion: reduce)` must disable all spatial transitions and keyframe animations (including voice-sheet rings, wave bars, and pulsing nav button) while keeping active states legible via color/label.

---

## 7. Copy, States & Android/Indic Rules

- **Information test:** Delete any subtitle, helper line, or caption that only restates the heading or label. Keep only facts, consequences, constraints, and recovery hints.
- **Empty states:** Always state what is missing in 1 short line + 1 clear next action button/link (never dead prose).
- **Error / loading states:** Preserve entered values on validation failure; show the exact reason and retry path; never disguise a failed request as an empty list.
- **File uploads:** Single centered dropzone (`accept` types listed plainly), selected filename preview, and clear disabled/processing feedback.
- **Indic & RTL safety:** No fixed pixel widths on buttons/pills that clip longer Hindi/Bengali/Tamil/Odia strings. Test `dir="rtl"` (Urdu) alignment on topbar, rows, and chevrons.
- **Privacy / AI transparency:** Never show internal Sarvam model names in user-facing UI. All currency math stays deterministic integer `paise`.
