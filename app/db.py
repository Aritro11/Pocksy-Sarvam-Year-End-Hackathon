"""SQLite persistence for Pocksy (data/pocksy.db, WAL mode, parameterized queries only)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import sqlite3
from typing import Any
import uuid

from app.domain.daily_budget import (
    SPENDING_ACCOUNT_TYPES,
    compute_cap_buffer_status,
    compute_daily_budget_view,
    compute_goal_feasibility,
    compute_goals_plan,
    compute_opening_allowed_paise,
    compute_runway_days,
    compute_spendable_pool_paise,
    normalize_budget_period,
    normalize_cashflow_shape,
    normalize_saving_style,
    compute_period_budget_view,
)
from app.domain.insights import TxFact
from app.domain.rules import (
    TxCandidate,
    check_duplicate,
    compute_money_accounted_for,
    find_matching_self_transfer,
    is_card_bill_payment,
    is_upi_lite_topup,
    name_matches_user,
)
from app.i18n import DEFAULT_LANG, normalize_lang_code

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("POCKSY_DATA_DIR", str(ROOT_DIR / "data")))
UPLOADS_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "pocksy.db"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def today_iso() -> str:
    return date.today().isoformat()


def is_tx_after_checkpoint(tx_date_iso: str, tx_created_at: str | None, check_at: str | None) -> bool:
    """Cut off by payment date first, then log timestamp on the same calendar day."""
    if not check_at:
        return True
    check_norm = check_at.strip()
    check_date = check_norm[:10]
    if tx_date_iso > check_date:
        return True
    if tx_date_iso < check_date:
        return False
    # Same calendar date: compare log timestamp when checkpoint has a time component.
    if len(check_norm) <= 10:
        return False
    tx_norm = (tx_created_at or "").strip().replace(" ", "T")
    chk_cmp = check_norm.replace(" ", "T")
    return tx_norm > chk_cmp


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def init_db(db_path: Path | None = None) -> None:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                profile_id TEXT,
                display_lang TEXT NOT NULL DEFAULT 'en-IN',
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS api_usage (
                date_iso TEXT NOT NULL,
                ip_addr TEXT NOT NULL,
                calls INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (date_iso, ip_addr)
            );

            CREATE TABLE IF NOT EXISTS goal_sweeps (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                for_date_iso TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(profile_id, for_date_iso),
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS savings_ledger (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                date_iso TEXT NOT NULL,
                kind TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS goals (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'save_goal',
                priority TEXT NOT NULL DEFAULT 'want',
                target_paise INTEGER NOT NULL,
                saved_paise INTEGER NOT NULL DEFAULT 0,
                target_date_iso TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS buy_decisions (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                decision TEXT NOT NULL,
                revisit_after_iso TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                is_demo INTEGER NOT NULL DEFAULT 0,
                user_name TEXT NOT NULL DEFAULT '',
                income_pattern TEXT NOT NULL,
                main_problem TEXT NOT NULL,
                resolution_text TEXT NOT NULL,
                resolution_goal_summary TEXT NOT NULL DEFAULT '',
                next_inflow_date TEXT NOT NULL,
                cycle_days INTEGER NOT NULL DEFAULT 30,
                set_aside_paise INTEGER NOT NULL DEFAULT 0,
                set_aside_target_paise INTEGER NOT NULL DEFAULT 0,
                set_aside_label TEXT NOT NULL DEFAULT '',
                set_aside_target_date TEXT,
                display_lang TEXT NOT NULL DEFAULT 'en-IN',
                opening_baseline_balance_paise INTEGER,
                last_balance_checked_at TEXT,
                last_check_gap_paise INTEGER,
                last_check_tracked_delta_paise INTEGER,
                last_check_actual_delta_paise INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                key_hint TEXT,
                display_name TEXT NOT NULL,
                account_type TEXT NOT NULL,
                balance_paise INTEGER NOT NULL DEFAULT 0,
                balance_checked_at TEXT,
                needs_classification INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                date_iso TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                direction TEXT NOT NULL,
                kind TEXT NOT NULL,
                payee TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                utr TEXT,
                account_id TEXT,
                source TEXT NOT NULL,
                worth_it TEXT,
                needs_review_reason TEXT,
                review_ref_id TEXT,
                raw_note TEXT NOT NULL DEFAULT '',
                receipt_file_path TEXT,
                tx_time_hhmm TEXT,
                confidence_json TEXT,
                source_lang TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS recurring_bills (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                name TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                due_date_iso TEXT NOT NULL,
                is_paid INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS pending_invoices (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                client_name TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                expected_date_iso TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS daily_snapshots (
                profile_id TEXT NOT NULL,
                date_iso TEXT NOT NULL,
                opening_allowed_paise INTEGER NOT NULL,
                pool_start_paise INTEGER NOT NULL,
                days_remaining INTEGER NOT NULL,
                PRIMARY KEY (profile_id, date_iso),
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS promises (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                week_start_iso TEXT NOT NULL,
                text TEXT NOT NULL,
                outcome TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS capture_jobs (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                received_at TEXT NOT NULL,
                filename TEXT NOT NULL,
                content_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                share_title TEXT NOT NULL DEFAULT '',
                share_text TEXT NOT NULL DEFAULT '',
                saved_path TEXT NOT NULL,
                parse_status TEXT NOT NULL,
                parse_result_json TEXT,
                linked_tx_id TEXT,
                tx_action TEXT,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS translations (
                source_lang TEXT NOT NULL,
                target_lang TEXT NOT NULL,
                src_hash TEXT NOT NULL,
                source_text TEXT NOT NULL,
                translated_text TEXT NOT NULL,
                model_used TEXT NOT NULL,
                PRIMARY KEY (source_lang, target_lang, src_hash)
            );

            CREATE TABLE IF NOT EXISTS staged_entries (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                source TEXT NOT NULL,
                transcript TEXT NOT NULL DEFAULT '',
                detected_lang TEXT,
                items_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_settings (
                profile_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                cap_ledger TEXT NOT NULL DEFAULT 'ask',
                cap_bills_promises TEXT NOT NULL DEFAULT 'ask',
                cap_budget_goals TEXT NOT NULL DEFAULT 'ask',
                cap_memory TEXT NOT NULL DEFAULT 'ask',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_memories (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'preference',
                content TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'user',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_threads (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT 'New chat',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_messages (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                thread_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tools_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_pending_actions (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                message_id TEXT,
                capability TEXT NOT NULL,
                action_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                summary_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_activity_log (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                actor TEXT NOT NULL,
                event_type TEXT NOT NULL,
                capability TEXT NOT NULL,
                tool_name TEXT NOT NULL DEFAULT '',
                user_summary TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'ok',
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS proactive_dismissals (
                profile_id TEXT NOT NULL,
                rule_key TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                snoozed_until TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, rule_key, entity_id),
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_tx_profile_date ON transactions(profile_id, date_iso DESC);
            CREATE INDEX IF NOT EXISTS idx_tx_utr ON transactions(profile_id, utr);
            CREATE INDEX IF NOT EXISTS idx_agent_msg_profile ON agent_messages(profile_id, created_at ASC);
            CREATE INDEX IF NOT EXISTS idx_agent_act_profile ON agent_activity_log(profile_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS period_adjustments (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                period_key TEXT NOT NULL,
                delta_paise INTEGER NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                linked_period_key TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY(profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_padj_profile_period ON period_adjustments(profile_id, period_key);

            CREATE TABLE IF NOT EXISTS dues (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                person_name TEXT NOT NULL,
                direction TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                remaining_paise INTEGER NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_dues_profile_status ON dues(profile_id, status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS statement_import_jobs (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                status TEXT NOT NULL,
                stage_label TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                result_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_stmt_jobs_profile ON statement_import_jobs(profile_id, created_at DESC);
            """
        )
        # Non-destructive schema upgrades for existing local DBs
        _add_column_if_missing(conn, "capture_jobs", "tx_action", "TEXT")
        _add_column_if_missing(conn, "profiles", "set_aside_target_paise", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "set_aside_label", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "profiles", "display_lang", f"TEXT NOT NULL DEFAULT '{DEFAULT_LANG}'")
        _add_column_if_missing(conn, "transactions", "tx_time_hhmm", "TEXT")
        _add_column_if_missing(conn, "transactions", "confidence_json", "TEXT")
        _add_column_if_missing(conn, "transactions", "source_lang", "TEXT")
        _add_column_if_missing(conn, "transactions", "linked_bill_id", "TEXT")
        _add_column_if_missing(conn, "transactions", "linked_buy_decision_id", "TEXT")
        _add_column_if_missing(conn, "profiles", "last_check_gap_paise", "INTEGER")
        _add_column_if_missing(conn, "profiles", "last_check_tracked_delta_paise", "INTEGER")
        _add_column_if_missing(conn, "profiles", "last_check_actual_delta_paise", "INTEGER")
        _add_column_if_missing(conn, "profiles", "set_aside_target_date", "TEXT")
        # Phase 1 two-axis engine columns (cashflow shape x saving style)
        _add_column_if_missing(conn, "profiles", "cashflow_shape", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "profiles", "saving_style", "TEXT NOT NULL DEFAULT 'save_first'")
        _add_column_if_missing(conn, "profiles", "inflow_cadence", "TEXT NOT NULL DEFAULT 'monthly'")
        _add_column_if_missing(conn, "profiles", "target_runway_days", "INTEGER NOT NULL DEFAULT 45")
        _add_column_if_missing(conn, "profiles", "floor_amount_paise", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "cycle_cap_paise", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "cycle_cap_buffer_pct", "INTEGER NOT NULL DEFAULT 10")
        _add_column_if_missing(conn, "profiles", "save_first_target_paise", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "save_first_pct", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "cycle_start_date", "TEXT")
        # Phase 3B structured promises + one-off exception flag
        _add_column_if_missing(conn, "transactions", "is_one_off", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "promises", "rule_type", "TEXT NOT NULL DEFAULT 'custom_habit'")
        _add_column_if_missing(conn, "promises", "category", "TEXT")
        _add_column_if_missing(conn, "promises", "limit_paise", "INTEGER")
        _add_column_if_missing(conn, "promises", "max_count", "INTEGER")
        _add_column_if_missing(conn, "promises", "next_period_target", "INTEGER")
        _add_column_if_missing(conn, "promises", "period", "TEXT NOT NULL DEFAULT 'week'")
        _add_column_if_missing(conn, "promises", "retry_count", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "promises", "check_ins_json", "TEXT NOT NULL DEFAULT '[]'")
        _add_column_if_missing(conn, "agent_settings", "proactive_enabled", "INTEGER NOT NULL DEFAULT 1")
        # MVP enhancements: balance floor saving style, budget period view, 5-star worth-it + notes, pause/resume recurring
        _add_column_if_missing(conn, "profiles", "balance_floor_paise", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "profiles", "budget_period", "TEXT NOT NULL DEFAULT 'daily'")
        _add_column_if_missing(conn, "profiles", "balance_check_interval_days", "INTEGER NOT NULL DEFAULT 30")
        _add_column_if_missing(conn, "agent_messages", "suggestions_json", "TEXT NOT NULL DEFAULT '[]'")
        _add_column_if_missing(conn, "transactions", "worth_it_rating", "INTEGER")
        _add_column_if_missing(conn, "transactions", "worth_it_note", "TEXT")
        _add_column_if_missing(conn, "recurring_bills", "is_active", "INTEGER NOT NULL DEFAULT 1")
        # Backfill numeric star ratings from legacy binary yes/no values
        conn.execute(
            """
            UPDATE transactions
            SET worth_it_rating = CASE WHEN worth_it = 'yes' THEN 5 WHEN worth_it = 'no' THEN 1 ELSE NULL END
            WHERE worth_it_rating IS NULL AND worth_it IN ('yes', 'no')
            """
        )
        # Merge any legacy profile-level set_aside_target_paise into goals table cleanly (idempotent)
        legacy_profiles = conn.execute(
            "SELECT id, set_aside_target_paise, set_aside_label, set_aside_target_date, set_aside_paise, created_at FROM profiles WHERE set_aside_target_paise > 0"
        ).fetchall()
        for lp in legacy_profiles:
            existing_g = conn.execute(
                "SELECT id FROM goals WHERE profile_id = ? LIMIT 1",
                (lp["id"],),
            ).fetchone()
            if existing_g is None:
                g_name = str(lp["set_aside_label"] or "").strip() or "Savings target"
                g_saved = min(int(lp["set_aside_paise"] or 0), int(lp["set_aside_target_paise"] or 0))
                conn.execute(
                    """
                    INSERT INTO goals(id, profile_id, name, kind, target_paise, saved_paise, target_date_iso, priority, status, created_at)
                    VALUES (?, ?, ?, 'save_goal', ?, ?, ?, 'must', 'active', ?)
                    """,
                    (
                        f"g-leg-{str(lp['id'])[:8]}",
                        lp["id"],
                        g_name[:60],
                        int(lp["set_aside_target_paise"]),
                        max(0, g_saved),
                        lp["set_aside_target_date"] or None,
                        str(lp["created_at"] or _now_iso()),
                    ),
                )
        # Backfill cashflow_shape from legacy income_pattern without altering existing behavior
        conn.execute(
            """
            UPDATE profiles
            SET cashflow_shape = CASE
                WHEN income_pattern = 'irregular' THEN 'irregular'
                WHEN income_pattern = 'mixed' THEN 'mixed'
                ELSE 'fixed_periodic'
            END
            WHERE cashflow_shape = '' OR cashflow_shape IS NULL
            """
        )
        # Remove legacy global active_profile_id pointer if present (per-visitor sessions replace it).
        conn.execute("DELETE FROM app_state WHERE key = 'active_profile_id'")
        conn.commit()


