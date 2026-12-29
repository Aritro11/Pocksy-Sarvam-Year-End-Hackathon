"""Sarvam-powered extraction, translation caching, Ask Pocksy tool calling & statement import services.

Zero AI is ever used for financial arithmetic or 'Before you buy'.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import sqlite3
from typing import Any

from app.db import (
    get_money_accounted_for,
    get_or_lock_today_snapshot,
    get_unpaid_bills_before_inflow,
    get_week_start_iso,
    load_tx_facts,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import format_before_you_buy
from app.domain.insights import (
    compute_category_totals,
    compute_pacing_series,
    compute_promise_progress,
    compute_worth_it_summary,
    detect_recurring_spends,
)
from app.domain.parsing import extract_utr, parse_receipt_datetime, parse_receipt_datetime_checked
from app.domain.rules import name_match_level
from app.i18n import (
    ASK_TEMPLATES_EN,
    UI_EN,
    fill_ask_template,
    get_cached_translation,
    get_lang_spec,
    normalize_lang_code,
    put_cached_translation,
)
from app.sarvam_client import (
    chat_with_tools_105b,
    check_duplicate_prism,
    check_self_transfer_prism,
    classify_merchant_category_prism,
    extract_structured_text,
    transcribe_voice_note,
    translate_text_api,
)

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_VALID_CATS = {"Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other"}


def _extract_json_object(content: str) -> dict[str, Any] | None:
    text = content.strip()
    m = _JSON_BLOCK_RE.search(text)
    if m:
        text = m.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _read_chat_content(api_resp: dict[str, Any]) -> str:
    data = api_resp.get("data") or {}
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "")


async def translate_and_cache(
    conn: sqlite3.Connection,
    text: str,
    *,
    target_lang: str,
    source_lang: str = "en-IN",
    has_key: bool = True,
) -> str:
    """Translate text into target_lang with persistent SQLite caching."""
    clean = (text or "").strip()
    norm_tgt = normalize_lang_code(target_lang)
    if not clean or norm_tgt == source_lang:
        return clean
    cached = get_cached_translation(conn, source_lang, norm_tgt, clean)
    if cached:
        return cached
    if not has_key:
        return clean
    res = await translate_text_api(clean, target_language_code=norm_tgt, source_language_code=source_lang)
    if res.get("ok") and res.get("translated_text"):
        translated = str(res["translated_text"])
        put_cached_translation(conn, source_lang, norm_tgt, clean, translated, str(res.get("model") or "translate"))
        conn.commit()
        return translated
    return clean


async def _warm_string_list(
    conn: sqlite3.Connection,
    strings: list[str],
    target_lang: str,
    *,
    has_key: bool,
) -> int:
    norm_tgt = normalize_lang_code(target_lang)
    if norm_tgt == "en-IN" or not has_key:
        return 0
    missing = [val for val in strings if get_cached_translation(conn, "en-IN", norm_tgt, val) is None]
    if not missing:
        return 0
    sem = asyncio.Semaphore(3)

    async def _one(src: str) -> tuple[str, str, str] | None:
        async with sem:
            for attempt in range(3):
                try:
                    res = await asyncio.wait_for(
                        translate_text_api(src, target_language_code=norm_tgt, source_language_code="en-IN"),
                        timeout=12.0,
                    )
                except Exception:  # noqa: BLE001
                    res = {"ok": False}
                if res.get("ok") and res.get("translated_text"):
                    return (src, str(res["translated_text"]), str(res.get("model") or "translate"))
                if attempt < 2:
                    await asyncio.sleep(0.6 * (attempt + 1))
            return None

    stored = 0
    tasks = [asyncio.create_task(_one(s)) for s in missing]
    try:
        for fut in asyncio.as_completed(tasks):
            item = await fut
            if isinstance(item, tuple) and len(item) == 3:
                src_txt, tr_txt, model_name = item
                req = set(re.findall(r"\{[a-z_]+\}", src_txt))
                if req and set(re.findall(r"\{[^}]+\}", tr_txt)) != req:
                    continue
                put_cached_translation(conn, "en-IN", norm_tgt, src_txt, tr_txt, model_name)
                conn.commit()
                stored += 1
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
    return stored


async def warm_ask_templates(conn: sqlite3.Connection, target_lang: str, *, has_key: bool) -> int:
    """Translate and SQLite-cache missing Ask Pocksy templates for non-English languages."""
    return await _warm_string_list(conn, list(ASK_TEMPLATES_EN.values()), target_lang, has_key=has_key)


async def warm_ui_translations(conn: sqlite3.Connection, target_lang: str, *, has_key: bool) -> int:
    """Translate and SQLite-cache missing UI strings for non-English languages.

    Prioritizes onboarding landing keys first so the initial screen renders translated immediately,
    and saves every string to the global SQLite cache as soon as it finishes.
    """
    priority = [
        UI_EN["onb_headline"],
        UI_EN["onb_audience"],
        UI_EN["onb_try_demo"],
        UI_EN["onb_start_fresh"],
        UI_EN["tagline"],
    ]
    unique_ui = list(dict.fromkeys([*priority, *UI_EN.values()]))
    return await _warm_string_list(conn, unique_ui, target_lang, has_key=has_key)


async def parse_text_entries_with_105b(
    raw_text: str,
    *,
    fallback_date_iso: str,
    display_lang: str = "en-IN",
) -> list[dict[str, Any]]:
    """Extract 1+ structured transactions and normalize payee names into uniform display_lang."""
    spec = get_lang_spec(display_lang)
    lang_directive = (
        f"Write every 'payee' label strictly in {spec.name} ({spec.native}) so the ledger displays in one uniform language. "
        "Keep digits in standard Arabic numerals (0-9). "
    )
    system_prompt = (
        f"Today's date is {fallback_date_iso}. Extract every spend or received money item from the user text "
        "(which may be Hindi, Hinglish, English, or any mixed Indian language). "
        f"{lang_directive}"
        "Return ONLY valid JSON with key 'items' containing an array of objects with keys: "
        "payee (short string in target language), amount_inr (string digits with optional decimal, no symbol), "
        "direction ('debit' or 'credit'), category ('Food'|'Transport'|'Bills'|'Shopping'|'Study'|'Health'|'Other'), "
        "rail ('upi'|'cash'|'card'|'upi_lite'|'unknown'), date_iso (YYYY-MM-DD). "
        "Do NOT include prose, advice, or probabilities."
    )
    resp = await extract_structured_text(raw_text, system_prompt)
    if not resp.get("ok"):
        return []
    content = _read_chat_content(resp)
    obj = _extract_json_object(content)
    if not obj or not isinstance(obj.get("items"), list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in obj["items"]:
        if not isinstance(item, dict):
            continue
        paise = parse_inr_to_paise(item.get("amount_inr"))
        if not paise or paise <= 0:
            continue
        direction = str(item.get("direction") or "debit").lower()
        if direction not in {"debit", "credit"}:
            direction = "debit"
        date_val = str(item.get("date_iso") or fallback_date_iso)
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_val):
            date_val = fallback_date_iso
        cat = str(item.get("category") or "Other").strip()
        if cat not in _VALID_CATS:
            cat = "Other"
        cleaned.append(
            {
                "payee": str(item.get("payee") or "Quick entry").strip()[:80],
                "amount_paise": paise,
                "direction": direction,
                "category": cat,
                "rail": str(item.get("rail") or "unknown").strip().lower(),
                "date_iso": date_val,
            }
        )
    return cleaned


async def summarize_resolution_with_105b(resolution_text: str, *, display_lang: str = "en-IN") -> str:
    """Turn a user's one-line resolution into a short, neutral goal label using Sarvam 105B."""
    clean = resolution_text.strip()
    if not clean:
        return ""
    spec = get_lang_spec(display_lang)
    system_prompt = (
        f"Summarize the user's one-line money resolution into a concise neutral goal label of 4 to 9 words in {spec.name}. "
        "Return ONLY valid JSON: {\"goal\": \"...\"}. No advice, no exclamation marks, no extra keys."
    )
    resp = await extract_structured_text(clean, system_prompt)
    if not resp.get("ok"):
        return clean[:80]
    obj = _extract_json_object(_read_chat_content(resp))
    goal = str((obj or {}).get("goal") or "").strip()
    return goal[:80] if goal else clean[:80]


