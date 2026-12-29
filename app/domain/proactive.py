"""Pure deterministic proactive trigger engine & frequent-spend chip builder.

Zero AI is ever used here. Priority-ordered, anti-fatigue, day-1 safe, and asymmetric-friction:
primary CTAs always guide recovery/saving; loosening stays deliberate in settings/edit screens.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from app.domain import format_inr
from app.domain.insights import TxFact, detect_recurring_spends


def evaluate_proactive_cards(
    *,
    snap: dict[str, Any],
    txs: list[TxFact],
    bills: list[dict[str, Any]],
    active_promise: dict[str, Any] | None,
    promise_eval: dict[str, Any] | None,
    accounted: dict[str, Any],
    main_problem: str,
    today_date_iso: str,
    dismissals: set[tuple[str, str]] | None = None,
    enabled: bool = True,
    balance_check_interval_days: int = 30,
) -> dict[str, Any]:
    """Evaluate all proactive rules, apply day-1 & snooze guards, and return a prioritized queue."""
    if not enabled:
        return {"top": None, "more": [], "total": 0, "reconcile_card": None}

    suppressed = dismissals or set()
    cards: list[dict[str, Any]] = []
    view = snap["view"]
    is_day_one = len([t for t in txs if t.kind == "expense" and t.direction == "debit"]) < 3

    def _add(
        priority: int,
        rule_key: str,
        entity_id: str,
        title: str,
        body: str,
        cta_label: str,
        cta_href: str,
        tone: str = "warn",
    ) -> None:
        if (rule_key, entity_id) in suppressed:
            return
        cards.append(
            {
                "priority": priority,
                "rule_key": rule_key,
                "entity_id": entity_id,
                "title": title,
                "body": body,
                "cta_label": cta_label,
                "cta_href": cta_href,
                "tone": tone,
            }
        )

    # A. Cashflow safety (highest priority)
    cash_pool = int(snap.get("cash_pool_paise") or 0)
    runway = snap.get("runway_days")
    if cash_pool <= 0:
        _add(
            10,
            "low_pool",
            "pool",
            "Spendable balance is ₹0",
            "Bills and Set aside are still protected. Add income when received.",
            "Add income",
            "/capture?tab=income",
            tone="warn",
        )
    elif snap.get("cashflow_shape") == "irregular" and runway is not None and int(runway) <= 7:
        _add(
            12,
            "short_runway",
            "runway",
            f"Cash lasts ~{runway}d",
            "At current pace, your money covers a week or less.",
            "Ask Pip",
            "/ask",
            tone="warn",
        )

    # B. Overdue / upcoming bills
    try:
        today_d = date.fromisoformat(today_date_iso)
    except ValueError:
        today_d = date.today()
    bill_names_lower: set[str] = set()
    for b in bills:
        if int(b.get("is_paid") or 0):
            continue
        if "is_active" in b and not int(b.get("is_active") if b.get("is_active") is not None else 1):
            continue
        bname = str(b.get("name") or "Bill")
        bill_names_lower.add(bname.lower())
        try:
            due_d = date.fromisoformat(str(b.get("due_date_iso") or ""))
        except ValueError:
            continue
        delta = (due_d - today_d).days
        amt_s = format_inr(int(b.get("amount_paise") or 0))
        if delta < 0:
            _add(
                20,
                "bill_overdue",
                str(b.get("id") or bname),
                f"{bname} ({amt_s}) is {abs(delta)}d past due",
                "Mark it paid or update the due date so your allowance stays accurate.",
                "View bills",
                "/review?tab=bills",
                tone="warn",
            )
        elif 0 <= delta <= 3:
            d_txt = "today" if delta == 0 else f"in {delta}d"
            _add(
                24,
                "bill_due_soon",
                str(b.get("id") or bname),
                f"{bname} ({amt_s}) due {d_txt}",
                "Already held out of Safe today.",
                "Pay now",
                "/review?tab=bills",
                tone="info",
            )

    # C. Cycle cap & daily pace
    if snap.get("cap_active") and snap.get("cap_zone") == "over":
        over_s = format_inr(abs(int(snap.get("cap_remaining_paise") or 0)))
        _add(
            30,
            "cap_exceeded",
            str(snap.get("cycle_start_iso") or "cycle"),
            f"{over_s} over spending limit",
            "Includes bills. Check recent spends or adjust your plan.",
            "Ask Pip",
            "/ask",
            tone="warn",
        )
    elif view.is_over:
        _add(
            34,
            "daily_pace_crossed",
            today_date_iso,
            f"{format_inr(abs(view.remaining_today_paise))} over today's pace",
            f"Tomorrow adjusts to {format_inr(view.tomorrow_preview_paise)} automatically.",
            "Check Buy?",
            "/buy",
            tone="warn",
        )

    # D. Promises
    if active_promise and promise_eval:
        pid = str(active_promise.get("id") or "promise")
        p_txt = str(active_promise.get("text") or "Active promise")
        p_st = str(promise_eval.get("status") or "")
        if p_st == "crossed":
            _add(
                40,
                "promise_crossed",
                pid,
                f"Crossed: {p_txt[:42]}",
                str(promise_eval.get("summary") or "Review progress for the rest of the week."),
                "Open promise",
                "/review?tab=promise",
                tone="warn",
            )
        elif p_st == "near":
            _add(
                58,
                "promise_near",
                pid,
                f"Near limit: {p_txt[:40]}",
                str(promise_eval.get("summary") or "Almost at your weekly target."),
                "Open promise",
                "/review?tab=promise",
                tone="info",
            )
        elif not is_day_one and promise_eval.get("rule_type") == "custom_habit" and not promise_eval.get("done_today"):
            _add(
                78,
                "habit_checkin",
                f"{pid}:{today_date_iso}",
                "Quick habit check-in",
                f"Did you keep “{p_txt[:48]}” today?",
                "Check in",
                "/review?tab=promise",
                tone="info",
            )

    # E. Goals & planned buys
    gp = snap.get("goals_plan") or {}
    for g in list(gp.get("goals") or []):
        gid = str(g.get("id") or "")
        gst = str(g.get("status") or "")
        if gst == "funded":
            _add(
                48,
                "goal_funded",
                gid,
                f"{g['name']} is fully funded",
                "Mark it bought or roll funds into another priority goal.",
                "Manage goal",
                "/review?tab=bills",
                tone="ok",
            )
        elif (
            gst == "active"
            and g.get("kind") == "planned_buy"
            and g.get("days_left") is not None
            and 0 <= int(g["days_left"]) <= 7
            and int(g.get("remaining_paise") or 0) > 0
        ):
            _add(
                46,
                "planned_buy_soon",
                gid,
                f"{g['name']} due in {g['days_left']}d",
                f"{format_inr(int(g['remaining_paise']))} left to fund from Set aside or cash.",
                "Fund goal",
                "/review?tab=bills",
                tone="info",
            )

    if int(gp.get("shortfall_per_day_paise") or 0) > 0:
        _add(
            52,
            "goal_shortfall",
            "goals",
            f"Goals need {format_inr(int(gp['total_required_per_day_paise']))}/day",
            f"{format_inr(int(gp['shortfall_per_day_paise']))}/day tight vs current pace. Protect Must goals first.",
            "Adjust plan",
            "/review?tab=bills",
            tone="info",
        )

    # F. Cap buffer zone (only if not already over cap)
    if snap.get("cap_active") and snap.get("cap_zone") == "buffer":
        _add(
            56,
            "cap_buffer_zone",
            str(snap.get("cycle_start_iso") or "cycle"),
            f"In {snap.get('cycle_cap_buffer_pct')}% extra cushion",
            f"{format_inr(int(snap.get('cap_buffer_remaining_paise') or 0))} left before your limit.",
            "View insights",
            "/review?tab=insights",
            tone="info",
        )

    # G. Trust & recurring (suppressed on day-1 / empty ledgers to avoid noise)
    if not is_day_one:
        gap = abs(int(accounted.get("gap_paise") or 0))
        if accounted.get("status") == "verified" and gap >= 10000:
            _add(
                68,
                "balance_drift",
                "balances",
                f"{format_inr(gap)} unlogged gap",
                "Your last balance check differed from logged entries. Add missing cash/UPI spends.",
                "Update balances",
                "/review?tab=balances",
                tone="info",
            )
        oldest = snap.get("oldest_balance_age_days")
        interval_d = int(balance_check_interval_days or 30)
        if interval_d not in {7, 15, 30, 90}:
            interval_d = 30
        if oldest is not None and int(oldest) >= interval_d:
            _add(
                72,
                "stale_balance_check",
                "balances",
                f"Balances checked {oldest}d ago",
                "Update balances or import a statement to catch unlogged cash or UPI.",
                "Check balances",
                "/review?tab=balances",
                tone="info",
            )
        recs = detect_recurring_spends(txs)
        for r in recs[:3]:
            payee_low = str(r["payee"]).lower()
            if any(payee_low in bn or bn in payee_low for bn in bill_names_lower):
                continue
            _add(
                74,
                "new_recurring",
                str(r["norm_key"]),
                f"Recurring spend: {r['payee']}",
                f"~{format_inr(int(r['amount_paise']))} {r['cadence'].lower()} — save it as a bill?",
                "Add bill",
                "/review?tab=bills",
                tone="info",
            )
            break
    elif not active_promise:
        _add(
            80,
            "starter_focus",
            "onb",
            f"Start with your focus: {main_problem or 'Saving'}",
            "Set one realistic weekly promise to keep momentum past week 1.",
            "Set promise",
            "/review?tab=promise",
            tone="ok",
        )

    cards.sort(key=lambda c: c["priority"])
    reconcile_card = next((c for c in cards if c["rule_key"] == "stale_balance_check"), None)
    return {
        "top": cards[0] if cards else None,
        "more": cards[1:5],
        "total": len(cards),
        "reconcile_card": reconcile_card,
    }


def get_frequent_spend_chips(txs: list[TxFact], *, limit: int = 4) -> list[dict[str, Any]]:
    """Build 1-tap quick-add chips from the user's own repeated small spends (<= ₹500, >= 2x)."""
    buckets: dict[tuple[str, int, str], int] = defaultdict(int)
    for t in txs:
        if t.kind != "expense" or t.direction != "debit":
            continue
        if t.amount_paise <= 0 or t.amount_paise > 50000:
            continue
        if (t.category or "").strip().lower() == "bills":
            continue
        payee_clean = (t.payee or "").strip()
        if not payee_clean or len(payee_clean) > 28:
            continue
        key = (payee_clean, t.amount_paise, t.category or "Other")
        buckets[key] += 1

    ranked = sorted(
        [(cnt, k) for k, cnt in buckets.items() if cnt >= 2],
        key=lambda item: (-item[0], item[1][1]),
    )
    out: list[dict[str, Any]] = []
    for cnt, (payee, amt_p, cat) in ranked[:limit]:
        rupees, rem = divmod(amt_p, 100)
        amt_in = f"{rupees}.{rem:02d}" if rem else str(rupees)
        out.append(
            {
                "payee": payee,
                "amount_paise": amt_p,
                "amount_input": amt_in,
                "amount_label": format_inr(amt_p),
                "category": cat,
                "count": cnt,
            }
        )
    return out