def create_session(conn: sqlite3.Connection, *, display_lang: str = DEFAULT_LANG, profile_id: str | None = None) -> str:
    """Issue a new cryptographically random session token stored server-side."""
    token = secrets.token_urlsafe(32)
    now = _now_iso()
    norm = normalize_lang_code(display_lang)
    conn.execute(
        """
        INSERT INTO sessions(token, profile_id, display_lang, created_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (token, profile_id, norm, now, now),
    )
    return token


def get_session(conn: sqlite3.Connection, token: str | None) -> sqlite3.Row | None:
    """Return the session row only if we issued this exact token."""
    if not token:
        return None
    row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
    if row is not None:
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token = ?", (_now_iso(), token))
    return row


def bind_session_profile(conn: sqlite3.Connection, token: str, profile_id: str | None) -> None:
    conn.execute(
        "UPDATE sessions SET profile_id = ?, last_seen_at = ? WHERE token = ?",
        (profile_id, _now_iso(), token),
    )


def get_active_profile(conn: sqlite3.Connection, session_token: str | None) -> sqlite3.Row | None:
    """Strictly look up the profile bound to a valid session token. Zero shared fallbacks."""
    if not session_token:
        return None
    row = conn.execute(
        """
        SELECT p.*
        FROM sessions s
        JOIN profiles p ON p.id = s.profile_id
        WHERE s.token = ?
        """,
        (session_token,),
    ).fetchone()
    return row


def get_active_display_lang(
    conn: sqlite3.Connection,
    profile: sqlite3.Row | None = None,
    session_token: str | None = None,
) -> str:
    if profile is not None:
        raw = profile["display_lang"] if "display_lang" in profile.keys() else None
        if raw:
            return normalize_lang_code(str(raw))
    if session_token:
        row = conn.execute("SELECT display_lang FROM sessions WHERE token = ?", (session_token,)).fetchone()
        if row and row["display_lang"]:
            return normalize_lang_code(str(row["display_lang"]))
    return DEFAULT_LANG


def set_display_lang(
    conn: sqlite3.Connection,
    lang_code: str,
    profile: sqlite3.Row | None = None,
    session_token: str | None = None,
) -> str:
    norm = normalize_lang_code(lang_code)
    if session_token:
        conn.execute(
            "UPDATE sessions SET display_lang = ?, last_seen_at = ? WHERE token = ?",
            (norm, _now_iso(), session_token),
        )
    if profile is not None:
        conn.execute("UPDATE profiles SET display_lang = ? WHERE id = ?", (norm, profile["id"]))
    return norm


def consume_sarvam_quota(conn: sqlite3.Connection, ip_addr: str, units: int = 1) -> tuple[bool, str]:
    """Enforce per-IP (default 50/day) and global daily caps; unlimited on localhost dev."""
    safe_units = max(1, int(units))
    clean_ip = (ip_addr or "unknown").strip()[:64] or "unknown"
    if clean_ip in {"127.0.0.1", "::1", "localhost"} and os.getenv("POCKSY_ENFORCE_LOCAL_LIMIT", "") != "1":
        return (True, "")
    try:
        ip_limit = max(1, int(os.getenv("POCKSY_DAILY_IP_LIMIT", "50")))
    except ValueError:
        ip_limit = 50
    try:
        global_limit = max(1, int(os.getenv("POCKSY_DAILY_GLOBAL_LIMIT", "300")))
    except ValueError:
        global_limit = 300

    today = today_iso()

    ip_row = conn.execute(
        "SELECT calls FROM api_usage WHERE date_iso = ? AND ip_addr = ?",
        (today, clean_ip),
    ).fetchone()
    ip_used = int(ip_row["calls"]) if ip_row else 0
    if ip_used + safe_units > ip_limit:
        return (False, f"Daily AI limit reached for your connection ({ip_limit}/day). Try again tomorrow.")

    glob_row = conn.execute(
        "SELECT COALESCE(SUM(calls), 0) AS total FROM api_usage WHERE date_iso = ?",
        (today,),
    ).fetchone()
    global_used = int(glob_row["total"]) if glob_row else 0
    if global_used + safe_units > global_limit:
        return (False, "Daily global AI limit reached for this public demo. Plain math and manual entry still work.")

    conn.execute(
        """
        INSERT INTO api_usage(date_iso, ip_addr, calls) VALUES (?, ?, ?)
        ON CONFLICT(date_iso, ip_addr) DO UPDATE SET calls = calls + excluded.calls
        """,
        (today, clean_ip, safe_units),
    )
    conn.commit()
    return (True, "")


def ensure_account(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    key_hint: str | None,
    display_name: str,
    account_type_hint: str = "spending",
    needs_classification: bool = False,
) -> str:
    if key_hint:
        existing = conn.execute(
            "SELECT id FROM accounts WHERE profile_id = ? AND key_hint = ?",
            (profile_id, key_hint),
        ).fetchone()
        if existing:
            return str(existing["id"])
    acc_id = uuid.uuid4().hex[:10]
    conn.execute(
        """
        INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
        VALUES(?, ?, ?, ?, ?, 0, NULL, ?)
        """,
        (acc_id, profile_id, key_hint, display_name[:60], account_type_hint, 1 if needs_classification else 0),
    )
    return acc_id


def record_transaction(
    conn: sqlite3.Connection,
    profile: sqlite3.Row,
    *,
    date_iso: str,
    amount_paise: int,
    direction: str,
    payee: str,
    category: str = "Other",
    utr: str | None = None,
    account_id: str | None = None,
    source: str = "typed",
    raw_note: str = "",
    receipt_file_path: str | None = None,
    force_keep_duplicate: bool = False,
    explicit_kind: str | None = None,
    tx_time_hhmm: str | None = None,
    confidence_json: str | None = None,
    source_lang: str | None = None,
    extra_review_reason: str | None = None,
    linked_bill_id: str | None = None,
    linked_buy_decision_id: str | None = None,
) -> dict[str, Any]:
    """Insert a transaction applying UTR-only auto-dedupe, self-transfer matching, and review prompts."""
    profile_id = str(profile["id"])
    if account_id is None:
        account_id = get_primary_spending_account_id(conn, profile_id)
    existing_rows = conn.execute(
        "SELECT id, date_iso, amount_paise, direction, payee, utr, kind FROM transactions WHERE profile_id = ?",
        (profile_id,),
    ).fetchall()
    candidates = [
        TxCandidate(
            id=str(r["id"]),
            date_iso=str(r["date_iso"]),
            amount_paise=int(r["amount_paise"]),
            direction=str(r["direction"]),
            payee=str(r["payee"]),
            utr=r["utr"],
            kind=str(r["kind"]),
        )
        for r in existing_rows
    ]

    incoming = TxCandidate(
        id="new",
        date_iso=date_iso,
        amount_paise=amount_paise,
        direction=direction,
        payee=payee,
        utr=utr,
    )

    if not force_keep_duplicate:
        action, matched_id = check_duplicate(incoming, candidates)
        if action == "auto_merge" and matched_id:
            conn.execute(
                """
                UPDATE transactions
                SET account_id = COALESCE(account_id, ?),
                    receipt_file_path = COALESCE(receipt_file_path, ?),
                    tx_time_hhmm = COALESCE(tx_time_hhmm, ?),
                    confidence_json = COALESCE(confidence_json, ?)
                WHERE id = ?
                """,
                (account_id, receipt_file_path, tx_time_hhmm, confidence_json, matched_id),
            )
            return {"status": "merged", "tx_id": matched_id, "reason": "exact_utr_match"}
    else:
        action, matched_id = ("none", None)

    review_reason: str | None = None
    review_ref_id: str | None = matched_id if action == "ask" else None
    kind = explicit_kind or ("income" if direction == "credit" else "expense")

    if explicit_kind is None:
        if is_card_bill_payment(payee) and direction == "debit":
            kind = "card_payment"
        elif is_upi_lite_topup(payee) and direction == "debit":
            kind = "pocket_topup"
        else:
            transfer_pair_id = find_matching_self_transfer(incoming, candidates)
            if transfer_pair_id:
                # Never silently pair equal same-day debit/credit as a transfer — ask the user first.
                review_reason = "possible_self_transfer"
                review_ref_id = transfer_pair_id
            elif name_matches_user(payee, str(profile["user_name"])):
                review_reason = "possible_self_transfer"
            elif action == "ask":
                review_reason = "possible_duplicate"
            elif direction == "credit":
                review_reason = "confirm_income_save_first"
            elif extra_review_reason:
                review_reason = extra_review_reason
    elif explicit_kind == "expense":
        if action == "ask":
            review_reason = "possible_duplicate"
        elif extra_review_reason:
            review_reason = extra_review_reason
    elif extra_review_reason:
        review_reason = extra_review_reason

    tx_id = uuid.uuid4().hex[:12]
    conn.execute(
        """
        INSERT INTO transactions
        (id, profile_id, date_iso, amount_paise, direction, kind, payee, category, utr,
         account_id, source, worth_it, needs_review_reason, review_ref_id, raw_note, receipt_file_path,
         tx_time_hhmm, confidence_json, source_lang, linked_bill_id, linked_buy_decision_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tx_id,
            profile_id,
            date_iso,
            amount_paise,
            direction,
            kind,
            payee[:120] or "Unknown",
            category[:40] or "Other",
            utr,
            account_id,
            source,
            review_reason,
            review_ref_id,
            raw_note[:500],
            receipt_file_path,
            tx_time_hhmm,
            confidence_json,
            source_lang,
            linked_bill_id,
            linked_buy_decision_id,
            _now_iso(),
        ),
    )

    if kind == "transfer" and review_ref_id:
        conn.execute(
            "UPDATE transactions SET review_ref_id = ? WHERE id = ?",
            (tx_id, review_ref_id),
        )

    return {
        "status": "inserted",
        "tx_id": tx_id,
        "kind": kind,
        "needs_review_reason": review_reason,
    }