async def transcribe_and_extract_voice(
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    *,
    fallback_date_iso: str,
    display_lang: str = "en-IN",
    spoken_lang: str = "unknown",
) -> dict[str, Any]:
    """Run Saaras v4 STT -> uniform display_lang normalization -> Sarvam 105B extraction.

    Fixes mixed-language logging: when display_lang is English, Saaras runs mode='translate'
    so spoken Hindi/Bengali/Tamil/code-mixed audio always logs cleanly in English.
    For non-English display_lang, Saaras uses mode='codemix' and Sarvam Translate/105B normalizes output.
    """
    norm_display = normalize_lang_code(display_lang)
    stt_mode = "translate" if norm_display == "en-IN" else "codemix"
    saaras_lang = "unknown" if not spoken_lang or spoken_lang == "unknown" else get_lang_spec(spoken_lang).saaras_code

    stt = await transcribe_voice_note(
        audio_bytes,
        filename,
        content_type,
        language_code=saaras_lang,
        mode=stt_mode,
    )
    if not stt.get("ok"):
        return {
            "ok": False,
            "stage": "saaras",
            "error": stt.get("error", "Transcription failed."),
            "transcript": "",
        }
    data = stt.get("data") or {}
    raw_transcript = str(data.get("transcript") or data.get("text") or "").strip()
    detected_lang = str(data.get("language_code") or spoken_lang or "unknown")
    if not raw_transcript:
        return {"ok": False, "stage": "saaras_empty", "error": "No speech detected. Try again closer to the mic.", "transcript": ""}

    normalized_text = raw_transcript
    if norm_display != "en-IN":
        tr = await translate_text_api(
            raw_transcript,
            target_language_code=norm_display,
            source_language_code="auto",
        )
        if tr.get("ok") and tr.get("translated_text"):
            normalized_text = str(tr["translated_text"])

    items = await parse_text_entries_with_105b(
        normalized_text,
        fallback_date_iso=fallback_date_iso,
        display_lang=norm_display,
    )
    return {
        "ok": True,
        "transcript": normalized_text,
        "raw_transcript": raw_transcript,
        "detected_lang": detected_lang,
        "stt_mode": stt_mode,
        "stt_elapsed_sec": stt.get("elapsed_sec"),
        "items": items,
    }


