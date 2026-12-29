"""Clearly labelled Demo Mode seed so judges can explore every Pocksy rule in one tap."""

from __future__ import annotations

from datetime import date, timedelta
import sqlite3
import uuid

from app.db import _now_iso, bind_session_profile, get_week_start_iso, set_display_lang
from app.domain.daily_budget import compute_opening_allowed_paise, compute_spendable_pool_paise


def create_demo_profile(conn: sqlite3.Connection, session_token: str) -> str:
    """Create a fresh, clearly labelled demo profile scoped strictly to this visitor session."""
    # Delete ONLY this session's previous demo profile (never wipe other visitors' demos!).
    existing = conn.execute(
        "SELECT profile_id FROM sessions WHERE token = ?",
        (session_token,),
    ).fetchone()
    if existing and existing["profile_id"]:
        conn.execute(
            "DELETE FROM profiles WHERE id = ? AND is_demo = 1",
            (existing["profile_id"],),
        )

    today = date.today()
    next_inflow = (today + timedelta(days=11)).isoformat()
    profile_id = "demo-" + uuid.uuid4().hex[:8]

    # Start-of-today pooled spending = ₹7,500 (SBI) + ₹2,000 (UPI Lite) = ₹9,500
    # After today's ₹240 logged spends -> live derived pooled = ₹9,260 (₹7,360 SBI + ₹1,900 UPI Lite)
    # Savings kept separate = ₹15,000 (excluded from daily number)
    # Set aside = ₹3,500 (goal target ₹20,000 '2-month cushion')
    # Upcoming unpaid bill = ₹500 (Wi-Fi bill due in 4d)
    # Unbilled Slice CC = ₹0 net (₹450 spend - ₹450 bill payment)
    # Spendable pool start-of-day = ₹9,500 - ₹3,500 - ₹500 = ₹5,500 over 11 days => ₹500/day fixed!
    check_2d = (today - timedelta(days=2)).isoformat() + "T00:00:00"
    check_1d = (today - timedelta(days=1)).isoformat() + "T00:00:00"
    conn.execute(
        """
        INSERT INTO profiles
        (id, is_demo, user_name, income_pattern, main_problem, resolution_text,
         resolution_goal_summary, next_inflow_date, cycle_days, set_aside_paise,
         set_aside_target_paise, set_aside_label, set_aside_target_date, display_lang,
         opening_baseline_balance_paise, last_balance_checked_at,
         last_check_gap_paise, last_check_tracked_delta_paise, last_check_actual_delta_paise,
         created_at)
        VALUES (?, 1, ?, ?, ?, ?, ?, ?, 30, ?, ?, ?, ?, 'en-IN', ?, ?, ?, ?, ?, ?)
        """,
        (
            profile_id,
            "Riya Sharma",
            "lump_sum",
            "Small daily spends",
            "Keep my spending steady so I end 2027 with a 2-month cushion.",
            "Steady daily pacing toward a 2-month cushion",
            next_inflow,
            350000,   # ₹3,500 Set aside
            2000000,  # ₹20,000 target
            "2-month cushion",
            (today + timedelta(days=90)).isoformat(),
            1046700,  # ₹10,467 opening checked baseline
            check_2d,
            -8000,    # -₹80 gap saved at last check
            -100000,  # -₹1,000 tracked delta before last check
            -108000,  # -₹1,080 actual delta before last check
            _now_iso(),
        ),
    )

    acc_sbi = f"{profile_id}-sbi"
    acc_hdfc_sav = f"{profile_id}-sav"
    acc_cc = f"{profile_id}-cc"
    acc_lite = f"{profile_id}-lite"
    acc_new = f"{profile_id}-new"

    # SBI opening at d(2)T00:00:00 = ₹8,467 minus post-checkouts (450 + 318 + 199 + 140 = ₹1,107) => ₹7,360 live (₹7,500 start-of-day)
    # UPI Lite opening at d(1)T00:00:00 = ₹2,000 minus today (60 + 20 + 20 = ₹100) => ₹1,900 live (₹2,000 start-of-day)
    accounts = [
        (acc_sbi, "sbi-1969", "SBI Spending · 1969", "spending", 846700, check_2d, 0),
        (acc_lite, "upi_lite", "UPI Lite Pocket", "upi_lite_pocket", 200000, check_1d, 0),
        (acc_hdfc_sav, "hdfc-4821", "HDFC Savings · 4821", "savings", 1500000, check_2d, 0),
        (acc_cc, "slice-cc-3171", "Slice Card · 3171", "credit_card", 0, None, 0),
        (acc_new, "icici-7734", "ICICI · 7734", "spending", 0, None, 1),
    ]
    for row in accounts:
        conn.execute(
            """
            INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (row[0], profile_id, row[1], row[2], row[3], row[4], row[5], row[6]),
        )

    # Committed upcoming bill (Wi-Fi ₹500 unpaid before next inflow; Mobile recharge paid)
    conn.execute(
        """
        INSERT INTO recurring_bills(id, profile_id, name, amount_paise, due_date_iso, is_paid, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("dbill-" + uuid.uuid4().hex[:8], profile_id, "Wi-Fi broadband", 50000, (today + timedelta(days=4)).isoformat(), 0, _now_iso()),
    )
    conn.execute(
        """
        INSERT INTO recurring_bills(id, profile_id, name, amount_paise, due_date_iso, is_paid, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("dbill-" + uuid.uuid4().hex[:8], profile_id, "Mobile recharge", 29900, (today - timedelta(days=5)).isoformat(), 1, _now_iso()),
    )

    # Pending freelance/gig invoice (excluded from Safe today!)
    conn.execute(
        """
        INSERT INTO pending_invoices(id, profile_id, client_name, amount_paise, expected_date_iso, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """,
        ("dinv-" + uuid.uuid4().hex[:8], profile_id, "Poster design gig", 400000, (today + timedelta(days=6)).isoformat(), _now_iso()),
    )

    pool_start = compute_spendable_pool_paise(
        spending_accounts_balance_paise=950000,
        set_aside_paise=350000,
        unbilled_credit_card_paise=0,
        committed_bills_paise=50000,
    )
    opening = compute_opening_allowed_paise(pool_start, 11)
    conn.execute(
        """
        INSERT INTO daily_snapshots(profile_id, date_iso, opening_allowed_paise, pool_start_paise, days_remaining)
        VALUES (?, ?, ?, ?, ?)
        """,
        (profile_id, today.isoformat(), opening, pool_start, 11),
    )
    # Seed yesterday's finished-day snapshot: ₹777 allowed - (₹318 Swiggy + ₹199 OTT) = ₹260 leftover!
    conn.execute(
        """
        INSERT INTO daily_snapshots(profile_id, date_iso, opening_allowed_paise, pool_start_paise, days_remaining)
        VALUES (?, ?, ?, ?, ?)
        """,
        (profile_id, (today - timedelta(days=1)).isoformat(), 77700, 601700, 12),
    )

    d = lambda offset: (today - timedelta(days=offset)).isoformat()  # noqa: E731
    # Includes: today spends, duplicate ₹20 chai pair, late-night Swiggy 'no' leaks, Slice CC spend + bill transfer,
    # recurring monthly OTT subscription (2 occurrences 30d apart), own-name transfer check, UPI Lite top-up.
    txs = [
        ("Auto to metro", 6000, "debit", "expense", "Transport", None, acc_lite, d(0), None, None, "08:45"),
        ("Chai stall", 2000, "debit", "expense", "Food", None, acc_lite, d(0), None, None, "10:15"),
        ("Chai stall", 2000, "debit", "expense", "Food", None, acc_lite, d(0), "possible_duplicate", None, "16:20"),
        ("Canteen lunch", 14000, "debit", "expense", "Food", "635882243575", acc_sbi, d(0), None, None, "13:10"),
        ("Swiggy late order", 31800, "debit", "expense", "Food", "634877403500", acc_sbi, d(1), None, "no", "23:15"),
        ("Zomato late order", 26000, "debit", "expense", "Food", "634877403501", acc_sbi, d(3), None, "no", "22:50"),
        ("College bookstore", 45000, "debit", "expense", "Study", "311086732042", acc_cc, d(2), None, "yes", "14:30"),
        ("Slice bill payment", 45000, "debit", "card_payment", "Transfer", "311086732099", acc_sbi, d(2), None, None, "18:00"),
        ("StreamBox OTT", 19900, "debit", "expense", "Bills", "500112233445", acc_sbi, d(1), None, "yes", "09:00"),
        ("StreamBox OTT", 19900, "debit", "expense", "Bills", "500112233444", acc_sbi, d(31), None, "yes", "09:00"),
        ("Own savings transfer", 150000, "debit", "transfer", "Transfer", "385632276891", acc_sbi, d(3), None, None, "11:00"),
        ("RIYA SHARMA", 50000, "debit", "expense", "Other", None, acc_sbi, d(3), "possible_self_transfer", None, "17:40"),
        ("UPI Lite top-up", 50000, "debit", "pocket_topup", "Transfer", "392427990491", acc_sbi, d(4), None, None, "12:00"),
    ]
    tx_ids: list[str] = []
    for payee, amt, direction, kind, cat, utr, acc_id, dt, review_reason, worth_it, hhmm in txs:
        tx_id = "dtx-" + uuid.uuid4().hex[:8]
        tx_ids.append(tx_id)
        ref = tx_ids[1] if review_reason == "possible_duplicate" else None
        conn.execute(
            """
            INSERT INTO transactions
            (id, profile_id, date_iso, amount_paise, direction, kind, payee, category, utr,
             account_id, source, worth_it, needs_review_reason, review_ref_id, raw_note, receipt_file_path,
             tx_time_hhmm, confidence_json, source_lang, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'demo', ?, ?, ?, 'Sample demo item', NULL, ?, NULL, 'en-IN', ?)
            """,
            (tx_id, profile_id, dt, amt, direction, kind, payee, cat, utr, acc_id, worth_it, review_reason, ref, hhmm, _now_iso()),
        )

    conn.execute(
        """
        INSERT INTO goals(id, profile_id, name, kind, priority, target_paise, saved_paise, target_date_iso, status, created_at)
        VALUES (?, ?, ?, 'save_goal', 'must', ?, ?, ?, 'active', ?)
        """,
        (
            "dg-" + uuid.uuid4().hex[:8],
            profile_id,
            "2-month cushion",
            2000000,
            350000,
            (today + timedelta(days=90)).isoformat(),
            _now_iso(),
        ),
    )

    conn.execute(
        """
        INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at,
                             rule_type, category, max_count, period, retry_count, check_ins_json)
        VALUES (?, ?, ?, ?, 'active', ?, 'count_cap', 'Food', 0, 'week', 0, '[]')
        """,
        ("dp-" + uuid.uuid4().hex[:8], profile_id, get_week_start_iso(today), "Skip late-night food orders after 10 PM", _now_iso()),
    )

    bind_session_profile(conn, session_token, profile_id)
    set_display_lang(conn, "en-IN", session_token=session_token)
    conn.commit()
    return profile_id