def _days_until_with_status(target_date_iso: str, from_date_iso: str, cycle_days: int = 30) -> tuple[int, bool]:
    """Return (days_remaining, is_overdue).

    - Tomorrow (delta == 1): divides by 1, NOT overdue.
    - Today or earlier (delta <= 0): overdue; spreads cautiously over cycle_days.
    """
    safe_cycle = max(1, int(cycle_days or 30))
    try:
        target = date.fromisoformat(target_date_iso)
        start = date.fromisoformat(from_date_iso)
    except ValueError:
        return (safe_cycle, False)
    delta = (target - start).days
    if delta <= 0:
        return (safe_cycle, True)
    return (delta, False)


def _days_until(target_date_iso: str, from_date_iso: str, cycle_days: int = 30) -> int:
    return _days_until_with_status(target_date_iso, from_date_iso, cycle_days)[0]


def recalculate_today_snapshot(conn: sqlite3.Connection, profile_id: str) -> None:
    """Clear today's locked snapshot so the next read computes fresh allowance numbers."""
    conn.execute(
        "DELETE FROM daily_snapshots WHERE profile_id = ? AND date_iso = ?",
        (profile_id, today_iso()),
    )


def compute_derived_balances(conn: sqlite3.Connection, profile: sqlite3.Row) -> dict[str, Any]:
    """Derive live account and pooled spending balances from checkpoints + post-checkpoint transactions.

    Rules:
    - Never exclude transactions by kind; apply every movement to the pooled balance it touched.
    - Transfers to savings or card bill payments lower the spending balance; a card payment also lowers card dues.
    - A UPI Lite top-up from a bank account moves between pooled pockets and nets to zero across the pool.
    - Entries with no account_id apply against the last full balance check (or latest pooled account check).
    - Cut off by payment date first, then log timestamp on the same calendar day.
    """
    profile_id = str(profile["id"])
    accounts = conn.execute("SELECT * FROM accounts WHERE profile_id = ?", (profile_id,)).fetchall()
    txs = conn.execute(
        "SELECT id, date_iso, created_at, amount_paise, direction, kind, account_id FROM transactions WHERE profile_id = ?",
        (profile_id,),
    ).fetchall()

    acc_by_id: dict[str, sqlite3.Row] = {str(a["id"]): a for a in accounts}
    pooled_accs = [
        a for a in accounts
        if str(a["account_type"]) in SPENDING_ACCOUNT_TYPES and not int(a["needs_classification"])
    ]
    pooled_ids = {str(a["id"]) for a in pooled_accs}
    has_lite_pocket = any(str(a["account_type"]) == "upi_lite_pocket" for a in pooled_accs)
    first_lite_id = next((str(a["id"]) for a in pooled_accs if str(a["account_type"]) == "upi_lite_pocket"), None)

    derived_by_acc: dict[str, int] = {str(a["id"]): int(a["balance_paise"]) for a in accounts}
    checked_spending_total = sum(int(a["balance_paise"]) for a in pooled_accs)

    # Cutoff for transactions with no account_id (typed, voice, CSV)
    full_check_at = profile["last_balance_checked_at"]
    if full_check_at:
        unassigned_cutoff = str(full_check_at)
    else:
        acc_checks = [str(a["balance_checked_at"]) for a in pooled_accs if a["balance_checked_at"]]
        unassigned_cutoff = max(acc_checks) if acc_checks else None

    unassigned_delta = 0
    pool_topup_offset = 0  # keeps UPI Lite top-up net zero when no separate pocket exists

    # Credit card net dues (base + debits - credits/card_payments after card checkpoint)
    cc_accs = [a for a in accounts if str(a["account_type"]) == "credit_card" and not int(a["needs_classification"])]
    cc_ids = {str(a["id"]) for a in cc_accs}
    cc_checks = [str(a["balance_checked_at"]) for a in cc_accs if a["balance_checked_at"]]
    cc_global_cutoff = max(cc_checks) if cc_checks else None
    cc_base = sum(int(a["balance_paise"]) for a in cc_accs)
    cc_delta = 0

    for tx in txs:
        amt = int(tx["amount_paise"])
        direction = str(tx["direction"])
        kind = str(tx["kind"])
        acc_id = str(tx["account_id"]) if tx["account_id"] else None
        tx_date = str(tx["date_iso"])
        tx_created = str(tx["created_at"])

        # Card bill payment always reduces card dues (checked against card cutoff)
        if kind == "card_payment" and direction == "debit":
            if is_tx_after_checkpoint(tx_date, tx_created, cc_global_cutoff):
                cc_delta -= amt

        if acc_id and acc_id in acc_by_id:
            acc = acc_by_id[acc_id]
            acc_check = str(acc["balance_checked_at"]) if acc["balance_checked_at"] else None
            if acc_id in cc_ids:
                if is_tx_after_checkpoint(tx_date, tx_created, acc_check):
                    cc_delta += amt if direction == "debit" else -amt
                continue
            if acc_id in pooled_ids:
                if is_tx_after_checkpoint(tx_date, tx_created, acc_check):
                    if direction == "credit":
                        derived_by_acc[acc_id] += amt
                    else:
                        derived_by_acc[acc_id] -= amt
                        if kind == "pocket_topup":
                            if first_lite_id and first_lite_id != acc_id:
                                lite_check = str(acc_by_id[first_lite_id]["balance_checked_at"]) if acc_by_id[first_lite_id]["balance_checked_at"] else None
                                if is_tx_after_checkpoint(tx_date, tx_created, lite_check):
                                    derived_by_acc[first_lite_id] += amt
                                else:
                                    pool_topup_offset += amt
                            elif not has_lite_pocket:
                                pool_topup_offset += amt
            elif str(acc["account_type"]) == "savings":
                if is_tx_after_checkpoint(tx_date, tx_created, acc_check):
                    derived_by_acc[acc_id] += amt if direction == "credit" else -amt
        else:
            # Unassigned entry (typed, voice, CSV)
            if is_tx_after_checkpoint(tx_date, tx_created, unassigned_cutoff):
                if direction == "credit":
                    unassigned_delta += amt
                elif kind == "pocket_topup":
                    # Moving between pooled bank balance and pooled UPI Lite nets to zero
                    pass
                else:
                    unassigned_delta -= amt

    spending_balance = (
        sum(derived_by_acc[aid] for aid in pooled_ids)
        + unassigned_delta
        + pool_topup_offset
    )
    savings_balance = sum(
        derived_by_acc[str(a["id"])]
        for a in accounts
        if str(a["account_type"]) == "savings" and not int(a["needs_classification"])
    )
    unbilled_cc_net = max(0, cc_base + cc_delta)

    return {
        "accounts": accounts,
        "derived_by_acc": derived_by_acc,
        "checked_spending_balance_paise": checked_spending_total,
        "unassigned_delta_paise": unassigned_delta,
        "spending_balance_paise": spending_balance,
        "savings_balance_paise": savings_balance,
        "unbilled_cc_net_paise": unbilled_cc_net,
    }


