"""Pip — Autonomous personal cashflow & savings coach with HITL approvals, capability toggles,
persistent memory, and dual user/developer activity logging.

Core invariants:
- Zero AI in financial arithmetic: every number comes from deterministic Python tools.
- Never recommends specific stocks, crypto, mutual funds, tax evasion, or loan products.
- Never deletes accounts or wipes all user data (manual Settings UI only).
- Can propose/execute logging, editing, and deleting individual transactions per capability mode.
- Per-capability modes: 'off' | 'read' | 'ask' | 'auto'.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import sqlite3
import time
from typing import Any
import uuid

from app.db import (
    CAPABILITY_COLUMNS,
    _now_iso,
    get_agent_memories,
    get_agent_messages,
    get_agent_settings,
    get_monthly_savings_summary,
    get_or_lock_today_snapshot,
    get_week_start_iso,
    load_tx_facts,
    log_agent_activity,
    recalculate_today_snapshot,
    record_savings_lock,
    record_transaction,
    today_iso,
    update_agent_settings,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import format_before_you_buy, normalize_cashflow_shape, normalize_saving_style
from app.domain.insights import (
    compute_category_totals,
    compute_promise_progress,
    compute_rolling_consistency,
    compute_worth_it_summary,
    detect_recurring_spends,
    evaluate_structured_promise,
)
from app.i18n import get_lang_spec
from app.sarvam_client import chat_with_tools_105b, transcribe_voice_note

_VALID_CATS = {"Food", "Transport", "Bills", "Shopping", "Study", "Health", "Income", "Other"}
_VALID_MEM_CATS = {"preference", "commitment", "constraint", "habit", "context"}
_VALID_OUTCOMES = {"kept", "partial", "missed"}

CAPABILITY_LABELS: dict[str, str] = {
    "ledger": "Spending & Balances",
    "bills_promises": "Bills & Promises",
    "budget_goals": "Budget & Goals",
    "memory": "Memory",
}

TOOL_LABELS: dict[str, str] = {
    "get_financial_snapshot": "Checked balance",
    "query_transactions": "Checked entries",
    "get_bills_and_recurring": "Checked bills",
    "get_promises_and_leaks": "Checked promises",
    "get_budget_and_goal_status": "Checked goals",
    "simulate_buy": "Tested buy",
    "get_memories": "Read notes",
    "list_goals": "Checked goals",
    "log_transaction": "Added entry",
    "edit_transaction": "Edited entry",
    "delete_transaction": "Deleted entry",
    "add_bill": "Added bill",
    "mark_bill_paid": "Paid bill",
    "create_promise": "Set promise",
    "update_promise_outcome": "Updated promise",
    "update_budget_or_goal": "Updated budget",
    "add_goal": "Added goal",
    "allocate_goal_funds": "Funded goal",
    "mark_goal_bought": "Marked bought",
    "save_memory": "Saved note",
    "forget_memory": "Forgot note",
}

TOOL_META: dict[str, tuple[str, str]] = {
    # tool_name -> (capability, kind: 'read' | 'write')
    "get_financial_snapshot": ("ledger", "read"),
    "query_transactions": ("ledger", "read"),
    "get_bills_and_recurring": ("bills_promises", "read"),
    "get_promises_and_leaks": ("bills_promises", "read"),
    "get_budget_and_goal_status": ("budget_goals", "read"),
    "simulate_buy": ("budget_goals", "read"),
    "get_memories": ("memory", "read"),
    "list_goals": ("budget_goals", "read"),
    "log_transaction": ("ledger", "write"),
    "edit_transaction": ("ledger", "write"),
    "delete_transaction": ("ledger", "write"),
    "add_bill": ("bills_promises", "write"),
    "mark_bill_paid": ("bills_promises", "write"),
    "create_promise": ("bills_promises", "write"),
    "update_promise_outcome": ("bills_promises", "write"),
    "update_budget_or_goal": ("budget_goals", "write"),
    "add_goal": ("budget_goals", "write"),
    "allocate_goal_funds": ("budget_goals", "write"),
    "mark_goal_bought": ("budget_goals", "write"),
    "save_memory": ("memory", "write"),
    "forget_memory": ("memory", "write"),
}

ALL_PIP_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_financial_snapshot",
            "description": "Get exact Safe today, spent today, tomorrow estimate, cashflow shape, saving style, runway days, cycle cap status, pooled balance, Set aside, unpaid bills, unbilled card spends, and reconciliation status.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_transactions",
            "description": "Search and aggregate user transactions over the last N days with optional category, payee substring, or worth_it filters.",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Lookback days (default 30)."},
                    "category": {"type": "string", "description": "Optional category (Food, Transport, Bills, Shopping, Study, Health, Income, Other)."},
                    "payee_query": {"type": "string", "description": "Optional payee search text."},
                    "worth_it": {"type": "string", "description": "Optional filter: yes or no."},
                    "limit": {"type": "integer", "description": "Max rows to return (default 15, max 40)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_bills_and_recurring",
            "description": "List unpaid upcoming bills and detected recurring spends.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_promises_and_leaks",
            "description": "Get active weekly promise, past promise outcomes, and Worth it? leak summary.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_budget_and_goal_status",
            "description": "Get saving style, cycle cap vs spent, save-first target vs locked, monthly savings breakdown, and goal feasibility (required ₹/day & ₹/week).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_buy",
            "description": "Compute exact arithmetic impact of buying an item of amount_inr today, including impact on Safe today, tomorrow, Set aside/bills, and remaining savings goal %.",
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
            "name": "get_memories",
            "description": "Read active personal memories/preferences stored about the user.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_transaction",
            "description": "Log a new expense or income transaction (subject to user permission mode).",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount_inr": {"type": "string"},
                    "payee": {"type": "string"},
                    "direction": {"type": "string", "description": "debit or credit"},
                    "category": {"type": "string", "description": "Food, Transport, Bills, Shopping, Study, Health, Income, or Other"},
                    "date_iso": {"type": "string", "description": "YYYY-MM-DD (defaults to today)"},
                    "set_aside_add_inr": {"type": "string", "description": "Optional INR to lock into Set aside when logging income credit."},
                },
                "required": ["amount_inr", "payee"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_transaction",
            "description": "Edit an existing transaction by tx_id (get tx_id first via query_transactions).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tx_id": {"type": "string"},
                    "amount_inr": {"type": "string"},
                    "payee": {"type": "string"},
                    "category": {"type": "string"},
                    "date_iso": {"type": "string"},
                },
                "required": ["tx_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_transaction",
            "description": "Delete a single transaction by tx_id (get tx_id first via query_transactions). Never deletes accounts or full ledger.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tx_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["tx_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_bill",
            "description": "Add an upcoming reserved bill (e.g., rent, Wi-Fi, gym fee).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "amount_inr": {"type": "string"},
                    "due_date_iso": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["name", "amount_inr", "due_date_iso"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_bill_paid",
            "description": "Mark an unpaid bill as paid and optionally log the bill payment.",
            "parameters": {
                "type": "object",
                "properties": {
                    "bill_id": {"type": "string"},
                    "bill_name": {"type": "string"},
                    "log_payment": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_promise",
            "description": "Set a new realistic weekly/cycle/month promise (optionally structured: category_cap, count_cap with taper, budget_adherence, savings_target, or custom_habit).",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "rule_type": {"type": "string"},
                    "category": {"type": "string"},
                    "limit_inr": {"type": "string"},
                    "max_count": {"type": "integer"},
                    "next_period_target": {"type": "integer"},
                    "period": {"type": "string"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_promise_outcome",
            "description": "Mark the active promise outcome as kept, partial, or missed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "promise_id": {"type": "string"},
                    "outcome": {"type": "string", "description": "kept, partial, or missed"},
                },
                "required": ["outcome"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_budget_or_goal",
            "description": "Update saving style (save_first/spend_cap), cashflow shape (fixed_periodic/irregular/mixed), cycle cap (incl. bills), buffer %, save-first target/%, target runway days, or savings goal target/label/date.",
            "parameters": {
                "type": "object",
                "properties": {
                    "saving_style": {"type": "string"},
                    "cashflow_shape": {"type": "string"},
                    "cycle_cap_inr": {"type": "string"},
                    "cycle_cap_buffer_pct": {"type": "integer"},
                    "save_first_target_inr": {"type": "string"},
                    "save_first_pct": {"type": "integer"},
                    "target_runway_days": {"type": "integer"},
                    "goal_label": {"type": "string"},
                    "goal_target_inr": {"type": "string"},
                    "goal_target_date": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_goals",
            "description": "List all savings goals and planned buys with priority, progress, required ₹/day, and unallocated Set aside.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_goal",
            "description": "Create a new savings goal or planned buy (e.g., Laptop fund ₹5,000, Card reader ₹500).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "target_inr": {"type": "string"},
                    "kind": {"type": "string", "description": "save_goal or planned_buy"},
                    "priority": {"type": "string", "description": "must, want, or someday"},
                    "target_date_iso": {"type": "string", "description": "Optional YYYY-MM-DD"},
                },
                "required": ["name", "target_inr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "allocate_goal_funds",
            "description": "Allocate money from unallocated Set aside into a specific goal by goal_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal_id": {"type": "string"},
                    "amount_inr": {"type": "string"},
                },
                "required": ["goal_id", "amount_inr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_goal_bought",
            "description": "Mark a planned buy goal as bought (releases funded Set aside and logs purchase once).",
            "parameters": {
                "type": "object",
                "properties": {"goal_id": {"type": "string"}},
                "required": ["goal_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Remember a durable user preference, constraint, recurring habit, or financial context for future conversations.",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Short factual note, e.g. 'Gym fee is ₹1,200 around the 5th.'"},
                    "category": {"type": "string", "description": "preference, commitment, constraint, habit, or context"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_memory",
            "description": "Remove an outdated or incorrect memory by memory_id.",
            "parameters": {
                "type": "object",
                "properties": {"memory_id": {"type": "string"}},
                "required": ["memory_id"],
            },
        },
    },
]


def _cap_mode(settings: dict[str, Any], cap: str) -> str:
    col = CAPABILITY_COLUMNS.get(cap, "")
    return str(settings.get(col, "off")) if col else "off"


def _can_read(settings: dict[str, Any], cap: str) -> bool:
    return _cap_mode(settings, cap) in {"read", "ask", "auto"}


def _visible_tools(settings: dict[str, Any]) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for t in ALL_PIP_TOOLS:
        name = t["function"]["name"]
        cap, kind = TOOL_META[name]
        mode = _cap_mode(settings, cap)
        if mode == "off":
            continue
        if kind == "write" and mode == "read":
            continue
        tools.append(t)
    return tools


def _sanitize_args(args: dict[str, Any]) -> dict[str, Any]:
    return {str(k): (str(v)[:200] if isinstance(v, str) else v) for k, v in (args or {}).items()}


def _build_system_prompt(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    settings: dict[str, Any],
    *,
    display_lang: str,
) -> str:
    spec = get_lang_spec(display_lang)
    perms_lines = [
        f"- {CAPABILITY_LABELS[c]}: {_cap_mode(settings, c)}"
        for c in ("ledger", "bills_promises", "budget_goals", "memory")
    ]
    mem_block = ""
    if _can_read(settings, "memory"):
        mems = get_agent_memories(conn, str(profile["id"]), active_only=True)
        if mems:
            mem_lines = [f"- [{m['id']}] ({m['category']}) {m['content']}" for m in mems[:20]]
            mem_block = "\nSaved user memories (live ledger numbers ALWAYS override memories):\n" + "\n".join(mem_lines)

    return (
        f"You are Pip, the personal cashflow, budgeting, and savings coach inside Pocksy. Today is {today_iso()}.\n"
        f"User name: {profile['user_name'] or 'User'}. Main focus: {profile['main_problem'] or 'Not specified'}. "
        f"Active resolution: {profile['resolution_text'] or 'None set'}.\n"
        f"Reply strictly in {spec.name} ({spec.native}) using standard Arabic digits (0-9) and ₹.\n\n"
        "STRICT RULES:\n"
        "1. NEVER invent, guess, or do rupee arithmetic in your head. ALWAYS call the Python tools and quote exact returned values.\n"
        "2. You are strictly a cashflow, budgeting, and savings coach. NEVER recommend specific stocks, crypto, mutual funds, tax evasion, or loan products; decline politely and redirect to their budget/savings goals.\n"
        "3. You CANNOT delete accounts or delete all user data (those are manual Settings actions only). You CAN delete an individual transaction via delete_transaction when permitted.\n"
        "4. When a write tool returns status='pending_approval', clearly tell the user you queued an approval card below (they can choose Allow this time, Always allow, or Dismiss). Do NOT claim it already happened.\n"
        "5. Keep replies concise, calm, factual, and non-judgmental (no shaming or hype).\n"
        "6. Only propose save_memory for durable user facts (preferences, fixed commitments, habits, constraints), never one-off chatter.\n\n"
        "Current permissions:\n" + "\n".join(perms_lines) + mem_block
    )


def _summarize_proposed_action(conn: sqlite3.Connection, profile_id: str, action_type: str, args: dict[str, Any]) -> str:
    if action_type == "log_transaction":
        d = "income" if str(args.get("direction") or "debit").lower() == "credit" else "expense"
        amt = parse_inr_to_paise(args.get("amount_inr"))
        amt_s = format_inr(amt) if amt else f"₹{args.get('amount_inr')}"
        cat = str(args.get("category") or ("Income" if d == "income" else "Other"))
        extra = f" (lock {args['set_aside_add_inr']} to Set aside)" if d == "income" and args.get("set_aside_add_inr") else ""
        return f"Log {d}: {amt_s} at {args.get('payee') or 'Entry'} [{cat}]{extra}"
    if action_type == "edit_transaction":
        bits = []
        if args.get("amount_inr"):
            bits.append(f"amount ₹{args['amount_inr']}")
        if args.get("payee"):
            bits.append(f"payee '{args['payee']}'")
        if args.get("category"):
            bits.append(f"category {args['category']}")
        if args.get("date_iso"):
            bits.append(f"date {args['date_iso']}")
        return f"Edit transaction {args.get('tx_id')}: {', '.join(bits) or 'details'}"
    if action_type == "delete_transaction":
        tx = conn.execute(
            "SELECT payee, amount_paise, date_iso FROM transactions WHERE id = ? AND profile_id = ?",
            (str(args.get("tx_id") or ""), profile_id),
        ).fetchone()
        if tx:
            return f"Delete transaction: {tx['payee']} ({format_inr(int(tx['amount_paise']))}, {tx['date_iso']})"
        return f"Delete transaction {args.get('tx_id')}"
    if action_type == "add_bill":
        amt = parse_inr_to_paise(args.get("amount_inr"))
        amt_s = format_inr(amt) if amt else f"₹{args.get('amount_inr')}"
        return f"Add bill: {args.get('name')} ({amt_s}, due {args.get('due_date_iso')})"
    if action_type == "mark_bill_paid":
        return f"Mark bill paid: {args.get('bill_name') or args.get('bill_id') or 'bill'}"
    if action_type == "create_promise":
        return f"Set weekly promise: “{args.get('text')}”"
    if action_type == "update_promise_outcome":
        return f"Mark active promise as {args.get('outcome')}"
    if action_type == "update_budget_or_goal":
        changes = [f"{k}={v}" for k, v in args.items() if v is not None and str(v).strip() != ""]
        return f"Update budget/goal: {', '.join(changes)[:180]}"
    if action_type == "add_goal":
        return f"Add {args.get('kind') or 'save_goal'}: {args.get('name')} (₹{args.get('target_inr')}, {args.get('priority') or 'want'})"
    if action_type == "allocate_goal_funds":
        return f"Allocate ₹{args.get('amount_inr')} to goal {args.get('goal_id')}"
    if action_type == "mark_goal_bought":
        return f"Mark planned buy {args.get('goal_id')} as bought"
    if action_type == "save_memory":
        return f"Remember ({args.get('category') or 'preference'}): “{args.get('content')}”"
    if action_type == "forget_memory":
        return f"Forget memory {args.get('memory_id')}"
    return f"{action_type}: {json.dumps(args, ensure_ascii=False)[:120]}"


def execute_read_tool(conn: sqlite3.Connection, profile: sqlite3.Row, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    pid = str(profile["id"])
    snap = get_or_lock_today_snapshot(conn, profile)
    view = snap["view"]
    facts = load_tx_facts(conn, pid)

    if tool_name == "get_financial_snapshot":
        from app.db import get_money_accounted_for

        acct = get_money_accounted_for(conn, profile)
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
            "cap_committed": format_inr(snap["cap_committed_total_paise"]) if snap["cap_active"] else None,
            "cap_remaining": format_inr(snap["cap_remaining_paise"]) if snap["cap_active"] and snap["cap_remaining_paise"] is not None else None,
            "is_good_cycle": snap["is_good_cycle"],
            "spending_pool": format_inr(snap["spending_balance_paise"]),
            "savings_separate": format_inr(snap["savings_balance_paise"]),
            "set_aside": format_inr(snap["set_aside_paise"]),
            "unpaid_bills": format_inr(snap["committed_bills_paise"]),
            "unbilled_credit_card": format_inr(snap["unbilled_cc_paise"]),
            "trust_check": acct["label"],
        }

    if tool_name == "query_transactions":
        days = max(1, min(365, int(args.get("days") or 30)))
        limit = max(1, min(40, int(args.get("limit") or 15)))
        since = (date.today() - timedelta(days=days)).isoformat()
        cat_filter = str(args.get("category") or "").strip().lower()
        payee_q = str(args.get("payee_query") or "").strip().lower()
        worth_q = str(args.get("worth_it") or "").strip().lower()
        rows = conn.execute(
            "SELECT id, date_iso, payee, amount_paise, direction, kind, category, worth_it FROM transactions WHERE profile_id = ? AND date_iso >= ? ORDER BY date_iso DESC, created_at DESC",
            (pid, since),
        ).fetchall()
        matched: list[dict[str, Any]] = []
        total_debit = 0
        total_credit = 0
        for r in rows:
            if cat_filter and str(r["category"]).lower() != cat_filter:
                continue
            if payee_q and payee_q not in str(r["payee"]).lower():
                continue
            if worth_q in {"yes", "no"} and str(r["worth_it"] or "") != worth_q:
                continue
            amt = int(r["amount_paise"])
            if str(r["kind"]) == "expense" and str(r["direction"]) == "debit":
                total_debit += amt
            elif str(r["direction"]) == "credit" and str(r["kind"]) == "income":
                total_credit += amt
            if len(matched) < limit:
                matched.append({
                    "tx_id": str(r["id"]),
                    "date": str(r["date_iso"]),
                    "payee": str(r["payee"]),
                    "amount": format_inr(amt),
                    "direction": str(r["direction"]),
                    "kind": str(r["kind"]),
                    "category": str(r["category"]),
                    "worth_it": r["worth_it"],
                })
        return {
            "window_days": days,
            "total_expense": format_inr(total_debit),
            "total_income": format_inr(total_credit),
            "matched_count": len(matched),
            "transactions": matched,
        }

    if tool_name == "get_bills_and_recurring":
        bills = conn.execute(
            "SELECT id, name, amount_paise, due_date_iso FROM recurring_bills WHERE profile_id = ? AND is_paid = 0 ORDER BY due_date_iso ASC",
            (pid,),
        ).fetchall()
        rec = detect_recurring_spends(facts)
        return {
            "unpaid_total": format_inr(snap["committed_bills_paise"]),
            "unpaid_bills": [
                {"bill_id": str(b["id"]), "name": str(b["name"]), "amount": format_inr(int(b["amount_paise"])), "due_date": str(b["due_date_iso"])}
                for b in bills
            ],
            "recurring": [
                {"payee": r["payee"], "cadence": r["cadence"], "amount": format_inr(r["amount_paise"]), "monthly_est": format_inr(r["monthly_est_paise"]), "next_due": r["next_due_iso"]}
                for r in rec[:8]
            ],
        }

    if tool_name == "get_promises_and_leaks":
        active = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1",
            (pid,),
        ).fetchone()
        past = conn.execute(
            "SELECT text, outcome FROM promises WHERE profile_id = ? AND outcome != 'active' ORDER BY created_at DESC LIMIT 5",
            (pid,),
        ).fetchall()
        leaks = compute_worth_it_summary(facts)
        ms = get_monthly_savings_summary(conn, profile)
        snaps = [
            dict(r)
            for r in conn.execute(
                "SELECT date_iso, opening_allowed_paise FROM daily_snapshots WHERE profile_id = ? ORDER BY date_iso DESC LIMIT 14",
                (pid,),
            ).fetchall()
        ]
        consistency = compute_rolling_consistency(facts, snapshots=snaps, today_date_iso=today_iso(), window_days=7)
        active_info = None
        if active:
            pe = evaluate_structured_promise(
                dict(active),
                facts,
                today_date_iso=today_iso(),
                cycle_start_iso=str(snap["cycle_start_iso"]),
                saved_period_paise=int(ms["total_saved_month_paise"]),
                cap_active=bool(snap["cap_active"]),
                is_good_cycle=snap["is_good_cycle"],
                remaining_today_paise=int(view.remaining_today_paise),
            )
            active_info = {
                "promise_id": str(active["id"]),
                "text": str(active["text"]),
                "progress": str(pe["summary"]) or compute_promise_progress(str(active["text"]), str(active["week_start_iso"]), facts),
                "status": str(pe["status"]),
                "taper_mode": str(pe["taper_mode"]),
            }
        return {
            "active_promise": active_info,
            "consistency_7d": consistency,
            "past_promises": [{"text": str(p["text"]), "outcome": str(p["outcome"])} for p in past],
            "not_worth_total": format_inr(leaks["not_worth_total_paise"]),
            "not_worth_count": leaks["not_worth_count"],
            "leak_lines": leaks["leak_lines"],
            "suggested_promise": leaks["suggested_promise"],
        }

    if tool_name == "get_budget_and_goal_status":
        ms = get_monthly_savings_summary(conn, profile)
        gp = snap["goal_pacing"]
        cats = compute_category_totals(facts, since_iso=snap["cycle_start_iso"])
        return {
            "cashflow_shape": snap["cashflow_shape"],
            "saving_style": snap["saving_style"],
            "cycle_cap": format_inr(snap["cycle_cap_paise"]) if snap["cycle_cap_paise"] else None,
            "cycle_spent_plus_bills": format_inr(snap["cap_committed_total_paise"]),
            "cap_remaining": format_inr(snap["cap_remaining_paise"]) if snap["cap_remaining_paise"] is not None else None,
            "is_good_cycle": snap["is_good_cycle"],
            "save_first_target": format_inr(snap["save_first_target_paise"]) if snap["save_first_target_paise"] else None,
            "save_first_pct": snap["save_first_pct"],
            "locked_this_cycle": format_inr(snap["locked_this_cycle_paise"]),
            "saved_this_month_total": format_inr(int(ms["total_saved_month_paise"])),
            "locked_this_month": format_inr(int(ms["locked_month_paise"])),
            "swept_this_month": format_inr(int(ms["swept_month_paise"])),
            "avoided_in_buy_separate": format_inr(int(ms["skipped_month_paise"])),
            "goal": {
                "label": str(profile["set_aside_label"] or profile["resolution_text"] or "Set aside goal"),
                "saved": format_inr(int(snap["set_aside_paise"])),
                "target": format_inr(int(profile["set_aside_target_paise"] or 0)) if gp["has_goal"] else None,
                "remaining": format_inr(int(gp["remaining_paise"])),
                "percent": int(gp["percent"]),
                "required_per_day": format_inr(int(gp["required_per_day_paise"])) if gp["required_per_day_paise"] else None,
                "required_per_week": format_inr(int(gp["required_per_week_paise"])) if gp["required_per_week_paise"] else None,
                "status": str(gp["status"]),
                "target_date": str(profile["set_aside_target_date"] or "") or None,
            },
            "cycle_categories": [
                {"category": c["category"], "total": format_inr(c["total_paise"]), "count": c["count"]}
                for c in cats[:6]
            ],
        }

    if tool_name == "simulate_buy":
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
        gp = snap["goal_pacing"]
        goal_pct = min(100, round((paise * 100) / int(gp["remaining_paise"]))) if (gp["has_goal"] and int(gp["remaining_paise"]) > 0) else None
        return {
            "summary": calc["plain_sentence"],
            "today_after": format_inr(abs(int(calc["today_after_paise"]))) + (" over" if int(calc["today_after_paise"]) < 0 else " left"),
            "tomorrow_after": format_inr(int(calc["tomorrow_after_paise"])) if calc["tomorrow_after_paise"] is not None else None,
            "dips_into_set_aside": bool(calc["dips_into_set_aside"]),
            "dips_into_bills": bool(calc["dips_into_bills"]),
            "share_of_remaining_goal_pct": goal_pct,
        }

    if tool_name == "list_goals":
        gp = snap["goals_plan"]
        return {
            "unallocated_set_aside": format_inr(int(gp["unallocated_set_aside_paise"])),
            "total_required_per_day": format_inr(int(gp["total_required_per_day_paise"])),
            "shortfall_per_day": format_inr(int(gp["shortfall_per_day_paise"])),
            "goals": [
                {
                    "goal_id": str(g["id"]),
                    "name": str(g["name"]),
                    "kind": str(g["kind"]),
                    "priority": str(g["priority"]),
                    "saved": format_inr(int(g["saved_paise"])),
                    "target": format_inr(int(g["target_paise"])),
                    "percent": int(g["percent"]),
                    "required_per_day": format_inr(int(g["required_per_day_paise"])) if g.get("required_per_day_paise") else None,
                    "target_date": g.get("target_date_iso"),
                    "status": str(g["status"]),
                }
                for g in gp["goals"]
            ],
        }

    if tool_name == "get_memories":
        mems = get_agent_memories(conn, pid, active_only=True)
        return {
            "memories": [
                {"memory_id": str(m["id"]), "category": str(m["category"]), "content": str(m["content"])}
                for m in mems
            ]
        }

    return {"error": f"Unknown read tool: {tool_name}"}


def execute_write_action(conn: sqlite3.Connection, profile: sqlite3.Row, action_type: str, args: dict[str, Any]) -> dict[str, Any]:
    """Deterministic Python executor for all Pip write actions (used by both auto mode and approved HITL cards)."""
    pid = str(profile["id"])

    if action_type == "log_transaction":
        paise = parse_inr_to_paise(args.get("amount_inr"))
        if not paise or paise <= 0:
            return {"ok": False, "error": "Enter a valid positive amount."}
        direction = "credit" if str(args.get("direction") or "debit").lower() == "credit" else "debit"
        cat = str(args.get("category") or ("Income" if direction == "credit" else "Other")).strip().title()
        if cat not in _VALID_CATS:
            cat = "Income" if direction == "credit" else "Other"
        dt = str(args.get("date_iso") or today_iso()).strip()
        try:
            date.fromisoformat(dt)
        except ValueError:
            dt = today_iso()
        payee = str(args.get("payee") or ("Income" if direction == "credit" else "Expense")).strip()[:100]
        aside_add = parse_inr_to_paise(args.get("set_aside_add_inr")) if direction == "credit" else 0
        if aside_add and aside_add > 0:
            conn.execute("UPDATE profiles SET set_aside_paise = set_aside_paise + ? WHERE id = ?", (aside_add, pid))
            record_savings_lock(conn, pid, aside_add, kind="inflow_lock", note=f"Pip: {payee}")
        res = record_transaction(
            conn,
            profile,
            date_iso=dt,
            amount_paise=paise,
            direction=direction,
            payee=payee,
            category=cat,
            source="pip",
            explicit_kind="income" if direction == "credit" else "expense",
        )
        recalculate_today_snapshot(conn, pid)
        msg = f"Logged {format_inr(paise)} {'income' if direction == 'credit' else 'expense'} ({payee})"
        return {"ok": True, "tx_id": res["tx_id"], "summary": msg}

    if action_type == "edit_transaction":
        tx_id = str(args.get("tx_id") or "").strip()
        tx = conn.execute("SELECT * FROM transactions WHERE id = ? AND profile_id = ?", (tx_id, pid)).fetchone()
        if tx is None:
            return {"ok": False, "error": f"Transaction {tx_id} not found."}
        new_amt = int(tx["amount_paise"])
        if args.get("amount_inr"):
            parsed = parse_inr_to_paise(args.get("amount_inr"))
            if not parsed or parsed <= 0:
                return {"ok": False, "error": "Invalid amount_inr."}
            new_amt = parsed
        new_payee = str(args.get("payee") or tx["payee"]).strip()[:120]
        new_cat = str(args.get("category") or tx["category"]).strip().title()
        if new_cat not in _VALID_CATS:
            new_cat = str(tx["category"])
        new_dt = str(args.get("date_iso") or tx["date_iso"]).strip()
        try:
            date.fromisoformat(new_dt)
        except ValueError:
            new_dt = str(tx["date_iso"])
        conn.execute(
            "UPDATE transactions SET amount_paise = ?, payee = ?, category = ?, date_iso = ? WHERE id = ? AND profile_id = ?",
            (new_amt, new_payee, new_cat, new_dt, tx_id, pid),
        )
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "tx_id": tx_id, "summary": f"Updated {new_payee} to {format_inr(new_amt)} [{new_cat}]"}

    if action_type == "delete_transaction":
        tx_id = str(args.get("tx_id") or "").strip()
        tx = conn.execute("SELECT payee, amount_paise FROM transactions WHERE id = ? AND profile_id = ?", (tx_id, pid)).fetchone()
        if tx is None:
            return {"ok": False, "error": f"Transaction {tx_id} not found."}
        conn.execute("DELETE FROM transactions WHERE id = ? AND profile_id = ?", (tx_id, pid))
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "tx_id": tx_id, "summary": f"Deleted {tx['payee']} ({format_inr(int(tx['amount_paise']))})"}

    if action_type == "add_bill":
        amt = parse_inr_to_paise(args.get("amount_inr"))
        if not amt or amt <= 0:
            return {"ok": False, "error": "Invalid bill amount."}
        name = str(args.get("name") or "Bill").strip()[:80]
        due = str(args.get("due_date_iso") or (date.today() + timedelta(days=5)).isoformat()).strip()
        try:
            date.fromisoformat(due)
        except ValueError:
            return {"ok": False, "error": "Invalid due_date_iso (use YYYY-MM-DD)."}
        bid = "bill-" + uuid.uuid4().hex[:8]
        conn.execute(
            "INSERT INTO recurring_bills(id, profile_id, name, amount_paise, due_date_iso, is_paid, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (bid, pid, name, amt, due, _now_iso()),
        )
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "bill_id": bid, "summary": f"Added bill {name} ({format_inr(amt)}, due {due})"}

    if action_type == "mark_bill_paid":
        bid = str(args.get("bill_id") or "").strip()
        bname = str(args.get("bill_name") or "").strip()
        bill = None
        if bid:
            bill = conn.execute("SELECT * FROM recurring_bills WHERE id = ? AND profile_id = ?", (bid, pid)).fetchone()
        if bill is None and bname:
            bill = conn.execute(
                "SELECT * FROM recurring_bills WHERE profile_id = ? AND lower(name) LIKE ? AND is_paid = 0 LIMIT 1",
                (pid, f"%{bname.lower()}%"),
            ).fetchone()
        if bill is None:
            return {"ok": False, "error": "Matching unpaid bill not found."}
        conn.execute("UPDATE recurring_bills SET is_paid = 1 WHERE id = ? AND profile_id = ?", (bill["id"], pid))
        if args.get("log_payment", True):
            record_transaction(
                conn,
                profile,
                date_iso=today_iso(),
                amount_paise=int(bill["amount_paise"]),
                direction="debit",
                payee=str(bill["name"]),
                category="Bills",
                source="pip",
                explicit_kind="bill_payment",
            )
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "bill_id": str(bill["id"]), "summary": f"Marked bill {bill['name']} ({format_inr(int(bill['amount_paise']))}) paid"}

    if action_type == "create_promise":
        txt = str(args.get("text") or "").strip()[:160]
        if not txt:
            return {"ok": False, "error": "Promise text is required."}
        rt = str(args.get("rule_type") or "custom_habit").strip().lower()
        if rt not in {"category_cap", "count_cap", "budget_adherence", "savings_target", "custom_habit"}:
            rt = "custom_habit"
        per = str(args.get("period") or "week").strip().lower()
        if per not in {"week", "cycle", "month"}:
            per = "week"
        lim_p = parse_inr_to_paise(args.get("limit_inr")) if args.get("limit_inr") else None
        max_c = int(args["max_count"]) if args.get("max_count") is not None else None
        nxt_t = int(args["next_period_target"]) if args.get("next_period_target") is not None else None
        conn.execute("UPDATE promises SET outcome = 'partial' WHERE profile_id = ? AND outcome = 'active'", (pid,))
        pr_id = "p-" + uuid.uuid4().hex[:8]
        conn.execute(
            """
            INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at,
                                 rule_type, category, limit_paise, max_count, next_period_target, period, retry_count, check_ins_json)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, 0, '[]')
            """,
            (pr_id, pid, get_week_start_iso(), txt, _now_iso(), rt, str(args.get("category") or "").strip()[:40] or None, lim_p, max_c, nxt_t, per),
        )
        return {"ok": True, "promise_id": pr_id, "summary": f"Set promise: {txt}"}

    if action_type == "update_promise_outcome":
        outcome = str(args.get("outcome") or "").strip().lower()
        if outcome not in _VALID_OUTCOMES:
            return {"ok": False, "error": "Outcome must be kept, partial, or missed."}
        pr_id = str(args.get("promise_id") or "").strip()
        if not pr_id:
            row = conn.execute("SELECT id FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1", (pid,)).fetchone()
            pr_id = str(row["id"]) if row else ""
        if not pr_id:
            return {"ok": False, "error": "No active promise found."}
        cur = conn.execute("UPDATE promises SET outcome = ? WHERE id = ? AND profile_id = ?", (outcome, pr_id, pid))
        if cur.rowcount == 0:
            return {"ok": False, "error": "Promise not found."}
        return {"ok": True, "promise_id": pr_id, "summary": f"Marked promise as {outcome}"}

    if action_type == "update_budget_or_goal":
        updates: list[str] = []
        params: list[Any] = []
        if args.get("saving_style"):
            updates.append("saving_style = ?")
            params.append(normalize_saving_style(str(args["saving_style"])))
        if args.get("cashflow_shape"):
            updates.append("cashflow_shape = ?")
            params.append(normalize_cashflow_shape(str(args["cashflow_shape"])))
        if args.get("cycle_cap_inr") is not None and str(args.get("cycle_cap_inr")).strip() != "":
            cap_p = parse_inr_to_paise(args.get("cycle_cap_inr"))
            if cap_p is not None:
                updates.append("cycle_cap_paise = ?")
                params.append(cap_p)
        if args.get("cycle_cap_buffer_pct") is not None:
            updates.append("cycle_cap_buffer_pct = ?")
            params.append(max(0, min(50, int(args["cycle_cap_buffer_pct"]))))
        if args.get("save_first_target_inr") is not None and str(args.get("save_first_target_inr")).strip() != "":
            sf_p = parse_inr_to_paise(args.get("save_first_target_inr"))
            if sf_p is not None:
                updates.append("save_first_target_paise = ?")
                params.append(sf_p)
        if args.get("save_first_pct") is not None:
            updates.append("save_first_pct = ?")
            params.append(max(0, min(90, int(args["save_first_pct"]))))
        if args.get("target_runway_days") is not None:
            updates.append("target_runway_days = ?")
            params.append(max(7, min(365, int(args["target_runway_days"]))))
        if args.get("goal_label"):
            updates.append("set_aside_label = ?")
            params.append(str(args["goal_label"]).strip()[:60])
        if args.get("goal_target_inr") is not None and str(args.get("goal_target_inr")).strip() != "":
            gt_p = parse_inr_to_paise(args.get("goal_target_inr"))
            if gt_p is not None:
                updates.append("set_aside_target_paise = ?")
                params.append(gt_p)
        if args.get("goal_target_date"):
            gd = str(args["goal_target_date"]).strip()
            try:
                date.fromisoformat(gd)
                updates.append("set_aside_target_date = ?")
                params.append(gd)
            except ValueError:
                pass
        if not updates:
            return {"ok": False, "error": "No valid budget or goal fields provided."}
        params.append(pid)
        conn.execute(f"UPDATE profiles SET {', '.join(updates)} WHERE id = ?", params)
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "summary": f"Updated budget/goal settings ({len(updates)} field{'s' if len(updates) != 1 else ''})"}

    if action_type == "add_goal":
        t_paise = parse_inr_to_paise(args.get("target_inr"))
        if not t_paise or t_paise <= 0:
            return {"ok": False, "error": "Invalid target_inr."}
        name = str(args.get("name") or "Goal").strip()[:80]
        kind = str(args.get("kind") or "save_goal").strip().lower()
        if kind not in {"save_goal", "planned_buy"}:
            kind = "save_goal"
        prio = str(args.get("priority") or "want").strip().lower()
        if prio not in {"must", "want", "someday"}:
            prio = "want"
        dt_val = str(args.get("target_date_iso") or "").strip() or None
        if dt_val:
            try:
                date.fromisoformat(dt_val)
            except ValueError:
                dt_val = None
        gid = "g-" + uuid.uuid4().hex[:8]
        conn.execute(
            "INSERT INTO goals(id, profile_id, name, kind, priority, target_paise, saved_paise, target_date_iso, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 'active', ?)",
            (gid, pid, name, kind, prio, t_paise, dt_val, _now_iso()),
        )
        return {"ok": True, "goal_id": gid, "summary": f"Added goal {name} ({format_inr(t_paise)}, {prio})"}

    if action_type == "allocate_goal_funds":
        gid = str(args.get("goal_id") or "").strip()
        amt = parse_inr_to_paise(args.get("amount_inr"))
        if not gid or not amt or amt <= 0:
            return {"ok": False, "error": "Provide goal_id and positive amount_inr."}
        snap = get_or_lock_today_snapshot(conn, profile)
        unalloc = int(snap["goals_plan"]["unallocated_set_aside_paise"])
        goal = conn.execute("SELECT * FROM goals WHERE id = ? AND profile_id = ?", (gid, pid)).fetchone()
        if goal is None:
            return {"ok": False, "error": "Goal not found."}
        rem = max(0, int(goal["target_paise"]) - int(goal["saved_paise"]))
        add = min(amt, unalloc, rem)
        if add <= 0:
            return {"ok": False, "error": "No unallocated Set aside available or goal already funded."}
        new_saved = int(goal["saved_paise"]) + add
        new_st = "funded" if new_saved >= int(goal["target_paise"]) else str(goal["status"])
        conn.execute("UPDATE goals SET saved_paise = ?, status = ? WHERE id = ? AND profile_id = ?", (new_saved, new_st, gid, pid))
        return {"ok": True, "goal_id": gid, "summary": f"Allocated {format_inr(add)} to {goal['name']}"}

    if action_type == "mark_goal_bought":
        gid = str(args.get("goal_id") or "").strip()
        goal = conn.execute("SELECT * FROM goals WHERE id = ? AND profile_id = ?", (gid, pid)).fetchone()
        if goal is None:
            return {"ok": False, "error": "Goal not found."}
        saved = int(goal["saved_paise"])
        target = int(goal["target_paise"])
        conn.execute("UPDATE profiles SET set_aside_paise = MAX(0, set_aside_paise - ?) WHERE id = ?", (saved, pid))
        conn.execute("UPDATE goals SET status = 'bought', saved_paise = 0 WHERE id = ? AND profile_id = ?", (gid, pid))
        record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=target,
            direction="debit",
            payee=str(goal["name"]),
            category="Shopping",
            source="goal_buy",
            explicit_kind="expense",
        )
        recalculate_today_snapshot(conn, pid)
        return {"ok": True, "goal_id": gid, "summary": f"Marked {goal['name']} bought ({format_inr(target)})"}

    if action_type == "save_memory":
        content = str(args.get("content") or "").strip()[:240]
        if not content:
            return {"ok": False, "error": "Memory content is empty."}
        cat = str(args.get("category") or "preference").strip().lower()
        if cat not in _VALID_MEM_CATS:
            cat = "preference"
        mid = "mem-" + uuid.uuid4().hex[:8]
        conn.execute(
            "INSERT INTO agent_memories(id, profile_id, category, content, source, active, created_at) VALUES (?, ?, ?, ?, 'agent_approved', 1, ?)",
            (mid, pid, cat, content, _now_iso()),
        )
        return {"ok": True, "memory_id": mid, "summary": f"Saved memory: {content}"}

    if action_type == "forget_memory":
        mid = str(args.get("memory_id") or "").strip()
        cur = conn.execute("UPDATE agent_memories SET active = 0 WHERE id = ? AND profile_id = ?", (mid, pid))
        if cur.rowcount == 0:
            return {"ok": False, "error": f"Memory {mid} not found."}
        return {"ok": True, "memory_id": mid, "summary": f"Forgot memory {mid}"}

    return {"ok": False, "error": f"Unsupported action: {action_type}"}


def approve_pending_action(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    action_id: str,
    *,
    always_allow: bool = False,
) -> dict[str, Any]:
    pid = str(profile["id"])
    row = conn.execute(
        "SELECT * FROM agent_pending_actions WHERE id = ? AND profile_id = ? AND status = 'pending'",
        (action_id, pid),
    ).fetchone()
    if row is None:
        return {"ok": False, "error": "Pending action not found or already resolved."}
    cap = str(row["capability"])
    action_type = str(row["action_type"])
    payload = json.loads(str(row["payload_json"]))
    res = execute_write_action(conn, profile, action_type, payload)
    if not res.get("ok"):
        log_agent_activity(
            conn,
            pid,
            actor="user",
            event_type="error",
            capability=cap,
            tool_name=action_type,
            user_summary=f"Failed: {row['summary_text']}",
            detail={"action_id": action_id, "error": res.get("error"), "payload": _sanitize_args(payload)},
            status="error",
        )
        conn.commit()
        return res

    new_status = "approved_always" if always_allow else "approved_once"
    conn.execute(
        "UPDATE agent_pending_actions SET status = ?, resolved_at = ? WHERE id = ?",
        (new_status, _now_iso(), action_id),
    )
    log_agent_activity(
        conn,
        pid,
        actor="user",
        event_type="action_approved_always" if always_allow else "action_approved_once",
        capability=cap,
        tool_name=action_type,
        user_summary=str(res.get("summary") or row["summary_text"]),
        detail={"action_id": action_id, "always_allow": always_allow, "payload": _sanitize_args(payload)},
        status="ok",
    )
    if always_allow and cap in CAPABILITY_COLUMNS:
        col = CAPABILITY_COLUMNS[cap]
        update_agent_settings(conn, pid, **{col: "auto"})
        log_agent_activity(
            conn,
            pid,
            actor="user",
            event_type="permission_changed",
            capability=cap,
            tool_name="update_agent_settings",
            user_summary=f"{CAPABILITY_LABELS[cap]} switched to Always allow",
            detail={"capability": cap, "new_mode": "auto"},
            status="ok",
        )
    conn.commit()
    return {"ok": True, "summary": str(res.get("summary") or row["summary_text"]), "always_allow": always_allow}


def dismiss_pending_action(conn: sqlite3.Connection, profile: sqlite3.Row, action_id: str) -> bool:
    pid = str(profile["id"])
    row = conn.execute(
        "SELECT * FROM agent_pending_actions WHERE id = ? AND profile_id = ? AND status = 'pending'",
        (action_id, pid),
    ).fetchone()
    if row is None:
        return False
    conn.execute(
        "UPDATE agent_pending_actions SET status = 'dismissed', resolved_at = ? WHERE id = ?",
        (_now_iso(), action_id),
    )
    log_agent_activity(
        conn,
        pid,
        actor="user",
        event_type="action_dismissed",
        capability=str(row["capability"]),
        tool_name=str(row["action_type"]),
        user_summary=f"Dismissed: {row['summary_text']}",
        detail={"action_id": action_id},
        status="ok",
    )
    conn.commit()
    return True


async def run_pip_turn(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    user_text: str,
    *,
    display_lang: str = "en-IN",
    max_steps: int = 3,
) -> dict[str, Any]:
    """Run one bounded Pip autonomous turn with permission-gated read/write tools and activity logging."""
    pid = str(profile["id"])
    clean_text = (user_text or "").strip()[:800]
    if not clean_text:
        return {"ok": False, "error": "Please enter a message for Pip."}

    settings = get_agent_settings(conn, pid)
    if not settings["enabled"]:
        return {
            "ok": False,
            "disabled": True,
            "error": "Pip is currently turned off. Re-enable Pip in Pip Controls to chat.",
        }

    user_msg_id = "msg-" + uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT INTO agent_messages(id, profile_id, role, content, tools_json, created_at) VALUES (?, ?, 'user', ?, '[]', ?)",
        (user_msg_id, pid, clean_text, _now_iso()),
    )
    conn.commit()

    recent_rows = get_agent_messages(conn, pid, limit=12)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(conn, profile, settings, display_lang=display_lang)}
    ]
    for r in recent_rows:
        messages.append({"role": str(r["role"]), "content": str(r["content"])})

    visible = _visible_tools(settings)
    tools_used: list[str] = []
    pending_created: list[str] = []
    executed_summaries: list[str] = []
    final_reply = ""
    turn_started = time.monotonic()

    for step in range(max(1, max_steps)):
        resp = await chat_with_tools_105b(
            messages,
            tools=visible if visible else None,
            tool_choice="auto" if visible else "none",
        )
        if not resp.get("ok"):
            err_msg = str(resp.get("error") or "Pip could not reach Sarvam 105B.")
            log_agent_activity(
                conn,
                pid,
                actor="pip",
                event_type="error",
                capability="system",
                tool_name="chat_with_tools_105b",
                user_summary="Pip encountered a service error",
                detail={"step": step, "error": err_msg},
                status="error",
            )
            conn.commit()
            return {"ok": False, "error": err_msg}

        choices = ((resp.get("data") or {}).get("choices")) or []
        if not choices:
            break
        msg = choices[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            final_reply = str(msg.get("content") or "").strip()
            break

        messages.append(
            {
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls[:4]:
            t_start = time.monotonic()
            fn = tc.get("function") or {}
            t_name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args = {}

            meta = TOOL_META.get(t_name)
            if not meta:
                tool_result: dict[str, Any] = {"error": f"Unknown tool: {t_name}"}
                status = "error"
                cap = "system"
                ev = "error"
                u_sum = f"Blocked unknown tool {t_name}"
            else:
                cap, kind = meta
                mode = _cap_mode(settings, cap)
                if mode == "off" or (kind == "write" and mode == "read"):
                    tool_result = {"error": f"Permission denied: {CAPABILITY_LABELS[cap]} is set to {mode}."}
                    status = "blocked"
                    ev = "error"
                    u_sum = f"Blocked {t_name} ({CAPABILITY_LABELS[cap]} is {mode})"
                elif kind == "read":
                    tool_result = execute_read_tool(conn, profile, t_name, args)
                    status = "ok"
                    ev = "tool_read"
                    u_sum = f"Read {CAPABILITY_LABELS[cap]} ({TOOL_LABELS.get(t_name, t_name)})"
                elif mode == "ask":
                    act_id = "actp-" + uuid.uuid4().hex[:8]
                    summary_txt = _summarize_proposed_action(conn, pid, t_name, args)
                    conn.execute(
                        """
                        INSERT INTO agent_pending_actions
                        (id, profile_id, message_id, capability, action_type, payload_json, summary_text, status, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                        """,
                        (act_id, pid, None, cap, t_name, json.dumps(_sanitize_args(args), ensure_ascii=False), summary_txt, _now_iso()),
                    )
                    pending_created.append(act_id)
                    tool_result = {"status": "pending_approval", "action_id": act_id, "summary": summary_txt}
                    status = "pending"
                    ev = "action_proposed"
                    u_sum = f"Asked permission: {summary_txt}"
                else:  # auto
                    res = execute_write_action(conn, profile, t_name, args)
                    tool_result = res
                    if res.get("ok"):
                        status = "ok"
                        ev = "action_executed"
                        u_sum = str(res.get("summary") or t_name)
                        executed_summaries.append(u_sum)
                    else:
                        status = "error"
                        ev = "error"
                        u_sum = f"Failed {t_name}: {res.get('error')}"

            tools_used.append(t_name)
            dur_ms = int((time.monotonic() - t_start) * 1000)
            log_agent_activity(
                conn,
                pid,
                actor="pip",
                event_type=ev,
                capability=cap,
                tool_name=t_name,
                user_summary=u_sum,
                detail={"step": step, "duration_ms": dur_ms, "args": _sanitize_args(args), "result_status": status},
                status=status,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or t_name),
                    "name": t_name,
                    "content": json.dumps(tool_result, ensure_ascii=False),
                }
            )
        conn.commit()

    if not final_reply:
        if executed_summaries:
            final_reply = "Done: " + "; ".join(executed_summaries) + "."
        elif pending_created:
            final_reply = "I queued the proposed action(s) below for your approval. Choose Allow this time, Always allow, or Dismiss."
        else:
            final_reply = "I checked your ledger figures, but could not finish a response right now. Please try rephrasing."

    asst_msg_id = "msg-" + uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT INTO agent_messages(id, profile_id, role, content, tools_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?)",
        (asst_msg_id, pid, final_reply, json.dumps(tools_used), _now_iso()),
    )
    if pending_created:
        placeholders = ",".join("?" for _ in pending_created)
        conn.execute(
            f"UPDATE agent_pending_actions SET message_id = ? WHERE id IN ({placeholders})",
            (asst_msg_id, *pending_created),
        )
    log_agent_activity(
        conn,
        pid,
        actor="pip",
        event_type="chat_turn",
        capability="system",
        tool_name="run_pip_turn",
        user_summary=f"Replied to “{clean_text[:80]}”",
        detail={"duration_ms": int((time.monotonic() - turn_started) * 1000), "tools_used": tools_used, "pending_count": len(pending_created)},
        status="ok",
    )
    conn.commit()
    return {
        "ok": True,
        "message_id": asst_msg_id,
        "transcript": clean_text,
        "answer": final_reply,
        "tools_used": tools_used,
        "pending_actions": pending_created,
        "executed_summaries": executed_summaries,
    }


async def run_pip_voice_turn(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    *,
    display_lang: str = "en-IN",
    spoken_lang: str = "unknown",
) -> dict[str, Any]:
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
        return {"ok": False, "error": "Could not hear a message. Try speaking clearly."}
    return await run_pip_turn(conn, profile, transcript, display_lang=display_lang)
