"""Integration tests across modular Pocksy routes, Demo Mode, Bills, Insights, Buy?, CSV, Languages & Undo."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

import app.db as db_module
import app.routes.capture as capture_routes
import app.routes.onboarding as onboarding_routes
from app.main import app


def _reset_db(tmp_path: Path, monkeypatch) -> TestClient:
    db_file = tmp_path / "test_pocksy.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    # Keep integration tests fast, offline, and free of live Sarvam credit calls
    monkeypatch.setattr(onboarding_routes, "sarvam_configured", lambda: False)
    monkeypatch.setattr(capture_routes, "sarvam_configured", lambda: False)
    db_module.init_db(db_file)
    return TestClient(app, follow_redirects=False)


def test_full_demo_and_core_flows(tmp_path: Path, monkeypatch) -> None:
    c = _reset_db(tmp_path, monkeypatch)

    # First visit redirects to onboarding
    r = c.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/onboarding"

    onb = c.get("/onboarding")
    assert onb.status_code == 200 and "Try Live Demo" in onb.text
    assert "Know what you can spend today without running out before payday." in onb.text
    assert "zero AI" not in onb.text

    # Start Live Demo
    r = c.post("/demo/start")
    assert r.status_code == 303

    # Home renders live derived pooled ₹9,260 (₹9,500 start-of-day minus ₹240 today), ₹3,500 Set aside, ₹500 bills, and ₹500 fixed daily target
    home = c.get("/")
    assert home.status_code == 200
    assert "Demo profile" in home.text
    assert "₹9,260" in home.text
    assert "₹3,500" in home.text
    assert "₹500 bills held" in home.text
    assert "You can still spend" in home.text
    assert "₹260 today" in home.text
    assert "₹9,500 − ₹3,500 set aside − ₹500 bills = ₹5,500 ÷ 11 days = ₹500, minus ₹240 spent" in home.text
    assert "Steady daily pacing toward a 2-month cushion" in home.text
    assert "<span>Fixed</span><strong>₹500</strong>" in home.text
    assert "Accounts" in home.text
    assert "Duplicate?" in home.text
    assert "Did you send this to yourself?" in home.text

    # Buy? includes plain-English daily framing AND real ledger impact without jargon
    buy = c.get("/buy?amount=2000&item=Shoes")
    assert buy.status_code == 200
    assert "zero AI" not in buy.text
    assert "This is 4 days of spending money. Buy it and ₹500 a day becomes ₹318." in buy.text
    assert "Safe today after buy" in buy.text
    assert "Spread over 3d" in buy.text

    # CSV import auto-merges exact UTR match (635882243575 exists in demo seed)
    csv_bytes = (
        "Date,Narration,Debit,Credit\n"
        "2026-12-26,UPI/DR/635882243575/CANTEEN/SBI,140,\n"
        "2026-12-26,UPI/DR/999888777666/METRO/SBI,45,\n"
    ).encode("utf-8")
    imp = c.post("/capture/statement", files={"statement": ("stmt.csv", csv_bytes, "text/csv")})
    assert imp.status_code == 303
    assert "Imported+1+new,+merged+1+exact+UTR+matches" in imp.headers["location"]

    # Review tabs render Bills, Insights (recurring StreamBox OTT + SVG pacing), Promise progress, Worth it? leaks
    rev = c.get("/review")
    assert rev.status_code == 200
    assert "Bills &amp; Goal" in rev.text
    assert "Wi-Fi broadband" in rev.text
    assert "StreamBox OTT" in rev.text
    assert "marked not worth it" in rev.text
    assert "Use as next week" in rev.text
    assert "Kept" in rev.text and "Partial" in rev.text and "Missed" in rev.text

    # Add a bill and confirm Fixed/Tomorrow pool updates cleanly
    b_res = c.post("/review/bills", data={"name": "Hostel mess", "amount": "500", "due_date_iso": "2026-12-29"})
    assert b_res.status_code == 303
    rev_after_bill = c.get("/review?tab=bills")
    assert "Hostel mess" in rev_after_bill.text

    # Mid-day confirmed inflow updates tomorrow preview while keeping today's fixed target locked
    before_home = c.get("/").text
    m_before = re.search(r"Tomorrow projects ₹([\d,]+)", before_home)
    assert m_before is not None
    tmrw_before = int(m_before.group(1).replace(",", ""))
    inc = c.post("/capture/income", data={"amount": "1000", "set_aside_add": "0", "source_label": "Refund"})
    assert inc.status_code == 303
    after_home = c.get("/").text
    assert "<span>Fixed</span><strong>₹500</strong>" in after_home
    m_after = re.search(r"Tomorrow projects ₹([\d,]+)", after_home)
    assert m_after is not None
    tmrw_after = int(m_after.group(1).replace(",", ""))
    assert tmrw_after == tmrw_before + 100

    # Language switch to Hindi works offline via static UI catalog, Urdu sets RTL + honest TTS note
    r_hi = c.post("/language", data={"lang": "hi-IN", "next": "/"})
    assert r_hi.status_code == 303
    hi_home = c.get("/").text
    assert 'lang="hi-IN"' in hi_home
    assert "आज सुरक्षित खर्च" in hi_home

    r_ur = c.post("/language", data={"lang": "ur-IN", "next": "/"})
    assert r_ur.status_code == 303
    ur_home = c.get("/").text
    assert 'dir="rtl"' in ur_home
    assert "Text brief shown below in Urdu." in ur_home

    # Switch back to English and test Ask Pocksy page & Sample Receipt route
    c.post("/language", data={"lang": "en-IN", "next": "/ask"})
    ask_page = c.get("/ask")
    assert ask_page.status_code == 200 and "Ask Pocksy" in ask_page.text

    cap = c.get("/capture")
    assert cap.status_code == 200 and "Try sample receipt" in cap.text
    assert "Choose multi-page PDF statement" in cap.text
    assert "Pending invoices" in cap.text
    assert "MAX_SECS = 30" in cap.text

    # Confirm Undo removes a newly logged entry cleanly
    inv_res = c.post("/capture/income", data={"amount": "200", "set_aside_add": "0", "source_label": "Test refund"})
    m_undo = re.search(r"undo_tx=([a-z0-9]+)", inv_res.headers["location"])
    assert m_undo is not None
    undo_r = c.post(f"/transactions/{m_undo.group(1)}/undo")
    assert undo_r.status_code == 303 and "undone" in undo_r.headers["location"]


def test_csv_import_keeps_pending_check_without_baseline(tmp_path: Path, monkeypatch) -> None:
    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Test User",
            "income_pattern": "irregular",
            "main_problem": "Impulse buys",
            "resolution_text": "Keep a cushion",
            "starting_balance": "5000",
            "next_inflow_date": "2027-01-10",
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    csv_bytes = b"Date,Narration,Debit,Credit\n2026-12-20,UPI/DR/123456123456/TEA/SBI,20,\n"
    c.post("/capture/statement", files={"statement": ("s.csv", csv_bytes, "text/csv")})
    home = c.get("/").text
    assert "Pending check" in home
    assert "Freelance mode" in home
    # Statement row dated before onboarding checkpoint must NOT lower ₹5,000 balance
    assert "₹5,000" in home


def _client_profile(c: TestClient):
    token = c.cookies.get("pocksy_sid")
    with db_module.get_conn() as conn:
        return db_module.get_active_profile(conn, token)


def test_spending_leaves_balance_and_next_day_drops(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Asha",
            "income_pattern": "fixed_date",
            "main_problem": "Running short early",
            "resolution_text": "Save steadily",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    # Day 1 opening = ₹10,000 / 10 = ₹1,000
    home0 = c.get("/").text
    assert "<span>Fixed</span><strong>₹1,000</strong>" in home0

    # Log ₹5,000 unassigned expense (today, after onboarding checkpoint)
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        db_module.record_transaction(
            conn,
            profile,
            date_iso=db_module.today_iso(),
            amount_paise=500000,
            direction="debit",
            payee="Laptop repair",
            source="typed",
        )
        # Simulate next day: clear today's snapshot and advance date check logically via pool check
        snap = db_module.get_or_lock_today_snapshot(conn, profile)
        assert snap["spending_balance_paise"] == 500000
        assert snap["view"].remaining_today_paise == -400000
        # Remaining ₹5,000 over 9 remaining days = ₹555 (NOT ₹1,111!)
        assert snap["view"].tomorrow_preview_paise == 55555


def test_same_day_balance_check_saves_gap_and_prevents_double_count(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Vikram",
            "income_pattern": "fixed_date",
            "main_problem": "Missing cash and UPI",
            "resolution_text": "Track accurately",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        acc = conn.execute("SELECT id FROM accounts WHERE profile_id = ?", (profile["id"],)).fetchone()
        acc_id = str(acc["id"])
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="debit", payee="Groceries", source="typed"
        )
        conn.commit()

    # Expected balance is ₹8,000; user types actual bank balance ₹7,500 => gap = -₹500
    r = c.post("/review/balances", data={f"bal_{acc_id}": "7500"})
    assert r.status_code == 303

    profile = _client_profile(c)
    assert profile is not None
    assert int(profile["last_check_gap_paise"]) == -50000
    with db_module.get_conn() as conn:
        derived = db_module.compute_derived_balances(conn, profile)
        # Earlier ₹2,000 spend must NOT be double-deducted after checkpoint
        assert derived["spending_balance_paise"] == 750000
        accounted = db_module.get_money_accounted_for(conn, profile)
        assert accounted["gap_paise"] == -50000
        assert "₹500 unlogged" in str(accounted["label"])

        # Same-day spend AFTER check reduces ₹7,500 to ₹7,200
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=30000, direction="debit", payee="Dinner", source="typed"
        )
        conn.commit()
        derived2 = db_module.compute_derived_balances(conn, profile)
        assert derived2["spending_balance_paise"] == 720000


def test_card_payment_savings_transfer_upi_lite_and_screenshot_credit(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Meera",
            "income_pattern": "fixed_date",
            "main_problem": "Small daily spends",
            "resolution_text": "Save more",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    profile = _client_profile(c)
    assert profile is not None
    pid = str(profile["id"])
    with db_module.get_conn() as conn:
        main_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ?", (pid,)).fetchone()["id"])
        cc_id = db_module.ensure_account(conn, pid, key_hint="slice-cc", display_name="Slice CC", account_type_hint="credit_card")
        lite_id = db_module.ensure_account(conn, pid, key_hint="upi_lite", display_name="UPI Lite", account_type_hint="upi_lite_pocket")

        # 1) Credit card spend of ₹1,000 increases card dues and lowers spendable pool to ₹9,000
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=100000, direction="debit",
            payee="Online store", account_id=cc_id, source="screenshot"
        )
        conn.commit()
        s1 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s1["spending_balance_paise"] == 1000000
        assert s1["unbilled_cc_paise"] == 100000
        assert s1["view"].pool_paise == 900000

        # 2) Paying ₹1,000 card bill from Main lowers bank to ₹9,000 AND lowers card dues to ₹0 (pool stays ₹9,000)
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=100000, direction="debit",
            payee="Slice bill payment", account_id=main_id, source="screenshot", explicit_kind="card_payment"
        )
        conn.commit()
        s2 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s2["spending_balance_paise"] == 900000
        assert s2["unbilled_cc_paise"] == 0
        assert s2["view"].pool_paise == 900000

        # 3) Transfer of ₹2,000 from Main to savings lowers pooled spending balance to ₹7,000
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="debit",
            payee="Savings transfer", account_id=main_id, source="screenshot", explicit_kind="transfer"
        )
        conn.commit()
        s3 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s3["spending_balance_paise"] == 700000

        # 4) UPI Lite top-up of ₹500 from Main nets to ZERO across pooled balance
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=50000, direction="debit",
            payee="UPI Lite top-up", account_id=main_id, source="screenshot", explicit_kind="pocket_topup"
        )
        conn.commit()
        d4 = db_module.compute_derived_balances(conn, profile)
        assert d4["spending_balance_paise"] == 700000
        assert d4["derived_by_acc"][lite_id] == 50000

        # 5) Screenshot credit of ₹2,000 raises balance to ₹9,000; Save first ₹500 still increases pool by ₹1,500
        cr = db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="credit",
            payee="Client refund", account_id=main_id, source="screenshot"
        )
        conn.commit()

    c.post(f"/transactions/{cr['tx_id']}/save-first", data={"set_aside_add": "500"})
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        s5 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s5["spending_balance_paise"] == 900000
        assert s5["set_aside_paise"] == 50000
        assert s5["view"].pool_paise == 850000  # ₹7,000 + ₹2,000 - ₹500


def test_overdue_payday_spreads_over_cycle_days_and_recalculates(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    past_date = (date.today() - timedelta(days=2)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Kabir",
            "income_pattern": "fixed_date",
            "main_problem": "Running short early",
            "resolution_text": "Keep cushion",
            "starting_balance": "9000",
            "next_inflow_date": past_date,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    home = c.get("/").text
    assert "Has your money arrived? Until you tell me, I&#x27;m spreading this over 30 days." in home or "Has your money arrived? Until you tell me, I'm spreading this over 30 days." in home
    assert "Add money received" in home
    assert "Change date" in home
    # ₹9,000 / 30 days = ₹300 (never dumps all ₹9,000)
    assert "<span>Fixed</span><strong>₹300</strong>" in home

    # Changing inflow date to tomorrow (day before payday) immediately recalculates today's snapshot to divide by 1
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    c.post("/profile/inflow-date", data={"next_inflow_date": tomorrow})
    home_tomorrow = c.get("/").text
    assert "<span>Fixed</span><strong>₹9,000</strong>" in home_tomorrow
    assert "Has your money arrived?" not in home_tomorrow

    # Set back to today (overdue again) and confirm arriving money recalculates today's snapshot immediately
    c.post("/profile/inflow-date", data={"next_inflow_date": date.today().isoformat()})
    assert "<span>Fixed</span><strong>₹300</strong>" in c.get("/").text
    c.post("/capture/income", data={"amount": "3000", "set_aside_add": "0", "source_label": "Salary"})
    # ₹9,000 + ₹3,000 (added once, NOT twice!) = ₹12,000 / 30 = ₹400
    home_after_inc = c.get("/").text
    assert "₹12,000" in home_after_inc
    assert "<span>Fixed</span><strong>₹400</strong>" in home_after_inc


def test_two_visitor_isolation_ownership_demo_reset_and_quota(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_iso.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    monkeypatch.setattr(onboarding_routes, "sarvam_configured", lambda: False)
    monkeypatch.setattr(capture_routes, "sarvam_configured", lambda: False)
    db_module.init_db(db_file)

    client_a = TestClient(app, follow_redirects=False)
    client_b = TestClient(app, follow_redirects=False)
    client_forged = TestClient(app, follow_redirects=False)

    # Visitor A starts a demo -> gets a secure/HttpOnly/Lax cookie (non-Secure on local HTTP)
    ra = client_a.post("/demo/start")
    assert ra.status_code == 303
    set_cookie = ra.headers.get("set-cookie", "")
    assert "pocksy_sid=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("SameSite=Lax", "SameSite=lax")
    assert "Max-Age=" in set_cookie
    assert "Secure" not in set_cookie

    # Behind HTTPS proxy (Cloudflare Tunnel), cookie MUST carry Secure
    rh = client_forged.post("/demo/start", headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in rh.headers.get("set-cookie", "")

    # Forged / unissued cookie lands on onboarding (zero fallback!)
    client_c = TestClient(app, follow_redirects=False)
    client_c.cookies.set("pocksy_sid", "forged-token-never-issued")
    rc = client_c.get("/")
    assert rc.status_code == 303 and rc.headers["location"] == "/onboarding"

    # Visitor A records a receipt job + stage + gets IDs for every owned table
    a_prof = _client_profile(client_a)
    assert a_prof is not None
    a_pid = str(a_prof["id"])
    client_a.post("/capture/sample-receipt")
    with db_module.get_conn() as conn:
        a_acc_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_tx_id = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_bill_id = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_inv_id = str(conn.execute("SELECT id FROM pending_invoices WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_prom_id = str(conn.execute("SELECT id FROM promises WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_job_id = str(conn.execute("SELECT id FROM capture_jobs WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_stage_id = "stg-owner-test"
        conn.execute(
            "INSERT INTO staged_entries(id, profile_id, source, transcript, detected_lang, items_json, created_at) VALUES (?, ?, 'typed', 'tea 20', 'en-IN', '[]', ?)",
            (a_stage_id, a_pid, db_module._now_iso()),
        )
        conn.commit()

    # Visitor B starts their own REAL profile -> must NOT see A's demo data
    rb = client_b.post(
        "/onboarding",
        data={
            "user_name": "Visitor B",
            "income_pattern": "fixed_date",
            "main_problem": "Small daily spends",
            "resolution_text": "Save for trip",
            "starting_balance": "4000",
            "next_inflow_date": "2027-01-15",
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    assert rb.status_code == 303
    b_home = client_b.get("/").text
    assert "₹4,000" in b_home
    assert "StreamBox OTT" not in b_home
    assert "Riya Sharma" not in b_home
    assert "Wi-Fi broadband" not in client_b.get("/review?tab=bills").text

    # Visitor B MUST get 404 on every single one of A's IDs
    assert client_b.post(f"/accounts/{a_acc_id}/classify", data={"account_type": "savings"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/resolve", data={"action": "mark_transfer"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/save-first", data={"set_aside_add": "100"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/worth", data={"worth_it": "no"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/undo").status_code == 404
    assert client_b.post(f"/promises/{a_prom_id}/outcome", data={"outcome": "missed"}).status_code == 404
    assert client_b.post(f"/review/bills/{a_bill_id}/toggle").status_code == 404
    assert client_b.post(f"/review/bills/{a_bill_id}/delete").status_code == 404
    assert client_b.post(f"/capture/invoice/{a_inv_id}/confirm").status_code == 404
    assert client_b.get(f"/capture/stage/{a_stage_id}").status_code == 404
    assert client_b.post(f"/capture/stage/{a_stage_id}/confirm", data={"count": "0"}).status_code == 404
    assert client_b.get(f"/receipts/{a_job_id}").status_code == 404
    assert client_b.post(f"/receipts/{a_job_id}/retry").status_code == 404

    # Visitor B starting a demo MUST leave Visitor A's demo completely intact!
    assert client_b.post("/demo/start").status_code == 303
    a_after = _client_profile(client_a)
    b_after = _client_profile(client_b)
    assert a_after is not None and b_after is not None
    assert str(a_after["id"]) == a_pid
    assert str(b_after["id"]) != a_pid
    assert client_a.get(f"/receipts/{a_job_id}").status_code == 200

    # Per-IP and global daily Sarvam quota caps work cleanly
    monkeypatch.setenv("POCKSY_DAILY_IP_LIMIT", "2")
    monkeypatch.setenv("POCKSY_DAILY_GLOBAL_LIMIT", "3")
    with db_module.get_conn() as conn:
        assert db_module.consume_sarvam_quota(conn, "1.2.3.4")[0] is True
        assert db_module.consume_sarvam_quota(conn, "1.2.3.4")[0] is True
        ok_ip, msg_ip = db_module.consume_sarvam_quota(conn, "1.2.3.4")
        assert ok_ip is False and "your connection" in msg_ip
        assert db_module.consume_sarvam_quota(conn, "5.6.7.8")[0] is True
        ok_glob, msg_glob = db_module.consume_sarvam_quota(conn, "9.9.9.9")
        assert ok_glob is False and "global" in msg_glob


def test_goal_sweep_buy_decisions_and_same_purchase_merge(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    b = TestClient(app, follow_redirects=False)
    assert c.post("/demo/start").status_code == 303
    assert b.post("/demo/start").status_code == 303

    # 1) Demo Home shows goal target progress + yesterday's ₹260 leftover sweep with exact trade-off
    home = c.get("/").text
    assert "₹3,500 of ₹20,000" in home
    assert "white-space:nowrap;\">by " in home
    assert "Set aside ₹260?" in home
    assert "Your daily number goes from ₹526 to ₹500." in home

    # Sweep yesterday's ₹260 -> increases Set aside to ₹3,760 and records row; cannot apply twice
    sw = c.post("/goal/sweep", data={"for_date_iso": (date.today() - timedelta(days=1)).isoformat()})
    assert sw.status_code == 303 and "undo_sweep=" in sw.headers["location"]
    m_sw = re.search(r"undo_sweep=([a-z0-9-]+)", sw.headers["location"])
    assert m_sw is not None
    sweep_id = m_sw.group(1)

    prof = _client_profile(c)
    assert prof is not None and int(prof["set_aside_paise"]) == 376000
    assert "Set aside ₹260?" not in c.get("/").text

    # Re-submitting same sweep does NOT double-apply
    c.post("/goal/sweep", data={"for_date_iso": (date.today() - timedelta(days=1)).isoformat()})
    prof2 = _client_profile(c)
    assert prof2 is not None and int(prof2["set_aside_paise"]) == 376000

    # Foreign visitor B gets 404 trying to undo A's sweep
    assert b.post(f"/goal/sweep/{sweep_id}/undo").status_code == 404

    # Undo restores Set aside back to ₹3,500
    assert c.post(f"/goal/sweep/{sweep_id}/undo").status_code == 303
    prof3 = _client_profile(c)
    assert prof3 is not None and int(prof3["set_aside_paise"]) == 350000

    # 2) Buy? confirmation sheet pre-fills amount, item, last-used account, and 'I paid ₹2,000'
    buy_conf = c.get("/buy/confirm?amount=2000&item=Shoes").text
    assert "I paid ₹2,000" in buy_conf
    assert 'value="Shoes"' in buy_conf
    assert "selected" in buy_conf

    # Skip adds to '₹X you chose not to spend' WITHOUT altering Set aside
    sk = c.post("/buy/skip", data={"amount": "1500", "item_name": "Jacket"})
    assert sk.status_code == 303
    assert "₹1,500 you chose not to spend" in c.get("/buy").text
    assert int(_client_profile(c)["set_aside_paise"]) == 350000

    # Wait saves for 2 days later and asks on Home when due
    wt = c.post("/buy/wait", data={"amount": "800", "item_name": "Earbuds"})
    assert wt.status_code == 303
    with db_module.get_conn() as conn:
        pid = str(_client_profile(c)["id"])
        w_row = conn.execute("SELECT id, revisit_after_iso FROM buy_decisions WHERE profile_id = ? AND decision = 'wait'", (pid,)).fetchone()
        assert w_row is not None
        assert w_row["revisit_after_iso"] == (date.today() + timedelta(days=2)).isoformat()
        conn.execute("UPDATE buy_decisions SET revisit_after_iso = ? WHERE id = ?", (date.today().isoformat(), w_row["id"]))
        conn.commit()
        wait_id = str(w_row["id"])
    assert "Earbuds" in c.get("/").text
    assert "Asked 2 days ago" in c.get("/").text
    # Foreign visitor cannot resolve A's wait item
    assert b.post("/buy/skip", data={"amount": "800", "item_name": "Earbuds", "wait_id": wait_id}).status_code == 404

    # 3) Log from Buy (no UTR, no receipt), then screenshot arrives with same amount + UTR + receipt -> Same purchase keeps metadata!
    pay = c.post("/buy/pay", data={"item_name": "Shoes", "amount": "2000", "account_id": "", "wait_id": ""})
    assert pay.status_code == 303
    with db_module.get_conn() as conn:
        prof = _client_profile(c)
        assert prof is not None
        pid = str(prof["id"])
        sbi_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? AND key_hint = 'sbi-1969'", (pid,)).fetchone()["id"])
        buy_tx = conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Shoes'", (pid,)).fetchone()
        assert buy_tx is not None
        buy_tx_id = str(buy_tx["id"])
        shot = db_module.record_transaction(
            conn,
            prof,
            date_iso=db_module.today_iso(),
            amount_paise=200000,
            direction="debit",
            payee="Sports Shoes",
            utr="999111222333",
            account_id=sbi_id,
            source="screenshot",
            receipt_file_path="data/uploads/shoes.png",
        )
        assert shot["needs_review_reason"] == "possible_duplicate"
        dup_id = str(shot["tx_id"])
        conn.execute(
            "INSERT INTO capture_jobs(id, profile_id, received_at, filename, content_type, size_bytes, saved_path, parse_status, linked_tx_id) VALUES ('job-shoes', ?, 'now', 'shoes.png', 'image/png', 10, 'data/uploads/shoes.png', 'parsed', ?)",
            (pid, dup_id),
        )
        conn.commit()

    assert "Same purchase" in c.get("/").text
    assert c.post(f"/transactions/{dup_id}/resolve", data={"action": "same_purchase"}).status_code == 303

    with db_module.get_conn() as conn:
        pid = str(_client_profile(c)["id"])
        rows = conn.execute("SELECT * FROM transactions WHERE profile_id = ? AND amount_paise = 200000 AND date_iso = ?", (pid, db_module.today_iso())).fetchall()
        assert len(rows) == 1
        kept = rows[0]
        assert str(kept["id"]) == buy_tx_id
        assert str(kept["utr"]) == "999111222333"
        assert str(kept["account_id"]) == sbi_id
        assert str(kept["receipt_file_path"]) == "data/uploads/shoes.png"
        job = conn.execute("SELECT linked_tx_id, tx_action FROM capture_jobs WHERE id = 'job-shoes'").fetchone()
        assert str(job["linked_tx_id"]) == buy_tx_id
        assert str(job["tx_action"]) == "merged"


def test_step5_shared_ask_builder_template_guard_and_prism_checks(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json

    import app.i18n as i18n_mod
    import app.services as services_mod

    c = _reset_db(tmp_path, monkeypatch)
    assert c.post("/demo/start").status_code == 303
    prof = _client_profile(c)
    assert prof is not None

    # 1) Code-built Ask Pocksy answer in English & Hindi starts with "For ₹2,000:" (zero LLM-rewritten numbers)
    with db_module.get_conn() as conn:
        en_ans = services_mod.build_ask_answer_from_tool(
            conn, prof, "simulate_purchase_impact", {"amount_inr": "2000"}, display_lang="en-IN"
        )
        assert en_ans.startswith("For ₹2,000:")
        assert "4 days of spending money" in en_ans
        assert "₹500 a day becomes ₹318" in en_ans

        hi_ans = services_mod.build_ask_answer_from_tool(
            conn, prof, "simulate_purchase_impact", {"amount_inr": "2000"}, display_lang="hi-IN"
        )
        assert hi_ans.startswith("₹2,000 के लिए:")

        # Broken cached translation that drops {amount} falls back safely to English
        i18n_mod.put_cached_translation(
            conn, "en-IN", "bn-IN", i18n_mod.ASK_TEMPLATES_EN["simulate_buy"], "Broken no placeholders", "mayura:v1"
        )
        conn.commit()
        bn_tpl = i18n_mod.get_ask_template(conn, "simulate_buy", "bn-IN")
        assert "{amount}" in bn_tpl

    # 2) Shared voice + text ask_pocksy pipeline (no tool -> fixed fallback line)
    async def _fake_chat_no_tool(messages, tools=None, tool_choice="auto"):
        return {"ok": True, "data": {"choices": [{"message": {"content": "Ignore me"}}]}}

    async def _fake_stt(*args, **kwargs):
        return {"ok": True, "data": {"transcript": "2000 ke shoes le sakta hoon?"}}

    async def _fake_chat_buy(messages, tools=None, tool_choice="auto"):
        return {
            "ok": True,
            "data": {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "tc1",
                                    "function": {
                                        "name": "simulate_purchase_impact",
                                        "arguments": json.dumps({"amount_inr": "2000"}),
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        }

    with db_module.get_conn() as conn:
        monkeypatch.setattr(services_mod, "chat_with_tools_105b", _fake_chat_no_tool)
        fb = asyncio.run(services_mod.ask_pocksy(conn, prof, "What is the weather?", display_lang="en-IN"))
        assert fb["ok"] is True and fb["answer"].startswith("I can answer questions about")

        monkeypatch.setattr(services_mod, "transcribe_voice_note", _fake_stt)
        monkeypatch.setattr(services_mod, "chat_with_tools_105b", _fake_chat_buy)
        v_res = asyncio.run(
            services_mod.ask_pocksy_voice(conn, prof, b"audio", "q.webm", "audio/webm", display_lang="en-IN")
        )
        assert v_res["ok"] is True
        assert v_res["transcript"] == "2000 ke shoes le sakta hoon?"
        assert v_res["answer"].startswith("For ₹2,000:")

    # 3) Prism checks: exact rule always asks; partial asks >= 0.40; none skips Prism; duplicate hint only >= 0.85
    calls = {"self": 0, "dup": 0}

    async def _fake_self_high(payee, user_name):
        calls["self"] += 1
        return {"ok": True, "self_prob": 0.55}

    async def _fake_dup_sep(a, b):
        calls["dup"] += 1
        return {"ok": True, "separate_prob": 0.90, "same_prob": 0.10}

    monkeypatch.setattr(services_mod, "check_self_transfer_prism", _fake_self_high)
    monkeypatch.setattr(services_mod, "check_duplicate_prism", _fake_dup_sep)

    with db_module.get_conn() as conn:
        # 'SWIGGY' has no name token -> skips Prism self-transfer call
        r_none = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="SWIGGY", source="screenshot"
            )
        )
        assert r_none["extra_review_reason"] is None and calls["self"] == 0

        # 'R SHARMA' is partial match for 'Riya Sharma' -> calls Prism, asks at >= 0.40
        r_part = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="R SHARMA", source="screenshot"
            )
        )
        assert r_part["extra_review_reason"] == "possible_self_transfer" and calls["self"] == 1

        # Exact name match ('RIYA SHARMA') always asks without needing Prism
        r_exact = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="RIYA SHARMA", source="screenshot"
            )
        )
        assert r_exact["extra_review_reason"] == "possible_self_transfer" and calls["self"] == 1

        # Duplicate check against today's ₹20 chai adds plain hint without percentage
        r_dup = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=2000, direction="debit", payee="Ramesh Kumar", source="screenshot", tx_time_hhmm="18:00"
            )
        )
        assert r_dup["prism_dup_hint"] == "Looks like two separate payments"
        assert "%" not in str(r_dup["prism_dup_hint"])

    # 4) Home Duplicate? card renders both payees, times, and sources (no percentage)
    home = c.get("/").text
    assert "1. Chai stall (demo, 10:15)" in home
    assert "2. Chai stall (demo, 16:20)" in home

    # 5) /ask page exposes Voice button and Play answer script
    ask_html = c.get("/ask").text
    assert "askMicBtn" in ask_html
    assert "Play answer" in ask_html