def get_unpaid_bills_before_inflow(conn: sqlite3.Connection, profile: sqlite3.Row) -> int:
    cycle_days = max(1, int(profile["cycle_days"] or 30))
    today = today_iso()
    shape = _profile_cashflow_shape(profile)
    if shape == "irregular":
        runway_d = max(1, int(_profile_col(profile, "target_runway_days", 45) or 45))
        horizon_iso = (date.today() + timedelta(days=runway_d)).isoformat()
    else:
        _, is_overdue = _days_until_with_status(str(profile["next_inflow_date"]), today, cycle_days)
        horizon_iso = (
            (date.today() + timedelta(days=cycle_days)).isoformat()
            if is_overdue
            else str(profile["next_inflow_date"])
        )
    rows = conn.execute(
        """
        SELECT amount_paise FROM recurring_bills
        WHERE profile_id = ? AND is_paid = 0 AND is_active = 1 AND due_date_iso <= ?
        """,
        (profile["id"], horizon_iso),
    ).fetchall()
    return sum(int(r["amount_paise"]) for r in rows)


def _profile_col(profile: sqlite3.Row, col: str, default: Any = None) -> Any:
    return profile[col] if col in profile.keys() else default


def _profile_cashflow_shape(profile: sqlite3.Row) -> str:
    raw = str(_profile_col(profile, "cashflow_shape", "") or "").strip()
    if raw:
        return normalize_cashflow_shape(raw)
    return normalize_cashflow_shape(str(profile["income_pattern"] or "fixed_date"))


