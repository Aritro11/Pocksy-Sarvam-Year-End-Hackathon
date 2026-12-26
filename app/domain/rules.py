"""Deduplication, self-transfer detection, and 'Money accounted for' trust logic."""

from __future__ import annotations

from dataclasses import dataclass
import re

from app.domain import format_inr


@dataclass(frozen=True)
class TxCandidate:
    id: str
    date_iso: str
    amount_paise: int
    direction: str  # debit | credit
    payee: str
    utr: str | None = None
    kind: str = "expense"


def check_duplicate(
    incoming: TxCandidate,
    existing: list[TxCandidate],
) -> tuple[str, str | None]:
    """Strict deduplication rule:
    - Auto-merge ONLY when non-empty UTR matches exactly.
    - Same amount + same date WITHOUT matching UTR -> ask user (two ₹20 chais can both be real!).
    Returns (action, matched_id) where action in {'none', 'auto_merge', 'ask'}.
    """
    if incoming.utr:
        for row in existing:
            if row.utr and row.utr == incoming.utr:
                return ("auto_merge", row.id)

    for row in existing:
        if (
            row.amount_paise == incoming.amount_paise
            and row.date_iso == incoming.date_iso
            and row.direction == incoming.direction
        ):
            return ("ask", row.id)
    return ("none", None)


def name_match_level(payee: str, user_name: str) -> str:
    """Classify payee-vs-user name similarity: 'exact', 'partial', or 'none'.

    - 'exact': matches the existing deterministic rule (e.g. 'ARITRO HALDER' vs 'Aritro Halder').
    - 'partial': shares at least one 3+ char token (e.g. 'A HALDER' vs 'Aritro Halder').
    - 'none': no shared name token (skip Prism, treat as spending).
    """
    if not payee or not user_name:
        return "none"
    p_tokens = {t for t in re.findall(r"[a-z]+", payee.lower()) if len(t) >= 3}
    u_tokens = {t for t in re.findall(r"[a-z]+", user_name.lower()) if len(t) >= 3}
    if not u_tokens or not p_tokens:
        return "none"
    overlap = p_tokens & u_tokens
    if not overlap:
        return "none"
    if len(u_tokens) >= 2 and len(overlap) >= 2:
        return "exact"
    if len(u_tokens) == 1 and overlap:
        return "exact"
    return "partial"


def name_matches_user(payee: str, user_name: str) -> bool:
    """Return True if payee likely matches the user's own name (possible transfer to unknown account)."""
    return name_match_level(payee, user_name) == "exact"


def find_matching_self_transfer(
    incoming: TxCandidate,
    existing: list[TxCandidate],
) -> str | None:
    """Find an opposite-direction, same-amount, same-date transaction to pair as a self-transfer."""
    opposite = "credit" if incoming.direction == "debit" else "debit"
    for row in existing:
        if (
            row.direction == opposite
            and row.amount_paise == incoming.amount_paise
            and row.date_iso == incoming.date_iso
            and row.kind != "transfer"
        ):
            return row.id
    return None


def is_card_bill_payment(payee: str) -> bool:
    lower = payee.lower()
    return any(
        phrase in lower
        for phrase in ("credit card", "card bill", "cred ", "cred club", "slice bill", "cc payment", "card repayment")
    )


def is_upi_lite_topup(payee: str) -> bool:
    lower = payee.lower()
    return "upi lite" in lower or "upilite" in lower


def compute_money_accounted_for(
    *,
    has_balance_check: bool,
    tracked_change_paise: int,
    actual_change_paise: int,
) -> dict[str, str | int | None]:
    """Never invent a percentage before the first balance check or statement import."""
    if not has_balance_check:
        return {
            "status": "pending",
            "label": "Pending check",
            "percent": None,
            "gap_paise": None,
        }
    gap = actual_change_paise - tracked_change_paise
    denom = max(abs(actual_change_paise), abs(tracked_change_paise), 1)
    matched = max(0, denom - abs(gap))
    pct = min(100, round((matched * 100) / denom))
    gap_text = "Exact match" if gap == 0 else f"{format_inr(abs(gap))} unlogged"
    return {
        "status": "verified",
        "label": f"{pct}% accounted for · {gap_text}",
        "percent": pct,
        "gap_paise": gap,
    }