async def suggest_category_with_prism(payee: str, note: str = "") -> tuple[str, float, bool]:
    """Auto-apply Prism category above a high confidence threshold (0.70); otherwise ask the user."""
    res = await classify_merchant_category_prism(payee, note)
    if not res.get("ok"):
        return ("Other", 0.0, False)
    cat = str(res.get("category") or "Other")
    conf = float(res.get("confidence") or 0.0)
    if cat == "Other" or conf < 0.70:
        return (cat, conf, True)
    return (cat, conf, False)


async def evaluate_prism_tx_checks(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    *,
    date_iso: str,
    amount_paise: int,
    direction: str,
    payee: str,
    source: str,
    tx_time_hhmm: str | None = None,
    has_key: bool = True,
) -> dict[str, Any]:
    """Apply Prism checks for near-miss self-transfers and ambiguous duplicates.

    - Exact name rule: always ask, regardless of Prism.
    - Partial name match (e.g. 'A HALDER'): call Prism; ask when self_prob >= 0.55.
    - No name token match: skip Prism and treat as spending.
    - Duplicates: NEVER auto-merge; attach 'Looks like two separate payments' hint only when Prism is confident (>= 0.80).
    """
    out: dict[str, Any] = {"extra_review_reason": None, "prism_dup_hint": None, "self_prob": None}
    if not has_key:
        return out

    if direction == "debit":
        match_lvl = name_match_level(payee, str(profile["user_name"] or ""))
        if match_lvl == "exact":
            out["extra_review_reason"] = "possible_self_transfer"
        elif match_lvl == "partial":
            res = await check_self_transfer_prism(payee, str(profile["user_name"] or ""))
            if res.get("ok"):
                prob = float(res.get("self_prob") or 0.0)
                out["self_prob"] = prob
                if prob >= 0.55:
                    out["extra_review_reason"] = "possible_self_transfer"

    same_amt_rows = conn.execute(
        """
        SELECT id, payee, source, tx_time_hhmm, utr
        FROM transactions
        WHERE profile_id = ? AND date_iso = ? AND amount_paise = ? AND direction = ?
        ORDER BY created_at DESC LIMIT 3
        """,
        (profile["id"], date_iso, amount_paise, direction),
    ).fetchall()
    if same_amt_rows:
        peer = same_amt_rows[0]
        dup_res = await check_duplicate_prism(
            {"amount": format_inr(amount_paise), "date": date_iso, "payee": str(peer["payee"]), "source": str(peer["source"]), "time": peer["tx_time_hhmm"]},
            {"amount": format_inr(amount_paise), "date": date_iso, "payee": payee, "source": source, "time": tx_time_hhmm},
        )
        if dup_res.get("ok") and float(dup_res.get("separate_prob") or 0.0) >= 0.80:
            out["prism_dup_hint"] = "Looks like two separate payments"
    return out