def _get_cycle_start_iso(profile: sqlite3.Row, today: str, cycle_days: int) -> str:
    explicit = str(_profile_col(profile, "cycle_start_date", "") or "").strip()
    if explicit:
        try:
            date.fromisoformat(explicit[:10])
            return explicit[:10]
        except ValueError:
            pass
    try:
        next_d = date.fromisoformat(str(profile["next_inflow_date"]))
        start = next_d - timedelta(days=max(1, cycle_days))
        today_d = date.fromisoformat(today)
        if start <= today_d:
            return start.isoformat()
    except ValueError:
        pass
    return today


def record_savings_lock(conn: sqlite3.Connection, profile_id: str, amount_paise: int, *, kind: str = "inflow_lock", note: str = "") -> None:
    """Record confirmed money locked into Set aside (separate from leftover sweeps and skipped Buy? items)."""
    if amount_paise <= 0:
        return
    conn.execute(
        """
        INSERT INTO savings_ledger(id, profile_id, date_iso, kind, amount_paise, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("sl-" + uuid.uuid4().hex[:8], profile_id, today_iso(), kind, int(amount_paise), note[:120], _now_iso()),
    )


def get_or_lock_today_snapshot(conn: sqlite3.Connection, profile: sqlite3.Row) -> dict[str, Any]:
    """Fix today's allowed amount each morning using the active cashflow_shape x saving_style engine.

    - fixed_periodic / mixed: divides across days to next_inflow_date.
    - irregular: stretches across target_runway_days (never forces a fake payday or overdue alert).
    - save_first: uses real cash pool after Set aside, bills, and unbilled card spends.
    - spend_cap: tracks total spending (including fixed bills) against cycle_cap_paise, capped by real cash pool.
    """
    profile_id = str(profile["id"])
    today = today_iso()
    cycle_days = max(1, int(profile["cycle_days"] or 30))
    cashflow_shape = _profile_cashflow_shape(profile)
    saving_style = normalize_saving_style(str(_profile_col(profile, "saving_style", "save_first") or "save_first"))
    budget_period = normalize_budget_period(str(_profile_col(profile, "budget_period", "daily") or "daily"))
    balance_floor_paise = max(0, int(_profile_col(profile, "balance_floor_paise", 0) or 0))
    target_runway_days = max(1, int(_profile_col(profile, "target_runway_days", 45) or 45))
    base_cycle_cap_paise = max(0, int(_profile_col(profile, "cycle_cap_paise", 0) or 0))
    cur_month_key = today[:7]
    next_y, next_m = int(today[:4]), int(today[5:7]) + 1
    if next_m > 12:
        next_y, next_m = next_y + 1, 1
    next_month_key = f"{next_y:04d}-{next_m:02d}"
    cap_adj_row = conn.execute(
        "SELECT COALESCE(SUM(delta_paise), 0) AS s FROM period_adjustments WHERE profile_id = ? AND period_key = ?",
        (profile_id, cur_month_key),
    ).fetchone()
    next_adj_row = conn.execute(
        "SELECT COALESCE(SUM(delta_paise), 0) AS s FROM period_adjustments WHERE profile_id = ? AND period_key = ?",
        (profile_id, next_month_key),
    ).fetchone()
    cap_adjustment_paise = int(cap_adj_row["s"]) if cap_adj_row else 0
    next_month_adjustment_paise = int(next_adj_row["s"]) if next_adj_row else 0
    cycle_cap_paise = max(0, base_cycle_cap_paise + cap_adjustment_paise) if base_cycle_cap_paise > 0 else 0
    cycle_cap_buffer_pct = max(0, min(50, int(_profile_col(profile, "cycle_cap_buffer_pct", 10) or 0)))
    floor_amount_paise = max(0, int(_profile_col(profile, "floor_amount_paise", 0) or 0))
    save_first_target_paise = max(0, int(_profile_col(profile, "save_first_target_paise", 0) or 0))
    save_first_pct = max(0, min(90, int(_profile_col(profile, "save_first_pct", 0) or 0)))
    inflow_cadence = str(_profile_col(profile, "inflow_cadence", "monthly") or "monthly")

    if cashflow_shape == "irregular":
        days_remaining = target_runway_days
        is_inflow_overdue = False
    else:
        days_remaining, is_inflow_overdue = _days_until_with_status(
            str(profile["next_inflow_date"]), today, cycle_days
        )

    derived = compute_derived_balances(conn, profile)
    accounts = derived["accounts"]
    spending_balance = int(derived["spending_balance_paise"])
    savings_balance = int(derived["savings_balance_paise"])
    unbilled_cc_net = int(derived["unbilled_cc_net_paise"])
    committed_bills = get_unpaid_bills_before_inflow(conn, profile)
    set_aside = int(profile["set_aside_paise"])

    spent_today = sum(
        int(r["amount_paise"])
        for r in conn.execute(
            """
            SELECT amount_paise FROM transactions
            WHERE profile_id = ? AND date_iso = ? AND kind = 'expense' AND direction = 'debit'
            """,
            (profile_id, today),
        ).fetchall()
    )

    effective_floor = balance_floor_paise if saving_style == "balance_floor" else 0
    cash_pool = compute_spendable_pool_paise(
        spending_accounts_balance_paise=spending_balance,
        set_aside_paise=set_aside,
        unbilled_credit_card_paise=unbilled_cc_net,
        committed_bills_paise=committed_bills,
        balance_floor_paise=effective_floor,
    )

    # Cycle total spending (includes paid reserved bills because spend_cap covers total spending).
    cycle_start_iso = _get_cycle_start_iso(profile, today, cycle_days)
    cycle_spent_paise = sum(
        int(r["amount_paise"])
        for r in conn.execute(
            """
            SELECT amount_paise FROM transactions
            WHERE profile_id = ? AND date_iso >= ? AND date_iso <= ?
              AND direction = 'debit' AND kind IN ('expense', 'bill_payment')
            """,
            (profile_id, cycle_start_iso, today),
        ).fetchall()
    )

    cap_active = saving_style == "spend_cap" and cycle_cap_paise > 0
    cap_committed_total = cycle_spent_paise + committed_bills
    cap_remaining_paise = (cycle_cap_paise - cap_committed_total) if cap_active else None
    cap_used_pct = min(999, round((cap_committed_total * 100) / cycle_cap_paise)) if cap_active else 0
    is_good_cycle = (cap_committed_total <= cycle_cap_paise) if cap_active else None
    cap_buf = compute_cap_buffer_status(
        total_cap_paise=cycle_cap_paise if cap_active else 0,
        committed_paise=cap_committed_total,
        buffer_pct=cycle_cap_buffer_pct,
    )

    if cap_active and cap_remaining_paise is not None:
        # Never allow spending beyond actual available cash even if the cap has headroom.
        current_pool = min(cash_pool, cap_remaining_paise)
    else:
        current_pool = cash_pool

    snap = conn.execute(
        "SELECT * FROM daily_snapshots WHERE profile_id = ? AND date_iso = ?",
        (profile_id, today),
    ).fetchone()
    if snap is None:
        pool_start = current_pool + spent_today
        opening = compute_opening_allowed_paise(pool_start, days_remaining)
        conn.execute(
            """
            INSERT INTO daily_snapshots(profile_id, date_iso, opening_allowed_paise, pool_start_paise, days_remaining)
            VALUES (?, ?, ?, ?, ?)
            """,
            (profile_id, today, opening, pool_start, days_remaining),
        )
        conn.commit()
    else:
        opening = int(snap["opening_allowed_paise"])
        days_remaining = int(snap["days_remaining"])

    view = compute_daily_budget_view(
        opening_allowed_paise=opening,
        pool_start_of_day_paise=current_pool + spent_today,
        spent_today_paise=spent_today,
        days_remaining=days_remaining,
    )

    week_start_iso = get_week_start_iso(date.fromisoformat(today))
    month_start_iso = f"{today[:7]}-01"
    spent_week = sum(
        int(r["amount_paise"])
        for r in conn.execute(
            """
            SELECT amount_paise FROM transactions
            WHERE profile_id = ? AND date_iso >= ? AND date_iso <= ? AND kind = 'expense' AND direction = 'debit'
            """,
            (profile_id, week_start_iso, today),
        ).fetchall()
    )
    spent_month = sum(
        int(r["amount_paise"])
        for r in conn.execute(
            """
            SELECT amount_paise FROM transactions
            WHERE profile_id = ? AND date_iso >= ? AND date_iso <= ? AND kind = 'expense' AND direction = 'debit'
            """,
            (profile_id, month_start_iso, today),
        ).fetchall()
    )
    period_view = compute_period_budget_view(
        budget_period=budget_period,
        opening_daily_paise=view.opening_allowed_paise,
        spent_today_paise=spent_today,
        spent_week_paise=spent_week,
        spent_month_paise=spent_month,
        pool_end_paise=view.pool_paise,
        days_remaining=view.days_remaining,
    )
    # Align Hero monthly view with cycle spending limit when spend_cap is active (D-02 Option A).
    if cap_active and budget_period == "monthly" and cap_remaining_paise is not None:
        effective_rem = min(cash_pool, cap_remaining_paise)
        effective_open = min(cycle_cap_paise, cash_pool + cap_committed_total)
        is_over_cap = effective_rem < 0
        period_view = {
            **period_view,
            "opening_paise": effective_open,
            "spent_paise": cap_committed_total,
            "remaining_paise": effective_rem,
            "is_over": is_over_cap,
            "kicker": "Over this month" if is_over_cap else "Safe this month",
        }

    # Runway calculation (most useful for irregular, also exposed cleanly to Coach/Ask tools)
    burn_basis = (cycle_cap_paise // max(1, cycle_days)) if cap_active else opening
    runway_days = compute_runway_days(pool_paise=cash_pool, daily_burn_paise=burn_basis)

    # Goal-feasibility pacing
    target_paise = int(_profile_col(profile, "set_aside_target_paise", 0) or 0)
    target_date_str = str(_profile_col(profile, "set_aside_target_date", "") or "").strip() or None
    goal_pacing = compute_goal_feasibility(
        saved_paise=set_aside,
        target_paise=target_paise,
        target_date_iso=target_date_str,
        today_date_iso=today,
    )

    # Locked savings in current cycle (for save_first progress)
    locked_cycle_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount_paise), 0) AS total
        FROM savings_ledger
        WHERE profile_id = ? AND date_iso >= ? AND date_iso <= ?
        """,
        (profile_id, cycle_start_iso, today),
    ).fetchone()
    locked_this_cycle_paise = int(locked_cycle_row["total"]) if locked_cycle_row else 0

    # Multi-goal sinking funds & planned buys (reconciled against Set aside)
    goal_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM goals WHERE profile_id = ? ORDER BY created_at ASC",
            (profile_id,),
        ).fetchall()
    ]
    goals_plan = compute_goals_plan(
        goal_rows,
        set_aside_paise=set_aside,
        today_date_iso=today,
        available_daily_paise=view.opening_allowed_paise,
    )

    return {
        "view": view,
        "spending_balance_paise": spending_balance,
        "savings_balance_paise": savings_balance,
        "set_aside_paise": set_aside,
        "committed_bills_paise": committed_bills,
        "unbilled_cc_paise": unbilled_cc_net,
        "days_remaining": days_remaining,
        "cycle_days": cycle_days,
        "is_inflow_overdue": is_inflow_overdue,
        "oldest_balance_age_days": _oldest_balance_age_days(accounts),
        "has_balance_check": profile["last_balance_checked_at"] is not None,
        # Phase 1 two-axis fields
        "cashflow_shape": cashflow_shape,
        "saving_style": saving_style,
        "budget_period": budget_period,
        "balance_floor_paise": balance_floor_paise,
        "effective_floor_paise": effective_floor,
        "period_view": period_view,
        "spent_week_paise": spent_week,
        "spent_month_paise": spent_month,
        "inflow_cadence": inflow_cadence,
        "target_runway_days": target_runway_days,
        "floor_amount_paise": floor_amount_paise,
        "base_cycle_cap_paise": base_cycle_cap_paise,
        "cycle_cap_paise": cycle_cap_paise,
        "cap_adjustment_paise": cap_adjustment_paise,
        "next_month_adjustment_paise": next_month_adjustment_paise,
        "cur_month_key": cur_month_key,
        "next_month_key": next_month_key,
        "cycle_cap_buffer_pct": cycle_cap_buffer_pct,
        "cycle_start_iso": cycle_start_iso,
        "cycle_spent_paise": cycle_spent_paise,
        "cap_active": cap_active,
        "cap_committed_total_paise": cap_committed_total,
        "cap_remaining_paise": cap_remaining_paise,
        "cap_used_pct": cap_used_pct,
        "is_good_cycle": is_good_cycle,
        "cap_base_paise": int(cap_buf["base_cap_paise"]),
        "cap_zone": str(cap_buf["zone"]),
        "cap_buffer_total_paise": int(cap_buf["buffer_total_paise"]),
        "cap_buffer_remaining_paise": int(cap_buf["buffer_remaining_paise"]),
        "cash_pool_paise": cash_pool,
        "runway_days": runway_days,
        "save_first_target_paise": save_first_target_paise,
        "save_first_pct": save_first_pct,
        "locked_this_cycle_paise": locked_this_cycle_paise,
        "goal_pacing": goal_pacing,
        "goals_plan": goals_plan,
    }


