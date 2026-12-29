"""Pure deterministic insights, recurring spend detection, pacing curve, and spoken brief builder.

Zero AI is ever used here. All outputs are factual, non-judgmental, and exact integer paise.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import re
from typing import Any

from app.domain import format_inr

_LATE_NIGHT_HOURS = {22, 23, 0, 1, 2, 3, 4}
_NON_ALPHA_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class TxFact:
    id: str
    date_iso: str
    amount_paise: int
    direction: str
    kind: str
    payee: str
    category: str
    worth_it: str | None = None
    tx_time_hhmm: str | None = None
    account_type: str = "spending"
    is_one_off: bool = False
    worth_it_rating: int | None = None
    worth_it_note: str | None = None


def _normalize_merchant(payee: str) -> str:
    clean = _NON_ALPHA_RE.sub(" ", (payee or "").lower()).strip()
    tokens = [t for t in clean.split() if len(t) >= 2]
    return " ".join(tokens[:3])


def _is_late_night(tx: TxFact) -> bool:
    if tx.tx_time_hhmm and re.match(r"^\d{2}:\d{2}$", tx.tx_time_hhmm):
        hour = int(tx.tx_time_hhmm[:2])
        if hour in _LATE_NIGHT_HOURS:
            return True
    low = (tx.payee or "").lower()
    return any(tok in low for tok in ("late order", "late night", "midnight", "after 10"))


def compute_category_totals(txs: list[TxFact], *, since_iso: str | None = None) -> list[dict[str, Any]]:
    totals: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        if since_iso and t.date_iso < since_iso:
            continue
        cat = t.category or "Other"
        totals[cat] += t.amount_paise
        counts[cat] += 1
    grand = sum(totals.values())
    ordered = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    shares: dict[str, int] = {}
    if grand > 0 and ordered:
        exact = [(cat, (amt * 100) / grand) for cat, amt in ordered]
        floors = {cat: int(val) for cat, val in exact}
        remainder = 100 - sum(floors.values())
        by_frac = sorted(exact, key=lambda kv: kv[1] - int(kv[1]), reverse=True)
        for cat, _ in by_frac[: max(0, remainder)]:
            floors[cat] += 1
        shares = floors
    rows = [
        {
            "category": cat,
            "total_paise": amt,
            "count": counts[cat],
            "share_pct": shares.get(cat, 0),
        }
        for cat, amt in ordered
    ]
    return rows


def compute_worth_it_summary(txs: list[TxFact], *, since_iso: str | None = None) -> dict[str, Any]:
    """Summarize user-tagged Worth it? ratings into factual leak insights and a promise suggestion."""
    not_worth: list[TxFact] = []
    worth_count = 0
    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        if since_iso and t.date_iso < since_iso:
            continue
        rating = t.worth_it_rating
        if rating is None and t.worth_it == "no":
            rating = 1
        elif rating is None and t.worth_it == "yes":
            rating = 5
        if rating is not None and rating <= 2:
            not_worth.append(t)
        elif rating is not None and rating >= 4:
            worth_count += 1

    not_worth_total = sum(t.amount_paise for t in not_worth)
    by_cat: dict[str, int] = defaultdict(int)
    cat_count: dict[str, int] = defaultdict(int)
    by_rail: dict[str, int] = defaultdict(int)
    late_night_items: list[TxFact] = []
    small_items: list[TxFact] = []

    for t in not_worth:
        cat = t.category or "Other"
        by_cat[cat] += t.amount_paise
        cat_count[cat] += 1
        by_rail[t.account_type or "spending"] += t.amount_paise
        if _is_late_night(t):
            late_night_items.append(t)
        if t.amount_paise < 10000:
            small_items.append(t)

    top_cat = max(by_cat.items(), key=lambda kv: kv[1])[0] if by_cat else None
    top_cat_total = by_cat[top_cat] if top_cat else 0
    top_cat_count = cat_count[top_cat] if top_cat else 0

    leak_lines: list[str] = []
    suggested_promise: str | None = None
    if late_night_items:
        ln_sum = sum(t.amount_paise for t in late_night_items)
        ln_word = "order" if len(late_night_items) == 1 else "orders"
        leak_lines.append(
            f"{len(late_night_items)} late-night {ln_word} marked not worth it ({format_inr(ln_sum)})"
        )
        suggested_promise = "Skip late-night food orders after 10 PM"
    if top_cat and not (
        late_night_items
        and top_cat_count == len(late_night_items)
        and top_cat_total == sum(t.amount_paise for t in late_night_items)
    ):
        c_word = "order" if top_cat_count == 1 else "orders"
        leak_lines.append(
            f"{top_cat}: {format_inr(top_cat_total)} across {top_cat_count} {c_word} marked not worth it"
        )
        if not suggested_promise:
            suggested_promise = f"Pause impulse {top_cat.lower()} spends for 7 days"
    if small_items:
        sm_sum = sum(t.amount_paise for t in small_items)
        sm_word = "spend" if len(small_items) == 1 else "spends"
        leak_lines.append(
            f"{len(small_items)} small {sm_word} under ₹100 marked not worth it ({format_inr(sm_sum)})"
        )

    return {
        "worth_count": worth_count,
        "not_worth_count": len(not_worth),
        "not_worth_total_paise": not_worth_total,
        "by_category": sorted(
            [{"category": c, "total_paise": a, "count": cat_count[c]} for c, a in by_cat.items()],
            key=lambda r: r["total_paise"],
            reverse=True,
        ),
        "by_rail": dict(by_rail),
        "late_night_count": len(late_night_items),
        "leak_lines": leak_lines,
        "suggested_promise": suggested_promise,
    }


def detect_recurring_spends(txs: list[TxFact]) -> list[dict[str, Any]]:
    """Detect repeated expenses sharing merchant & similar amount (cadence 5–45 days)."""
    grouped: dict[str, list[TxFact]] = defaultdict(list)
    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        norm = _normalize_merchant(t.payee)
        if not norm:
            continue
        grouped[norm].append(t)

    findings: list[dict[str, Any]] = []
    for norm, rows in grouped.items():
        if len(rows) < 2:
            continue
        rows_sorted = sorted(rows, key=lambda r: r.date_iso)
        # Group by roughly matching amount (within 5% or ₹5)
        latest = rows_sorted[-1]
        matched = [
            r for r in rows_sorted
            if abs(r.amount_paise - latest.amount_paise) <= max(500, latest.amount_paise // 20)
        ]
        if len(matched) < 2:
            continue
        gaps: list[int] = []
        for idx in range(1, len(matched)):
            try:
                d1 = date.fromisoformat(matched[idx - 1].date_iso)
                d2 = date.fromisoformat(matched[idx].date_iso)
                gaps.append((d2 - d1).days)
            except ValueError:
                continue
        if not gaps:
            continue
        avg_gap = sum(gaps) // len(gaps)
        if avg_gap == 0:
            # Same-day repeated spend (e.g. two chais) is not a subscription
            continue
        if 5 <= avg_gap <= 10:
            cadence = "Weekly"
            monthly_est = latest.amount_paise * 4
        elif 24 <= avg_gap <= 36:
            cadence = "Monthly"
            monthly_est = latest.amount_paise
        elif 11 <= avg_gap <= 23:
            cadence = "Biweekly"
            monthly_est = latest.amount_paise * 2
        else:
            continue
        try:
            next_due = (date.fromisoformat(latest.date_iso) + timedelta(days=avg_gap)).isoformat()
        except ValueError:
            next_due = ""
        findings.append(
            {
                "payee": latest.payee,
                "norm_key": norm,
                "cadence": cadence,
                "avg_gap_days": avg_gap,
                "amount_paise": latest.amount_paise,
                "monthly_est_paise": monthly_est,
                "occurrences": len(matched),
                "last_date_iso": latest.date_iso,
                "next_due_iso": next_due,
            }
        )
    findings.sort(key=lambda r: r["monthly_est_paise"], reverse=True)
    return findings


def compute_pacing_series(
    txs: list[TxFact],
    *,
    cycle_start_iso: str,
    today_iso: str,
    next_inflow_iso: str,
    pool_at_cycle_start_paise: int,
) -> dict[str, Any]:
    """Compute cumulative actual spend vs even-pace line across the current cycle."""
    try:
        start = date.fromisoformat(cycle_start_iso)
        today = date.fromisoformat(today_iso)
        end = date.fromisoformat(next_inflow_iso)
    except ValueError:
        return {"points": [], "status": "unavailable", "total_days": 0, "spent_so_far_paise": 0, "even_to_date_paise": 0}

    if end <= start:
        end = start + timedelta(days=1)
    if today < start:
        today = start
    total_days = max(1, (end - start).days)
    elapsed_days = max(1, min(total_days, (today - start).days + 1))

    daily_spend: dict[str, int] = defaultdict(int)
    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        if cycle_start_iso <= t.date_iso <= today_iso:
            daily_spend[t.date_iso] += t.amount_paise

    cum = 0
    points: list[dict[str, int | str]] = []
    for i in range(elapsed_days):
        cur = start + timedelta(days=i)
        cur_iso = cur.isoformat()
        cum += daily_spend.get(cur_iso, 0)
        even = (pool_at_cycle_start_paise * (i + 1)) // total_days if pool_at_cycle_start_paise > 0 else 0
        points.append({"day": i + 1, "date_iso": cur_iso, "actual_paise": cum, "even_paise": even})

    even_today = points[-1]["even_paise"] if points else 0
    diff = cum - int(even_today)
    if diff > 0:
        status = f"{format_inr(diff)} above even pace"
    elif diff < 0:
        status = f"{format_inr(abs(diff))} under even pace"
    else:
        status = "On even pace"

    # Weekday vs weekend split (factual)
    weekday_spend = 0
    weekend_spend = 0
    for iso_str, amt in daily_spend.items():
        try:
            wd = date.fromisoformat(iso_str).weekday()
            if wd >= 5:
                weekend_spend += amt
            else:
                weekday_spend += amt
        except ValueError:
            pass

    return {
        "points": points,
        "total_days": total_days,
        "elapsed_days": elapsed_days,
        "budget_paise": max(0, pool_at_cycle_start_paise),
        "spent_so_far_paise": cum,
        "even_to_date_paise": int(even_today),
        "diff_paise": diff,
        "status": status,
        "weekday_paise": weekday_spend,
        "weekend_paise": weekend_spend,
    }


def evaluate_structured_promise(
    promise: dict[str, Any],
    txs: list[TxFact],
    *,
    today_date_iso: str,
    cycle_start_iso: str,
    saved_period_paise: int = 0,
    cap_active: bool = False,
    is_good_cycle: bool | None = None,
    remaining_today_paise: int = 0,
) -> dict[str, Any]:
    """Evaluate a structured promise rule (5 types) with exact paise math.

    Transactions marked is_one_off=True are excluded from habit counts/caps here
    (they still deduct from real cash balance and total cycle cap).
    """
    import json as _json

    rule_type = str(promise.get("rule_type") or "custom_habit").strip().lower()
    period = str(promise.get("period") or "week").strip().lower()
    if period == "cycle":
        since_iso = cycle_start_iso
    elif period == "month":
        since_iso = f"{today_date_iso[:7]}-01"
    else:
        since_iso = str(promise.get("week_start_iso") or today_date_iso)

    eligible = [
        t for t in txs
        if t.kind == "expense"
        and t.direction == "debit"
        and since_iso <= t.date_iso <= today_date_iso
        and not t.is_one_off
    ]
    cat_target = str(promise.get("category") or "").strip().lower()
    limit_paise = max(0, int(promise.get("limit_paise") or 0))
    max_count = max(0, int(promise.get("max_count") or 0))
    next_target = promise.get("next_period_target")
    next_target_i = int(next_target) if next_target is not None and str(next_target).strip() != "" else None
    retry_count = max(0, int(promise.get("retry_count") or 0))

    raw_checkins = promise.get("check_ins_json") or "[]"
    try:
        check_ins = list(_json.loads(raw_checkins)) if isinstance(raw_checkins, str) else list(raw_checkins)
    except (ValueError, TypeError):
        check_ins = []

    used_paise = 0
    used_count = 0
    pct = 0
    status = "on_track"
    summary = ""

    if rule_type == "category_cap" and limit_paise > 0:
        matched = [
            t for t in eligible
            if not cat_target
            or (cat_target == "late_night" and _is_late_night(t))
            or cat_target in (t.category or "").lower()
            or cat_target in (t.payee or "").lower()
        ]
        used_paise = sum(t.amount_paise for t in matched)
        used_count = len(matched)
        pct = min(999, round((used_paise * 100) / limit_paise))
        if used_paise > limit_paise:
            status = "crossed"
            summary = f"{format_inr(used_paise)} / {format_inr(limit_paise)} ({format_inr(used_paise - limit_paise)} over)"
        elif pct >= 80:
            status = "near"
            summary = f"{format_inr(used_paise)} / {format_inr(limit_paise)} ({format_inr(limit_paise - used_paise)} left)"
        else:
            status = "on_track"
            summary = f"{format_inr(used_paise)} / {format_inr(limit_paise)} since {since_iso[5:]}"

    elif rule_type == "count_cap" and max_count > 0:
        matched = [
            t for t in eligible
            if not cat_target
            or (cat_target == "late_night" and _is_late_night(t))
            or cat_target in (t.category or "").lower()
            or cat_target in (t.payee or "").lower()
        ]
        used_count = len(matched)
        used_paise = sum(t.amount_paise for t in matched)
        pct = min(999, round((used_count * 100) / max_count))
        taper_txt = f" (next: {next_target_i})" if next_target_i is not None else ""
        if used_count > max_count:
            status = "crossed"
            summary = f"{used_count} / {max_count} used — {used_count - max_count} over{taper_txt}"
        elif used_count == max_count:
            status = "near"
            summary = f"{used_count} / {max_count} used — limit reached{taper_txt}"
        elif used_count == max_count - 1:
            status = "near"
            summary = f"{used_count} / {max_count} used — 1 left{taper_txt}"
        else:
            status = "on_track"
            summary = f"{used_count} / {max_count} used since {since_iso[5:]}{taper_txt}"

    elif rule_type == "budget_adherence":
        if cap_active and is_good_cycle is not None:
            status = "on_track" if is_good_cycle else "crossed"
            pct = 100 if is_good_cycle else 110
            summary = "Under spending limit" if is_good_cycle else "Over spending limit"
        else:
            status = "on_track" if remaining_today_paise >= 0 else "crossed"
            pct = 100 if remaining_today_paise >= 0 else 110
            summary = "Inside Safe today" if remaining_today_paise >= 0 else f"{format_inr(abs(remaining_today_paise))} over today"

    elif rule_type == "savings_target" and limit_paise > 0:
        used_paise = max(0, saved_period_paise)
        pct = min(100, round((used_paise * 100) / limit_paise))
        if used_paise >= limit_paise:
            status = "met"
            summary = f"{format_inr(used_paise)} / {format_inr(limit_paise)} saved (target met)"
        else:
            status = "on_track"
            summary = f"{format_inr(used_paise)} / {format_inr(limit_paise)} saved ({format_inr(limit_paise - used_paise)} to go)"

    else:
        done_today = today_date_iso in check_ins
        used_count = len([d for d in check_ins if d >= since_iso])
        try:
            _sd = date.fromisoformat(since_iso)
            since_lbl = _sd.strftime("%d %b").lstrip("0")
        except Exception:
            since_lbl = since_iso[5:]
        summary = f"{used_count} check-in{'s' if used_count != 1 else ''} since {since_lbl}" + (" · Done today" if done_today else "")
        pct = min(100, used_count * 20)
        status = "on_track"

    # Promise taper removed for MVP clarity: keep simple On track / Near limit / Crossed feedback.
    taper_mode = "none"

    return {
        "rule_type": rule_type,
        "period": period,
        "used_paise": used_paise,
        "limit_paise": limit_paise,
        "used_count": used_count,
        "max_count": max_count,
        "next_period_target": next_target_i,
        "pct": pct,
        "status": status,
        "summary": summary,
        "taper_mode": taper_mode,
        "done_today": today_date_iso in check_ins,
    }


def compute_rolling_consistency(
    txs: list[TxFact],
    *,
    snapshots: list[dict[str, Any]],
    today_date_iso: str,
    window_days: int = 7,
) -> dict[str, Any]:
    """Rolling non-shaming consistency score across recent logged days + transparent one-off count."""
    spent_by_day: dict[str, int] = defaultdict(int)
    month_prefix = today_date_iso[:7]
    one_offs_count = 0
    one_offs_paise = 0

    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        if t.date_iso.startswith(month_prefix) and t.is_one_off:
            one_offs_count += 1
            one_offs_paise += t.amount_paise
        spent_by_day[t.date_iso] += t.amount_paise

    recent_snaps = sorted(
        [s for s in snapshots if str(s.get("date_iso") or "") <= today_date_iso],
        key=lambda s: str(s["date_iso"]),
        reverse=True,
    )[: max(1, window_days)]
    days_tracked = len(recent_snaps)
    days_in_pace = sum(
        1 for s in recent_snaps
        if spent_by_day.get(str(s["date_iso"]), 0) <= int(s.get("opening_allowed_paise") or 0)
    )
    return {
        "days_tracked": days_tracked,
        "days_in_pace": days_in_pace,
        "window_days": window_days,
        "label": f"{days_in_pace} of {days_tracked} days inside pace" if days_tracked > 0 else "No pacing history yet",
        "one_offs_month_count": one_offs_count,
        "one_offs_month_paise": one_offs_paise,
    }


def compute_promise_progress(promise_text: str, week_start_iso: str, txs: list[TxFact]) -> str:
    """Count factual matching expenses since week_start_iso without judgment."""
    try:
        from datetime import date as _date

        since_lbl = _date.fromisoformat(week_start_iso).strftime("%d %b")
    except ValueError:
        since_lbl = week_start_iso
    low = (promise_text or "").lower()
    since = [t for t in txs if t.kind == "expense" and t.direction == "debit" and t.date_iso >= week_start_iso]
    if "late" in low or "10 pm" in low or "night" in low or "swiggy" in low or "zomato" in low:
        hits = [t for t in since if _is_late_night(t) or "swiggy" in t.payee.lower() or "zomato" in t.payee.lower()]
        w = "log" if len(hits) == 1 else "logs"
        return f"{len(hits)} matching {w} since {since_lbl}"
    for cat in ("food", "transport", "shopping", "coffee", "chai"):
        if cat in low:
            hits = [
                t for t in since
                if cat in (t.category or "").lower() or cat in (t.payee or "").lower()
            ]
            total = sum(t.amount_paise for t in hits)
            w = "log" if len(hits) == 1 else "logs"
            return f"{len(hits)} {w} ({format_inr(total)}) since {since_lbl}"
    total = sum(t.amount_paise for t in since)
    w = "expense" if len(since) == 1 else "expenses"
    return f"{len(since)} {w} logged ({format_inr(total)}) since {since_lbl}"


def check_statement_reconciliation(
    *,
    opening_balance_paise: int | None,
    closing_balance_paise: int | None,
    total_debits_paise: int,
    total_credits_paise: int,
) -> dict[str, Any]:
    """Deterministic Opening + Credits - Debits = Closing check for PDF bank statements."""
    if opening_balance_paise is None or closing_balance_paise is None:
        return {"checked": False, "balanced": None, "diff_paise": None, "message": "Opening or closing balance missing in PDF"}
    expected_closing = opening_balance_paise + total_credits_paise - total_debits_paise
    diff = closing_balance_paise - expected_closing
    if diff == 0:
        return {"checked": True, "balanced": True, "diff_paise": 0, "message": "Exact statement match (Opening + Credits − Debits = Closing)"}
    return {
        "checked": True,
        "balanced": False,
        "diff_paise": diff,
        "message": f"Statement difference of {format_inr(abs(diff))} — review extracted rows",
    }


def income_pattern_label_and_note(
    income_pattern: str,
    *,
    set_aside_paise: int,
    opening_allowed_paise: int,
    cashflow_shape: str | None = None,
    saving_style: str | None = None,
    target_runway_days: int = 45,
    cycle_cap_paise: int = 0,
    floor_amount_paise: int = 0,
) -> dict[str, str]:
    """Return factual UI framing reflecting the active cashflow engine and saving style."""
    shape = cashflow_shape or (
        "irregular" if income_pattern == "irregular" else ("mixed" if income_pattern == "mixed" else "fixed_periodic")
    )
    style = saving_style or "save_first"
    style_lbl = (
        "Spending limit"
        if style == "spend_cap"
        else ("Balance floor" if style == "balance_floor" else "Save first")
    )
    buffer_days = (set_aside_paise // opening_allowed_paise) if (opening_allowed_paise and opening_allowed_paise > 0) else 0

    if shape == "irregular":
        buf = f" Set aside covers ~{buffer_days}d." if buffer_days > 0 else ""
        if style == "spend_cap" and cycle_cap_paise > 0:
            note = f"Tracks total spend against your {format_inr(cycle_cap_paise)} limit and shows how many days cash lasts.{buf}"
        else:
            note = f"Spreads spendable cash over {max(1, target_runway_days)} days. Pending invoices stay out.{buf}"
        return {"label": f"Irregular · {style_lbl}", "note": note}

    if shape == "mixed":
        floor_txt = f" Base income {format_inr(floor_amount_paise)}." if floor_amount_paise > 0 else ""
        note = (
            f"Uses cash on hand and your base income.{floor_txt} "
            "Extra income asks how much to save first."
        )
        return {"label": f"Mixed · {style_lbl}", "note": note}

    if style == "spend_cap" and cycle_cap_paise > 0:
        return {
            "label": "Fixed · Limit",
            "note": f"Tracks total spending (including bills) against your {format_inr(cycle_cap_paise)} limit.",
        }
    if style == "balance_floor" and floor_amount_paise > 0:
        return {
            "label": "Balance floor",
            "note": f"Keeps at least {format_inr(floor_amount_paise)} untouched and divides the rest across days.",
        }
    return {
        "label": "Fixed · Save first",
        "note": "Keeps Set aside and bills separate, then splits the rest by day.",
    }


def build_spoken_daily_brief(
    *,
    opening_allowed_paise: int,
    remaining_today_paise: int,
    is_over: bool,
    tomorrow_preview_paise: int,
    days_remaining: int,
    unpaid_bills_paise: int,
    not_worth_total_paise: int,
    accounted_label: str,
) -> str:
    """Build a crisp, factual 15-second brief from pure deterministic figures."""
    parts: list[str] = []
    if is_over:
        parts.append(
            f"Today is {format_inr(abs(remaining_today_paise))} over your fixed limit of {format_inr(opening_allowed_paise)}."
        )
    else:
        parts.append(
            f"Safe to spend today is {format_inr(remaining_today_paise)} out of your fixed {format_inr(opening_allowed_paise)}."
        )
    parts.append(
        f"Tomorrow estimates {format_inr(tomorrow_preview_paise)} with {days_remaining} days left."
    )
    if unpaid_bills_paise > 0:
        parts.append(f"Upcoming unpaid bills reserved: {format_inr(unpaid_bills_paise)}.")
    if not_worth_total_paise > 0:
        parts.append(f"Marked not worth it: {format_inr(not_worth_total_paise)}.")
    if accounted_label and accounted_label != "Pending check":
        parts.append(f"Trust check: {accounted_label}.")
    return " ".join(parts)


def analyze_spending_patterns(
    txs: list[TxFact],
    *,
    days: int = 30,
    today_date_iso: str | None = None,
    category: str | None = None,
    compare_prev: bool = True,
) -> dict[str, Any]:
    """Single deterministic behavioral analytics engine used by both Review -> Insights and Pip.

    Computes exact integer paise distributions, concentration, period deltas, timing patterns,
    repeat merchants, and satisfaction (worth-it rating) correlations so neither the UI nor the
    LLM ever has to estimate percentages or totals.
    """
    win = max(7, min(180, int(days or 30)))
    try:
        today_d = date.fromisoformat(today_date_iso) if today_date_iso else date.today()
    except ValueError:
        today_d = date.today()
    cur_start = (today_d - timedelta(days=win - 1)).isoformat()
    prev_end = (today_d - timedelta(days=win)).isoformat()
    prev_start = (today_d - timedelta(days=win * 2 - 1)).isoformat()
    today_s = today_d.isoformat()
    cat_filter = (category or "").strip().lower()

    def _matches_cat(t: TxFact) -> bool:
        return not cat_filter or (t.category or "Other").lower() == cat_filter

    cur_exp = [
        t for t in txs
        if t.kind == "expense" and t.direction == "debit"
        and cur_start <= t.date_iso <= today_s and _matches_cat(t)
    ]
    prev_exp = [
        t for t in txs
        if t.kind == "expense" and t.direction == "debit"
        and prev_start <= t.date_iso <= prev_end and _matches_cat(t)
    ]
    cur_inc = [
        t for t in txs
        if t.kind == "income" and t.direction == "credit"
        and cur_start <= t.date_iso <= today_s
    ]

    total_exp = sum(t.amount_paise for t in cur_exp)
    total_inc = sum(t.amount_paise for t in cur_inc)
    prev_total_exp = sum(t.amount_paise for t in prev_exp)
    tx_count = len(cur_exp)
    avg_paise = (total_exp // tx_count) if tx_count else 0

    amounts_sorted = sorted(t.amount_paise for t in cur_exp)
    if not amounts_sorted:
        median_paise = 0
    elif tx_count % 2 == 1:
        median_paise = amounts_sorted[tx_count // 2]
    else:
        median_paise = (amounts_sorted[tx_count // 2 - 1] + amounts_sorted[tx_count // 2]) // 2

    def _pct(part: int, whole: int) -> int:
        return round((part * 100) / whole) if whole > 0 else 0

    delta_paise = total_exp - prev_total_exp if compare_prev else 0
    delta_pct = round(((total_exp - prev_total_exp) * 100) / prev_total_exp) if (compare_prev and prev_total_exp > 0) else None

    # Top 3 spends with exact share %
    top_sorted = sorted(cur_exp, key=lambda t: t.amount_paise, reverse=True)
    top_spends = [
        {
            "tx_id": t.id,
            "date": t.date_iso,
            "payee": t.payee,
            "category": t.category or "Other",
            "amount_paise": t.amount_paise,
            "amount": format_inr(t.amount_paise),
            "share_pct": _pct(t.amount_paise, total_exp),
            "is_one_off": t.is_one_off,
        }
        for t in top_sorted[:3]
    ]

    # Small spends (< ₹200)
    small_list = [t for t in cur_exp if t.amount_paise < 20000]
    small_total = sum(t.amount_paise for t in small_list)

    # One-off vs habitual
    one_off_list = [t for t in cur_exp if t.is_one_off]
    one_off_total = sum(t.amount_paise for t in one_off_list)

    # Late-night spends
    late_list = [t for t in cur_exp if _is_late_night(t)]
    late_total = sum(t.amount_paise for t in late_list)

    # Weekday vs weekend & peak day
    wd_totals: dict[int, int] = defaultdict(int)
    wkday_total = 0
    wkend_total = 0
    for t in cur_exp:
        try:
            dow = date.fromisoformat(t.date_iso).weekday()
        except ValueError:
            continue
        wd_totals[dow] += t.amount_paise
        if dow >= 5:
            wkend_total += t.amount_paise
        else:
            wkday_total += t.amount_paise
    wd_names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    peak_day = None
    if wd_totals:
        best_dow, best_amt = max(wd_totals.items(), key=lambda kv: kv[1])
        peak_day = {"day": wd_names[best_dow], "total_paise": best_amt, "total": format_inr(best_amt), "share_pct": _pct(best_amt, total_exp)}

    # Count weekdays/weekends in window for fair daily averages
    n_wkday = 0
    n_wkend = 0
    for offset in range(win):
        d_i = today_d - timedelta(days=offset)
        if d_i.weekday() >= 5:
            n_wkend += 1
        else:
            n_wkday += 1
    wkday_avg = (wkday_total // n_wkday) if n_wkday else 0
    wkend_avg = (wkend_total // n_wkend) if n_wkend else 0

    # Category totals & deltas vs previous window
    cur_cat: dict[str, int] = defaultdict(int)
    cur_cat_cnt: dict[str, int] = defaultdict(int)
    prev_cat: dict[str, int] = defaultdict(int)
    for t in cur_exp:
        c = t.category or "Other"
        cur_cat[c] += t.amount_paise
        cur_cat_cnt[c] += 1
    for t in prev_exp:
        prev_cat[t.category or "Other"] += t.amount_paise

    cat_deltas: list[dict[str, Any]] = []
    for c, amt in sorted(cur_cat.items(), key=lambda kv: kv[1], reverse=True):
        p_amt = prev_cat.get(c, 0)
        d_pct = round(((amt - p_amt) * 100) / p_amt) if (compare_prev and p_amt > 0) else None
        cat_deltas.append(
            {
                "category": c,
                "total_paise": amt,
                "total": format_inr(amt),
                "count": cur_cat_cnt[c],
                "share_pct": _pct(amt, total_exp),
                "prev_total": format_inr(p_amt) if compare_prev else None,
                "delta_paise": amt - p_amt if compare_prev else 0,
                "delta_pct": d_pct,
            }
        )

    # Repeat merchants (>= 2 transactions)
    merch_groups: dict[str, list[TxFact]] = defaultdict(list)
    for t in cur_exp:
        mk = _normalize_merchant(t.payee)
        if mk:
            merch_groups[mk].append(t)
    repeat_merchants = []
    for _, items in sorted(merch_groups.items(), key=lambda kv: (-sum(x.amount_paise for x in kv[1]), -len(kv[1]))):
        if len(items) < 2:
            continue
        m_tot = sum(x.amount_paise for x in items)
        repeat_merchants.append(
            {
                "payee": items[0].payee,
                "count": len(items),
                "total_paise": m_tot,
                "total": format_inr(m_tot),
                "avg": format_inr(m_tot // len(items)),
                "share_pct": _pct(m_tot, total_exp),
            }
        )
        if len(repeat_merchants) >= 5:
            break

    # Satisfaction / regret correlation
    low_rated = []
    high_rated = 0
    for t in cur_exp:
        r = t.worth_it_rating
        if r is None and t.worth_it == "no":
            r = 1
        elif r is None and t.worth_it == "yes":
            r = 5
        if r is not None and r <= 2:
            low_rated.append(t)
        elif r is not None and r >= 4:
            high_rated += 1
    low_total = sum(t.amount_paise for t in low_rated)
    low_by_cat: dict[str, int] = defaultdict(int)
    low_late = 0
    low_notes: list[str] = []
    for t in low_rated:
        low_by_cat[t.category or "Other"] += t.amount_paise
        if _is_late_night(t):
            low_late += 1
        if t.worth_it_note:
            low_notes.append(t.worth_it_note[:60])
    top_regret_cat = max(low_by_cat.items(), key=lambda kv: kv[1])[0] if low_by_cat else None

    # Crisp factual highlights (shared by Review -> Insights and Pip)
    highlights: list[str] = []
    if top_spends and total_exp > 0:
        ts = top_spends[0]
        if ts["share_pct"] >= 30:
            highlights.append(f"Top spend {ts['payee']} ({ts['amount']}) is {ts['share_pct']}% of your {win}-day total.")
        elif small_list and _pct(small_total, total_exp) >= 40:
            highlights.append(f"{len(small_list)} small spends under ₹200 make up {_pct(small_total, total_exp)}% ({format_inr(small_total)}).")
    if wkday_avg > 0 and wkend_avg > 0:
        if wkend_avg >= int(wkday_avg * 1.4):
            highlights.append(f"Weekends average {format_inr(wkend_avg)}/day vs {format_inr(wkday_avg)}/day on weekdays.")
        elif wkday_avg >= int(wkend_avg * 1.4):
            highlights.append(f"Weekdays average {format_inr(wkday_avg)}/day vs {format_inr(wkend_avg)}/day on weekends.")
    if late_list:
        highlights.append(f"{len(late_list)} late-night spends total {format_inr(late_total)} ({_pct(late_total, total_exp)}%).")
    if repeat_merchants:
        rm = repeat_merchants[0]
        highlights.append(f"Most frequent: {rm['payee']} ({rm['count']}x, {rm['total']}).")
    if low_rated:
        reg_txt = f" in {top_regret_cat}" if top_regret_cat else ""
        highlights.append(f"{len(low_rated)} low-rated spends (≤2★) total {format_inr(low_total)}, led{reg_txt}.")
    if delta_pct is not None and abs(delta_pct) >= 15:
        dir_word = "up" if delta_pct > 0 else "down"
        if prev_total_exp < 50000 or abs(delta_pct) > 250:
            highlights.append(f"Total spend is {format_inr(abs(delta_paise))} {'higher' if delta_paise > 0 else 'lower'} vs the previous {win} days.")
        else:
            highlights.append(f"Total spend is {dir_word} {abs(delta_pct)}% vs the previous {win} days.")

    return {
        "window_days": win,
        "category_filter": cat_filter or None,
        "tx_count": tx_count,
        "total_expense_paise": total_exp,
        "total_expense": format_inr(total_exp),
        "total_income_paise": total_inc,
        "total_income": format_inr(total_inc),
        "avg_spend": format_inr(avg_paise),
        "median_spend": format_inr(median_paise),
        "prev_total_expense": format_inr(prev_total_exp) if compare_prev else None,
        "delta_expense": format_inr(abs(delta_paise)) + (" higher" if delta_paise > 0 else " lower") if (compare_prev and prev_total_exp > 0) else None,
        "delta_pct": delta_pct,
        "top_spends": top_spends,
        "small_spends_under_200": {
            "count": len(small_list),
            "total": format_inr(small_total),
            "share_pct": _pct(small_total, total_exp),
        },
        "one_off": {
            "count": len(one_off_list),
            "total": format_inr(one_off_total),
            "share_pct": _pct(one_off_total, total_exp),
        },
        "late_night": {
            "count": len(late_list),
            "total": format_inr(late_total),
            "share_pct": _pct(late_total, total_exp),
        },
        "weekday_avg": format_inr(wkday_avg),
        "weekend_avg": format_inr(wkend_avg),
        "peak_weekday": peak_day,
        "category_breakdown": cat_deltas[:6],
        "repeat_merchants": repeat_merchants,
        "satisfaction": {
            "low_rated_count": len(low_rated),
            "low_rated_total": format_inr(low_total),
            "high_rated_count": high_rated,
            "top_regret_category": top_regret_cat,
            "low_rated_late_night_count": low_late,
            "sample_notes": low_notes[:4],
        },
        "highlights": highlights[:5],
    }