# ---------------------------------------------------------------------------
# Ask Pocksy — Read-only Tool-Calling Q&A (Sarvam 105B never does math!)
# ---------------------------------------------------------------------------

ASK_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_safe_today_breakdown",
            "description": "Get exact Safe today allowance, spent today, tomorrow preview, pooled balance, Set aside, unpaid bills, unbilled card spends, and reconciliation status.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_category_totals",
            "description": "Get exact spending totals grouped by category for the last N days. Optionally filter to a single category (Food, Transport, Bills, Shopping, Study, Health, Other).",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Lookback window in days (e.g. 7, 14, 30)."},
                    "category": {"type": "string", "description": "Optional single category filter (Food, Transport, Bills, Shopping, Study, Health, Other)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_goal_progress",
            "description": "Get the user's current savings goal target, Set aside progress, percentage complete, target date, and resolution text.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_promise_status",
            "description": "Get the user's active weekly habit promise and factual progress count since the start of the week.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_worth_it_summary",
            "description": "Get exact total and breakdown of expenses marked 'Not worth it' by the user.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recurring_spends",
            "description": "Detect repeated/subscription expenses and their monthly estimated cost.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_purchase_impact",
            "description": "Compute exact arithmetic impact of buying an item of amount_inr today vs after next inflow.",
            "parameters": {
                "type": "object",
                "properties": {"amount_inr": {"type": "string", "description": "Purchase amount in INR digits."}},
                "required": ["amount_inr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_upcoming_bills",
            "description": "List unpaid committed bills due before next inflow.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def execute_ask_tool(conn: sqlite3.Connection, profile: sqlite3.Row, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Deterministic Python tool executor for Ask Pocksy (exact integer paise only)."""
    profile_id = str(profile["id"])
    snap = get_or_lock_today_snapshot(conn, profile)
    view = snap["view"]
    facts = load_tx_facts(conn, profile_id)

    if tool_name == "get_safe_today_breakdown":
        accounted = get_money_accounted_for(conn, profile)
        return {
            "cashflow_shape": snap["cashflow_shape"],
            "saving_style": snap["saving_style"],
            "safe_today_fixed": format_inr(view.opening_allowed_paise),
            "spent_today": format_inr(view.spent_today_paise),
            "remaining_today": format_inr(abs(view.remaining_today_paise)) + (" over" if view.is_over else " left"),
            "tomorrow_estimate": format_inr(view.tomorrow_preview_paise),
            "days_remaining": view.days_remaining,
            "runway_days": snap["runway_days"],
            "cycle_cap": format_inr(snap["cycle_cap_paise"]) if snap["cap_active"] else None,
            "cap_remaining": format_inr(snap["cap_remaining_paise"]) if snap["cap_active"] and snap["cap_remaining_paise"] is not None else None,
            "is_good_cycle": snap["is_good_cycle"],
            "spending_pool": format_inr(snap["spending_balance_paise"]),
            "savings_separate": format_inr(snap["savings_balance_paise"]),
            "set_aside": format_inr(snap["set_aside_paise"]),
            "unpaid_bills_reserved": format_inr(snap["committed_bills_paise"]),
            "unbilled_credit_card": format_inr(snap["unbilled_cc_paise"]),
            "trust_check": accounted["label"],
        }

    if tool_name == "get_category_totals":
        from datetime import date, timedelta

        days = max(1, min(365, int(args.get("days") or 30)))
        cat_filter = str(args.get("category") or "").strip().title()
        since = (date.today() - timedelta(days=days)).isoformat()
        rows = compute_category_totals(facts, since_iso=since)
        if cat_filter in _VALID_CATS:
            matched = [r for r in rows if str(r["category"]).title() == cat_filter]
            if not matched:
                return {"window_days": days, "category": cat_filter, "total": format_inr(0), "count": 0}
            m = matched[0]
            return {"window_days": days, "category": m["category"], "total": format_inr(m["total_paise"]), "count": m["count"], "share_pct": m["share_pct"]}
        return {
            "window_days": days,
            "categories": [
                {"category": r["category"], "total": format_inr(r["total_paise"]), "count": r["count"], "share_pct": r["share_pct"]}
                for r in rows
            ],
        }

    if tool_name == "get_goal_progress":
        gp = snap["goal_pacing"]
        label = str(profile["set_aside_label"] or profile["resolution_text"] or "Set aside goal").strip()
        target_date = str(profile["set_aside_target_date"] or "").strip() if "set_aside_target_date" in profile.keys() else ""
        return {
            "label": label,
            "saved": format_inr(int(snap["set_aside_paise"])),
            "target": format_inr(int(profile["set_aside_target_paise"] or 0)) if gp["has_goal"] else None,
            "percent": int(gp["percent"]),
            "remaining": format_inr(int(gp["remaining_paise"])),
            "required_per_day": format_inr(int(gp["required_per_day_paise"])) if gp["required_per_day_paise"] else None,
            "required_per_week": format_inr(int(gp["required_per_week_paise"])) if gp["required_per_week_paise"] else None,
            "status": str(gp["status"]),
            "target_date": target_date or None,
        }

    if tool_name == "get_promise_status":
        promise = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
        if promise is None:
            return {"active": False}
        progress = compute_promise_progress(str(promise["text"]), str(promise["week_start_iso"]), facts)
        return {"active": True, "text": str(promise["text"]), "progress": progress}

    if tool_name == "get_worth_it_summary":
        s = compute_worth_it_summary(facts)
        return {
            "not_worth_total": format_inr(s["not_worth_total_paise"]),
            "not_worth_count": s["not_worth_count"],
            "worth_count": s["worth_count"],
            "leak_lines": s["leak_lines"],
            "suggested_promise": s["suggested_promise"],
        }

    if tool_name == "get_recurring_spends":
        rec = detect_recurring_spends(facts)
        return {
            "items": [
                {
                    "payee": r["payee"],
                    "cadence": r["cadence"],
                    "amount": format_inr(r["amount_paise"]),
                    "monthly_est": format_inr(r["monthly_est_paise"]),
                    "next_due_iso": r["next_due_iso"],
                }
                for r in rec
            ]
        }

    if tool_name == "simulate_purchase_impact":
        paise = parse_inr_to_paise(args.get("amount_inr"))
        if not paise or paise <= 0:
            return {"error": "Invalid amount_inr"}
        calc = format_before_you_buy(
            purchase_paise=paise,
            days_until_next_inflow=snap["days_remaining"],
            cycle_days=int(profile["cycle_days"] or 30),
            remaining_today_paise=view.remaining_today_paise,
            tomorrow_preview_paise=view.tomorrow_preview_paise,
            opening_allowed_paise=view.opening_allowed_paise,
            pool_end_paise=view.pool_paise,
            set_aside_paise=snap["set_aside_paise"],
            committed_bills_paise=snap["committed_bills_paise"],
        )
        return {
            "summary": calc["sentence"],
            "today_after": format_inr(int(calc["today_after_paise"])) if calc["today_after_paise"] is not None else "—",
            "tomorrow_after": format_inr(int(calc["tomorrow_after_paise"])) if calc["tomorrow_after_paise"] is not None else "—",
            "dips_into_set_aside": bool(calc["dips_into_set_aside"]),
            "dips_into_bills": bool(calc["dips_into_bills"]),
        }

    if tool_name == "get_upcoming_bills":
        rows = conn.execute(
            "SELECT name, amount_paise, due_date_iso FROM recurring_bills WHERE profile_id = ? AND is_paid = 0 ORDER BY due_date_iso ASC",
            (profile_id,),
        ).fetchall()
        return {
            "unpaid_total": format_inr(get_unpaid_bills_before_inflow(conn, profile)),
            "bills": [{"name": r["name"], "amount": format_inr(int(r["amount_paise"])), "due_date": r["due_date_iso"]} for r in rows],
        }

    return {"error": f"Unknown tool: {tool_name}"}


def build_ask_answer_from_tool(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    tool_name: str,
    args: dict[str, Any],
    *,
    display_lang: str = "en-IN",
) -> str:
    """Build the final user-facing answer sentence strictly in Python using pre-translated templates.

    No LLM ever writes or translates a finished rupee figure.
    """
    profile_id = str(profile["id"])
    snap = get_or_lock_today_snapshot(conn, profile)
    view = snap["view"]
    facts = load_tx_facts(conn, profile_id)

    if tool_name == "get_safe_today_breakdown":
        rem = f"{format_inr(abs(view.remaining_today_paise))} over" if view.is_over else format_inr(view.remaining_today_paise)
        return fill_ask_template(
            conn,
            "safe_today",
            display_lang,
            remaining=rem,
            fixed=format_inr(view.opening_allowed_paise),
            spent=format_inr(view.spent_today_paise),
            days=view.days_remaining,
            tomorrow=format_inr(view.tomorrow_preview_paise),
            pool=format_inr(snap["spending_balance_paise"]),
            set_aside=format_inr(snap["set_aside_paise"]),
            bills=format_inr(snap["committed_bills_paise"]),
        )

    if tool_name == "simulate_purchase_impact":
        paise = parse_inr_to_paise(args.get("amount_inr"))
        if not paise or paise <= 0:
            return fill_ask_template(conn, "invalid_amount", display_lang)
        calc = format_before_you_buy(
            purchase_paise=paise,
            days_until_next_inflow=snap["days_remaining"],
            cycle_days=int(profile["cycle_days"] or 30),
            remaining_today_paise=view.remaining_today_paise,
            tomorrow_preview_paise=view.tomorrow_preview_paise,
            opening_allowed_paise=view.opening_allowed_paise,
            pool_end_paise=view.pool_paise,
            set_aside_paise=snap["set_aside_paise"],
            committed_bills_paise=snap["committed_bills_paise"],
        )
        tenths = calc.get("allowance_days_equiv_tenths")
        if isinstance(tenths, int):
            d_str = str(tenths // 10) if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}"
            days_equiv = f"{d_str} {'day' if d_str == '1' else 'days'}"
        else:
            days_equiv = "—"
        per_day_now = int(calc["per_day_now_paise"])
        new_daily = max(0, view.opening_allowed_paise - per_day_now)
        today_after_p = int(calc["today_after_paise"]) if calc["today_after_paise"] is not None else 0
        today_after_s = f"{format_inr(abs(today_after_p))} over" if today_after_p < 0 else f"{format_inr(today_after_p)} left"
        tomorrow_after_s = format_inr(int(calc["tomorrow_after_paise"])) if calc["tomorrow_after_paise"] is not None else "—"
        tpl_key = "simulate_dip_bills" if calc["dips_into_bills"] else ("simulate_dip_aside" if calc["dips_into_set_aside"] else "simulate_buy")
        return fill_ask_template(
            conn,
            tpl_key,
            display_lang,
            amount=format_inr(paise),
            days_equiv=days_equiv,
            old_daily=format_inr(view.opening_allowed_paise),
            new_daily=format_inr(new_daily),
            days=snap["days_remaining"],
            today_after=today_after_s,
            tomorrow_after=tomorrow_after_s,
        )

    if tool_name == "get_category_totals":
        from datetime import date, timedelta

        days = max(1, min(365, int(args.get("days") or 30)))
        cat_filter = str(args.get("category") or "").strip().title()
        since = (date.today() - timedelta(days=days)).isoformat()
        rows = compute_category_totals(facts, since_iso=since)
        if cat_filter in _VALID_CATS:
            matched = [r for r in rows if str(r["category"]).title() == cat_filter]
            if not matched:
                return fill_ask_template(conn, "category_single_empty", display_lang, category=cat_filter, days=days)
            m = matched[0]
            return fill_ask_template(
                conn,
                "category_single",
                display_lang,
                category=str(m["category"]),
                days=days,
                total=format_inr(int(m["total_paise"])),
                count=int(m["count"]),
            )
        if not rows:
            return fill_ask_template(conn, "category_empty", display_lang, days=days)
        summary = ", ".join(f"{r['category']} {format_inr(r['total_paise'])}" for r in rows[:5])
        return fill_ask_template(conn, "category_top", display_lang, days=days, summary=summary)

    if tool_name == "get_goal_progress":
        target_p = int(profile["set_aside_target_paise"] or 0) if "set_aside_target_paise" in profile.keys() else 0
        saved_p = int(snap["set_aside_paise"])
        if target_p <= 0:
            return fill_ask_template(conn, "goal_empty", display_lang, saved=format_inr(saved_p))
        label = str(profile["set_aside_label"] or profile["resolution_text"] or "Set aside goal").strip()
        target_date = str(profile["set_aside_target_date"] or "").strip() if "set_aside_target_date" in profile.keys() else ""
        pct = min(100, round((saved_p * 100) / target_p))
        by_date = f" (target date {target_date})" if target_date else ""
        return fill_ask_template(
            conn,
            "goal_progress",
            display_lang,
            label=label,
            saved=format_inr(saved_p),
            target=format_inr(target_p),
            pct=pct,
            by_date=by_date,
        )

    if tool_name == "get_promise_status":
        promise = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
        if promise is None:
            return fill_ask_template(conn, "promise_empty", display_lang)
        progress = compute_promise_progress(str(promise["text"]), str(promise["week_start_iso"]), facts)
        return fill_ask_template(
            conn,
            "promise_active",
            display_lang,
            text=str(promise["text"]),
            progress=progress,
        )

    if tool_name == "get_worth_it_summary":
        s = compute_worth_it_summary(facts)
        if s["not_worth_count"] == 0:
            return fill_ask_template(conn, "worth_empty", display_lang)
        return fill_ask_template(
            conn,
            "worth_summary",
            display_lang,
            total=format_inr(s["not_worth_total_paise"]),
            count=s["not_worth_count"],
        )

    if tool_name == "get_recurring_spends":
        rec = detect_recurring_spends(facts)
        if not rec:
            return fill_ask_template(conn, "recurring_empty", display_lang)
        summary = ", ".join(f"{r['payee']} {format_inr(r['amount_paise'])} ({r['cadence']})" for r in rec[:5])
        return fill_ask_template(conn, "recurring_summary", display_lang, summary=summary)

    if tool_name == "get_upcoming_bills":
        rows = conn.execute(
            "SELECT name, amount_paise, due_date_iso FROM recurring_bills WHERE profile_id = ? AND is_paid = 0 ORDER BY due_date_iso ASC",
            (profile_id,),
        ).fetchall()
        if not rows:
            return fill_ask_template(conn, "bills_empty", display_lang)
        summary = ", ".join(f"{r['name']} {format_inr(int(r['amount_paise']))} ({r['due_date_iso']})" for r in rows[:5])
        return fill_ask_template(
            conn,
            "bills_summary",
            display_lang,
            total=format_inr(get_unpaid_bills_before_inflow(conn, profile)),
            summary=summary,
        )

    return fill_ask_template(conn, "fallback", display_lang)


async def ask_pocksy(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    question: str,
    *,
    display_lang: str = "en-IN",
) -> dict[str, Any]:
    """Single shared answer pipeline for both text and voice Ask Pocksy.

    105B ONLY selects which read-only tool(s) and arguments fit the question.
    Python builds the final sentence from pre-translated templates with exact rupee figures.
    """
    system_prompt = (
        "You route a personal-budget question to the single best matching Python tool (or two if needed). "
        "Do NOT answer the question directly with numbers; call the tool(s). "
        "If no tool fits, return no tool call."
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question.strip()[:500]},
    ]
    resp = await chat_with_tools_105b(messages, tools=ASK_TOOLS, tool_choice="auto")
    if not resp.get("ok"):
        return {"ok": False, "error": resp.get("error", "Could not answer right now."), "tools_used": [], "transcript": question}
    choices = ((resp.get("data") or {}).get("choices")) or []
    if not choices:
        return {"ok": False, "error": "Empty reply from Sarvam 105B.", "tools_used": [], "transcript": question}
    msg = choices[0].get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        return {
            "ok": True,
            "answer": fill_ask_template(conn, "fallback", display_lang),
            "tools_used": [],
            "transcript": question,
        }

    # Lazily warm Ask templates so non-English languages never silently reply in English.
    if normalize_lang_code(display_lang) != "en-IN":
        await warm_ask_templates(conn, display_lang, has_key=True)

    tools_used: list[str] = []
    parts: list[str] = []
    for tc in tool_calls[:3]:
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except json.JSONDecodeError:
            args = {}
        tools_used.append(name)
        parts.append(build_ask_answer_from_tool(conn, profile, name, args, display_lang=display_lang))
    return {
        "ok": True,
        "answer": " ".join(p for p in parts if p).strip(),
        "tools_used": tools_used,
        "transcript": question,
    }


async def ask_pocksy_voice(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    *,
    display_lang: str = "en-IN",
    spoken_lang: str = "unknown",
) -> dict[str, Any]:
    """Transcribe a voice question with Saaras v4, then feed it into the exact same ask_pocksy() builder."""
    mode = "translate" if display_lang == "en-IN" else "codemix"
    stt = await transcribe_voice_note(
        audio_bytes,
        filename,
        content_type,
        language_code=spoken_lang,
        mode=mode,
    )
    if not stt.get("ok"):
        return {"ok": False, "error": str(stt.get("error") or "Voice transcription failed.")}
    transcript = str((stt.get("data") or {}).get("transcript") or "").strip()
    if not transcript:
        return {"ok": False, "error": "Could not hear a question. Try speaking clearly."}
    return await ask_pocksy(conn, profile, transcript, display_lang=display_lang)


# ---------------------------------------------------------------------------
# Deterministic Bank/Card CSV Statement Parser (broader Indian bank headers)
# ---------------------------------------------------------------------------

def parse_csv_statement(raw_bytes: bytes, *, fallback_date_iso: str) -> list[dict[str, Any]]:
    """Parse common Indian bank CSV dialects (HDFC, SBI, ICICI, Axis, Slice, Kotak)."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []

    def _find_col(keywords: tuple[str, ...]) -> str | None:
        for col in reader.fieldnames or []:
            low = col.strip().lower()
            if any(k in low for k in keywords):
                return col
        return None

    date_col = _find_col(("value dt", "txn date", "transaction date", "date", "txn"))
    desc_col = _find_col(("narration", "description", "particular", "remarks", "merchant", "payee", "details"))
    debit_col = _find_col(("debit", "withdrawal", "dr amount", "dr.", "spent"))
    credit_col = _find_col(("credit", "deposit", "cr amount", "cr.", "received"))
    amt_col = _find_col(("amount",))
    type_col = _find_col(("type", "dr/cr", "cr/dr"))
    utr_col = _find_col(("utr", "rrn", "ref", "chq"))

    raw_rows = [r for r in reader if r]
    # Detect signed single-column AMOUNT dialect (e.g. Slice: "-3026" debit, "6000" / "0.99" credit)
    signed_amt_dialect = False
    if amt_col and not debit_col and not credit_col and not type_col:
        for rr in raw_rows:
            rv = str(rr.get(amt_col) or "").strip()
            if rv.startswith("-") or rv.startswith("−") or rv.startswith("+"):
                signed_amt_dialect = True
                break

    parsed: list[dict[str, Any]] = []
    for row in raw_rows:
        if not row:
            continue
        desc = str(row.get(desc_col) or "").strip() if desc_col else ""
        date_raw = str(row.get(date_col) or "").strip() if date_col else ""
        date_iso, date_fallback = parse_receipt_datetime_checked(date_raw, fallback_date_iso=fallback_date_iso)
        utr = extract_utr(str(row.get(utr_col) or "")) if utr_col else None
        if not utr:
            utr = extract_utr(desc)

        debit_p = parse_inr_to_paise(row.get(debit_col)) if debit_col else None
        credit_p = parse_inr_to_paise(row.get(credit_col)) if credit_col else None

        amount_paise: int | None = None
        direction = "debit"
        direction_uncertain = False
        if debit_p and debit_p > 0:
            amount_paise = debit_p
            direction = "debit"
        elif credit_p and credit_p > 0:
            amount_paise = credit_p
            direction = "credit"
        elif amt_col:
            raw_amt = str(row.get(amt_col) or "").strip()
            t_flag = str(row.get(type_col) or "").strip().lower() if type_col else ""
            if raw_amt.startswith("-") or raw_amt.startswith("−"):
                amount_paise = parse_inr_to_paise(raw_amt[1:])
                direction = "debit"
            elif raw_amt.startswith("+"):
                amount_paise = parse_inr_to_paise(raw_amt[1:])
                direction = "credit"
            else:
                amount_paise = parse_inr_to_paise(raw_amt)
                if type_col:
                    direction = "credit" if t_flag in {"cr", "credit", "deposit"} else "debit"
                elif signed_amt_dialect:
                    direction = "credit"
                else:
                    # Unsigned single-column AMOUNT CSV: infer obvious credit keywords, flag for review (D-11).
                    desc_low = desc.lower()
                    credit_kw = ("salary", "refund", "cashback", "interest", "credited", "deposit", "dividend", "payout", "bonus", "reimburse")
                    direction = "credit" if any(k in desc_low for k in credit_kw) else "debit"
                    direction_uncertain = True

        if not amount_paise or amount_paise <= 0:
            continue
        parsed.append(
            {
                "date_iso": date_iso,
                "amount_paise": amount_paise,
                "direction": direction,
                "payee": (desc or "Statement entry")[:100],
                "utr": utr,
                "raw_note": desc[:200],
                "date_fallback": date_fallback,
                "date_raw": date_raw,
                "direction_uncertain": direction_uncertain,
            }
        )
    return parsed