def _oldest_balance_age_days(accounts: list[sqlite3.Row]) -> int | None:
    spending_accs = [a for a in accounts if str(a["account_type"]) in SPENDING_ACCOUNT_TYPES]
    checked_dates: list[date] = []
    for a in spending_accs:
        raw = a["balance_checked_at"]
        if raw:
            try:
                checked_dates.append(date.fromisoformat(str(raw)[:10]))
            except ValueError:
                pass
    if not checked_dates:
        return None
    return max(0, (date.today() - min(checked_dates)).days)


def get_money_accounted_for(conn: sqlite3.Connection, profile: sqlite3.Row) -> dict[str, Any]:
    """Use the gap saved at the most recent full balance check (CSV imports never count as a check)."""
    has_check = (
        profile["last_balance_checked_at"] is not None
        and profile["last_check_gap_paise"] is not None
    )
    if not has_check:
        return compute_money_accounted_for(has_balance_check=False, tracked_change_paise=0, actual_change_paise=0)
    tracked_delta = int(profile["last_check_tracked_delta_paise"] or 0)
    actual_delta = int(profile["last_check_actual_delta_paise"] or 0)
    return compute_money_accounted_for(
        has_balance_check=True,
        tracked_change_paise=tracked_delta,
        actual_change_paise=actual_delta,
    )


