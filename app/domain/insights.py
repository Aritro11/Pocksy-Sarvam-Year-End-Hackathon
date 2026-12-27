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
    rows = [
        {
            "category": cat,
            "total_paise": amt,
            "count": counts[cat],
            "share_pct": (amt * 100 // grand) if grand > 0 else 0,
        }
        for cat, amt in totals.items()
    ]
    rows.sort(key=lambda r: r["total_paise"], reverse=True)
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
        if t.worth_it == "no":
            not_worth.append(t)
        elif t.worth_it == "yes":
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


def income_pattern_label_and_note(income_pattern: str, *, set_aside_paise: int, opening_allowed_paise: int) -> dict[str, str]:
    """Return neutral UI framing tailored to the user's onboarding income pattern."""
    buffer_days = (set_aside_paise // opening_allowed_paise) if (opening_allowed_paise and opening_allowed_paise > 0) else 0
    if income_pattern == "fixed_date":
        return {
            "label": "Fixed payday mode",
            "note": "Cycle runs to your next payday with committed bills held out first.",
        }
    if income_pattern == "lump_sum":
        return {
            "label": "Allowance mode",
            "note": "Paces a lump sum evenly across days remaining — compare weekend vs weekday spend in Insights.",
        }
    if income_pattern == "irregular":
        buf = f"Set aside covers ~{buffer_days}d at current pace." if buffer_days > 0 else "Add to Set aside when money arrives."
        return {
            "label": "Freelance mode",
            "note": f"Confirmed income only — pending invoices stay excluded. {buf}",
        }
    return {
        "label": "Mixed income mode",
        "note": "Pools confirmed credits across accounts and excludes Set aside and unpaid bills.",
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