def load_tx_facts(conn: sqlite3.Connection, profile_id: str) -> list[TxFact]:
    rows = conn.execute(
        """
        SELECT t.*, COALESCE(a.account_type, 'spending') AS acc_type
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        WHERE t.profile_id = ?
        ORDER BY t.date_iso DESC, t.created_at DESC
        """,
        (profile_id,),
    ).fetchall()
    return [
        TxFact(
            id=str(r["id"]),
            date_iso=str(r["date_iso"]),
            amount_paise=int(r["amount_paise"]),
            direction=str(r["direction"]),
            kind=str(r["kind"]),
            payee=str(r["payee"]),
            category=str(r["category"]),
            worth_it=r["worth_it"],
            worth_it_rating=int(r["worth_it_rating"]) if ("worth_it_rating" in r.keys() and r["worth_it_rating"] is not None) else None,
            worth_it_note=str(r["worth_it_note"]) if ("worth_it_note" in r.keys() and r["worth_it_note"]) else None,
            tx_time_hhmm=r["tx_time_hhmm"],
            account_type=str(r["acc_type"]),
            is_one_off=bool(int(r["is_one_off"])) if "is_one_off" in r.keys() else False,
        )
        for r in rows
    ]


def get_week_start_iso(d: date | None = None) -> str:
    ref = d or date.today()
    return (ref - timedelta(days=ref.weekday())).isoformat()


def get_yesterday_leftover(conn: sqlite3.Connection, profile: sqlite3.Row, snap: dict[str, Any]) -> dict[str, Any] | None:
    """Offer yesterday's finished-day leftover ONLY if a locked snapshot exists, hasn't been swept, and user is not over budget."""
    view = snap["view"]
    pview = snap.get("period_view") or {}
    if view.is_over or int(view.pool_paise) <= 0 or bool(pview.get("is_over")):
        return None
    if snap.get("cap_active") and snap.get("cap_remaining_paise") is not None and int(snap["cap_remaining_paise"]) <= 0:
        return None
    profile_id = str(profile["id"])
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    already = conn.execute(
        "SELECT id FROM goal_sweeps WHERE profile_id = ? AND for_date_iso = ?",
        (profile_id, yesterday),
    ).fetchone()
    if already is not None:
        return None
    y_snap = conn.execute(
        "SELECT opening_allowed_paise FROM daily_snapshots WHERE profile_id = ? AND date_iso = ?",
        (profile_id, yesterday),
    ).fetchone()
    if y_snap is None:
        return None
    spent_y = sum(
        int(r["amount_paise"])
        for r in conn.execute(
            """
            SELECT amount_paise FROM transactions
            WHERE profile_id = ? AND date_iso = ? AND kind = 'expense' AND direction = 'debit'
            """,
            (profile_id, yesterday),
        ).fetchall()
    )
    leftover = int(y_snap["opening_allowed_paise"]) - spent_y
    if leftover <= 0:
        return None
    view = snap["view"]
    future_days = max(1, int(view.days_remaining) - 1) if int(view.days_remaining) > 1 else 1
    before_daily = max(0, int(view.pool_paise) // future_days)
    after_daily = max(0, (int(view.pool_paise) - leftover) // future_days)
    return {
        "for_date_iso": yesterday,
        "amount_paise": leftover,
        "before_daily_paise": before_daily,
        "after_daily_paise": after_daily,
    }


def get_skipped_total_paise(conn: sqlite3.Connection, profile_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_paise), 0) AS total FROM buy_decisions WHERE profile_id = ? AND decision = 'skip'",
        (profile_id,),
    ).fetchone()
    return int(row["total"]) if row else 0


def get_monthly_savings_summary(conn: sqlite3.Connection, profile: sqlite3.Row) -> dict[str, int | str]:
    """Summarize savings for the current calendar month: locked inflow savings + leftover sweeps + skipped Buy? items (separate)."""
    profile_id = str(profile["id"])
    month_prefix = today_iso()[:7]
    month_label = date.today().strftime("%B")
    swept_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount_paise), 0) AS total, COUNT(*) AS cnt
        FROM goal_sweeps
        WHERE profile_id = ? AND for_date_iso LIKE ?
        """,
        (profile_id, f"{month_prefix}-%"),
    ).fetchone()
    swept_month_paise = int(swept_row["total"]) if swept_row else 0
    swept_count = int(swept_row["cnt"]) if swept_row else 0
    locked_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount_paise), 0) AS total, COUNT(*) AS cnt
        FROM savings_ledger
        WHERE profile_id = ? AND date_iso LIKE ?
        """,
        (profile_id, f"{month_prefix}-%"),
    ).fetchone()
    locked_month_paise = int(locked_row["total"]) if locked_row else 0
    locked_count = int(locked_row["cnt"]) if locked_row else 0
    total_saved_month_paise = swept_month_paise + locked_month_paise
    set_aside_paise = int(profile["set_aside_paise"] or 0)
    target_paise = int(profile["set_aside_target_paise"] or 0) if "set_aside_target_paise" in profile.keys() else 0
    skipped_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount_paise), 0) AS total
        FROM buy_decisions
        WHERE profile_id = ? AND decision = 'skip' AND substr(created_at, 1, 7) = ?
        """,
        (profile_id, month_prefix),
    ).fetchone()
    skipped_month_paise = int(skipped_row["total"]) if skipped_row else 0
    return {
        "month_label": month_label,
        "swept_month_paise": swept_month_paise,
        "swept_count": swept_count,
        "locked_month_paise": locked_month_paise,
        "locked_count": locked_count,
        "total_saved_month_paise": total_saved_month_paise,
        "set_aside_paise": set_aside_paise,
        "target_paise": target_paise,
        "skipped_month_paise": skipped_month_paise,
    }


def get_primary_spending_account_id(conn: sqlite3.Connection, profile_id: str) -> str | None:
    """Return the primary non-classification spending account (bank first, then pockets)."""
    row = conn.execute(
        """
        SELECT id FROM accounts
        WHERE profile_id = ?
          AND account_type IN ('spending', 'cash_pocket', 'upi_lite_pocket')
          AND needs_classification = 0
        ORDER BY CASE WHEN account_type = 'spending' THEN 0 ELSE 1 END, display_name ASC
        LIMIT 1
        """,
        (profile_id,),
    ).fetchone()
    return str(row["id"]) if row else None


def get_last_used_spending_account_id(conn: sqlite3.Connection, profile_id: str) -> str | None:
    row = conn.execute(
        """
        SELECT t.account_id
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        WHERE t.profile_id = ?
          AND a.account_type IN ('spending', 'cash_pocket', 'upi_lite_pocket')
          AND a.needs_classification = 0
        ORDER BY t.date_iso DESC, t.created_at DESC
        LIMIT 1
        """,
        (profile_id,),
    ).fetchone()
    if row and row["account_id"]:
        return str(row["account_id"])
    fallback = conn.execute(
        """
        SELECT id FROM accounts
        WHERE profile_id = ? AND account_type IN ('spending', 'cash_pocket', 'upi_lite_pocket')
          AND needs_classification = 0
        ORDER BY display_name ASC LIMIT 1
        """,
        (profile_id,),
    ).fetchone()
    return str(fallback["id"]) if fallback else None


# ---------------------------------------------------------------------------
# Pip Agent Storage Helpers (Settings, Memory, Messages, Approvals, Activity)
# ---------------------------------------------------------------------------

VALID_CAPABILITY_MODES = ("off", "read", "ask", "auto")
CAPABILITY_COLUMNS = {
    "ledger": "cap_ledger",
    "bills_promises": "cap_bills_promises",
    "budget_goals": "cap_budget_goals",
    "memory": "cap_memory",
}


def get_agent_settings(conn: sqlite3.Connection, profile_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM agent_settings WHERE profile_id = ?", (profile_id,)).fetchone()
    if row is None:
        now = _now_iso()
        conn.execute(
            """
            INSERT OR IGNORE INTO agent_settings
            (profile_id, enabled, cap_ledger, cap_bills_promises, cap_budget_goals, cap_memory, updated_at)
            VALUES (?, 1, 'ask', 'ask', 'ask', 'ask', ?)
            """,
            (profile_id, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM agent_settings WHERE profile_id = ?", (profile_id,)).fetchone()
    return {
        "profile_id": profile_id,
        "enabled": bool(int(row["enabled"])),
        "proactive_enabled": bool(int(row["proactive_enabled"])) if "proactive_enabled" in row.keys() else True,
        "cap_ledger": str(row["cap_ledger"]) if row["cap_ledger"] in VALID_CAPABILITY_MODES else "ask",
        "cap_bills_promises": str(row["cap_bills_promises"]) if row["cap_bills_promises"] in VALID_CAPABILITY_MODES else "ask",
        "cap_budget_goals": str(row["cap_budget_goals"]) if row["cap_budget_goals"] in VALID_CAPABILITY_MODES else "ask",
        "cap_memory": str(row["cap_memory"]) if row["cap_memory"] in VALID_CAPABILITY_MODES else "ask",
        "updated_at": str(row["updated_at"]),
    }


def update_agent_settings(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    enabled: bool | None = None,
    proactive_enabled: bool | None = None,
    cap_ledger: str | None = None,
    cap_bills_promises: str | None = None,
    cap_budget_goals: str | None = None,
    cap_memory: str | None = None,
) -> dict[str, Any]:
    cur = get_agent_settings(conn, profile_id)
    new_enabled = cur["enabled"] if enabled is None else bool(enabled)
    new_proactive = cur["proactive_enabled"] if proactive_enabled is None else bool(proactive_enabled)
    new_vals = {
        "cap_ledger": cap_ledger if cap_ledger in VALID_CAPABILITY_MODES else cur["cap_ledger"],
        "cap_bills_promises": cap_bills_promises if cap_bills_promises in VALID_CAPABILITY_MODES else cur["cap_bills_promises"],
        "cap_budget_goals": cap_budget_goals if cap_budget_goals in VALID_CAPABILITY_MODES else cur["cap_budget_goals"],
        "cap_memory": cap_memory if cap_memory in VALID_CAPABILITY_MODES else cur["cap_memory"],
    }
    conn.execute(
        """
        UPDATE agent_settings
        SET enabled = ?, proactive_enabled = ?, cap_ledger = ?, cap_bills_promises = ?, cap_budget_goals = ?, cap_memory = ?, updated_at = ?
        WHERE profile_id = ?
        """,
        (
            1 if new_enabled else 0,
            1 if new_proactive else 0,
            new_vals["cap_ledger"],
            new_vals["cap_bills_promises"],
            new_vals["cap_budget_goals"],
            new_vals["cap_memory"],
            _now_iso(),
            profile_id,
        ),
    )
    return get_agent_settings(conn, profile_id)


def get_active_dismissals(conn: sqlite3.Connection, profile_id: str, today_date_iso: str) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT rule_key, entity_id FROM proactive_dismissals WHERE profile_id = ? AND snoozed_until > ?",
        (profile_id, today_date_iso),
    ).fetchall()
    return {(str(r["rule_key"]), str(r["entity_id"])) for r in rows}


def snooze_proactive_rule(
    conn: sqlite3.Connection,
    profile_id: str,
    rule_key: str,
    entity_id: str,
    *,
    days: int = 7,
) -> None:
    until = (date.today() + timedelta(days=max(1, min(90, days)))).isoformat()
    conn.execute(
        """
        INSERT INTO proactive_dismissals(profile_id, rule_key, entity_id, snoozed_until, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(profile_id, rule_key, entity_id)
        DO UPDATE SET snoozed_until = excluded.snoozed_until, created_at = excluded.created_at
        """,
        (profile_id, rule_key[:60], entity_id[:80], until, _now_iso()),
    )


def log_agent_activity(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    actor: str,
    event_type: str,
    capability: str,
    user_summary: str,
    tool_name: str = "",
    detail: dict[str, Any] | None = None,
    status: str = "ok",
) -> str:
    import json

    log_id = "act-" + uuid.uuid4().hex[:10]
    conn.execute(
        """
        INSERT INTO agent_activity_log
        (id, profile_id, created_at, actor, event_type, capability, tool_name, user_summary, detail_json, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            log_id,
            profile_id,
            _now_iso(),
            actor[:20],
            event_type[:40],
            capability[:30],
            tool_name[:60],
            user_summary[:240],
            json.dumps(detail or {}, ensure_ascii=False)[:4000],
            status[:20],
        ),
    )
    return log_id


def get_agent_memories(conn: sqlite3.Connection, profile_id: str, *, active_only: bool = True) -> list[sqlite3.Row]:
    if active_only:
        return conn.execute(
            "SELECT * FROM agent_memories WHERE profile_id = ? AND active = 1 ORDER BY created_at DESC",
            (profile_id,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM agent_memories WHERE profile_id = ? ORDER BY active DESC, created_at DESC",
        (profile_id,),
    ).fetchall()


def _ensure_agent_thread_column(conn: sqlite3.Connection) -> None:
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(agent_messages)").fetchall()}
    if "thread_id" not in cols:
        conn.execute("ALTER TABLE agent_messages ADD COLUMN thread_id TEXT")


def create_agent_thread(conn: sqlite3.Connection, profile_id: str, title: str = "New chat") -> str:
    _ensure_agent_thread_column(conn)
    tid = "thr-" + uuid.uuid4().hex[:10]
    now = _now_iso()
    conn.execute(
        "INSERT INTO agent_threads(id, profile_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (tid, profile_id, (title or "New chat").strip()[:60] or "New chat", now, now),
    )
    return tid


def list_agent_threads(conn: sqlite3.Connection, profile_id: str, *, limit: int = 20) -> list[sqlite3.Row]:
    _ensure_agent_thread_column(conn)
    return conn.execute(
        "SELECT * FROM agent_threads WHERE profile_id = ? ORDER BY updated_at DESC LIMIT ?",
        (profile_id, max(1, min(50, limit))),
    ).fetchall()


def ensure_default_thread(conn: sqlite3.Connection, profile_id: str) -> str:
    _ensure_agent_thread_column(conn)
    latest = conn.execute(
        "SELECT id FROM agent_threads WHERE profile_id = ? ORDER BY updated_at DESC LIMIT 1",
        (profile_id,),
    ).fetchone()
    if latest:
        return str(latest["id"])
    # Migrate any legacy NULL-thread messages into the initial thread
    legacy = conn.execute(
        "SELECT content FROM agent_messages WHERE profile_id = ? AND thread_id IS NULL ORDER BY created_at ASC LIMIT 1",
        (profile_id,),
    ).fetchone()
    title = str(legacy["content"]).strip()[:42] if legacy else "New chat"
    tid = create_agent_thread(conn, profile_id, title=title or "New chat")
    conn.execute(
        "UPDATE agent_messages SET thread_id = ? WHERE profile_id = ? AND thread_id IS NULL",
        (tid, profile_id),
    )
    conn.commit()
    return tid


def get_agent_messages(
    conn: sqlite3.Connection,
    profile_id: str,
    *,
    limit: int = 30,
    thread_id: str | None = None,
) -> list[sqlite3.Row]:
    _ensure_agent_thread_column(conn)
    if thread_id:
        rows = conn.execute(
            "SELECT * FROM agent_messages WHERE profile_id = ? AND thread_id = ? ORDER BY created_at DESC LIMIT ?",
            (profile_id, thread_id, max(1, min(100, limit))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM agent_messages WHERE profile_id = ? ORDER BY created_at DESC LIMIT ?",
            (profile_id, max(1, min(100, limit))),
        ).fetchall()
    return list(reversed(rows))


def get_pending_agent_actions(conn: sqlite3.Connection, profile_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM agent_pending_actions WHERE profile_id = ? AND status = 'pending' ORDER BY created_at ASC",
        (profile_id,),
    ).fetchall()


def get_agent_activity(conn: sqlite3.Connection, profile_id: str, *, limit: int = 80) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM agent_activity_log WHERE profile_id = ? ORDER BY created_at DESC LIMIT ?",
        (profile_id, max(1, min(200, limit))),
    ).fetchall()
