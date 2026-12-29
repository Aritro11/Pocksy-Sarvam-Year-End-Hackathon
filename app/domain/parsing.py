"""Normalizers for real UPI screenshots (Navi, PhonePe, GPay, Paytm, Slice) and bank CSV narrations."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
import re
from typing import Any

_UTR_RE = re.compile(r"\b(\d{12})\b")
_LAST4_RE = re.compile(r"(\d{4})\s*$")
_LAST4_ANY_RE = re.compile(r"(?:xx|x+|\*|-|\s)(\d{4})(?:\b|$)", re.IGNORECASE)

_BANK_ALIASES = {
    "state bank of india": "sbi",
    "sbi": "sbi",
    "hdfc bank": "hdfc",
    "hdfc": "hdfc",
    "icici bank": "icici",
    "icici": "icici",
    "axis bank": "axis",
    "axis": "axis",
    "kotak": "kotak",
    "punjab national bank": "pnb",
    "pnb": "pnb",
    "slice": "slice",
    "federal bank": "federal",
    "canara": "canara",
    "bob": "bob",
    "bank of baroda": "bob",
    "upi lite": "upi_lite",
}

_DATE_FORMATS = (
    "%d %b %Y, %I:%M %p",       # 24 Dec 2026, 5:04 PM / 14 Dec 2026, 12:41 pm
    "%I:%M %p, %d %b %Y",       # 02:28 PM, 25 Jul 2026
    "%d %b '%y, %I:%M %p",      # 19 Dec '26, 10:20 pm
    "%d %b '%y",                 # 05 Dec '26 (Slice)
    "%d %B '%y",                 # 05 December '26
    "%I:%M %p on %d %b %Y",     # 06:25 pm on 12 Dec 2026
    "%d %B %Y, %I:%M %p",
    "%d %b %Y %I:%M %p",
    "%d %b %Y %H:%M",
    "%d %b %Y",                 # 01 Dec 2026
    "%d %b %y",                 # 01 Dec 26
    "%d-%b-%Y %H:%M:%S",
    "%d-%b-%Y %H:%M",
    "%d-%b-%Y",                 # 01-Dec-2026
    "%d-%b-%y",                 # 01-Dec-26
    "%d %B %Y",                 # 01 December 2026
    "%d %B %y",
    "%d-%B-%Y",
    "%d-%B-%y",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y",                 # 01-12-2026
    "%d-%m-%y %H:%M:%S",
    "%d-%m-%y %H:%M",
    "%d-%m-%y",                 # 01-12-26
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",                 # 01/12/2026
    "%d/%m/%y %H:%M:%S",
    "%d/%m/%y %H:%M",
    "%d/%m/%y",                 # 01/12/26
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
)


def extract_utr(text: str | None) -> str | None:
    """Extract a 12-digit UTR/RRN from a field or bank CSV narration string."""
    if not text:
        return None
    m = _UTR_RE.search(str(text))
    return m.group(1) if m else None


def normalize_account_key(hint: str | None) -> str | None:
    """Normalize 'State Bank Of India - 1969', 'State Bank of India 1969', etc. to 'sbi-1969'."""
    if not hint:
        return None
    raw = str(hint).strip()
    if not raw:
        return None
    lower = raw.lower()
    bank_code = None
    for phrase, code in _BANK_ALIASES.items():
        if phrase in lower:
            bank_code = code
            break
    last4_match = _LAST4_RE.search(raw) or _LAST4_ANY_RE.search(raw)
    last4 = last4_match.group(1) if last4_match else None
    is_cc = bool(re.search(r"\b(cc|credit\s*card)\b", lower))

    if bank_code and last4:
        return f"{bank_code}-cc-{last4}" if is_cc else f"{bank_code}-{last4}"
    if bank_code:
        return f"{bank_code}-cc" if is_cc else bank_code
    if last4:
        return f"acct-{last4}"
    slug = re.sub(r"[^a-z0-9]+", "-", lower).strip("-")
    return slug[:32] or None


def infer_account_type_hint(hint: str | None) -> str:
    """Best-effort type hint for a newly discovered account; user always confirms spending vs savings."""
    if not hint:
        return "spending"
    lower = hint.lower()
    if "upi lite" in lower or "upilite" in lower:
        return "upi_lite_pocket"
    if re.search(r"\b(cc|credit\s*card)\b", lower):
        return "credit_card"
    return "spending"


def normalize_status(raw: str | None) -> str:
    """Normalize varied app status strings ('Paid Successfully', 'Completed', 'SUCCESSFUL')."""
    if not raw:
        return "unknown"
    lower = raw.strip().lower()
    if any(tok in lower for tok in ("fail", "declin", "reject", "cancel")):
        return "failed"
    if any(tok in lower for tok in ("pend", "process", "initiat")):
        return "pending"
    if any(tok in lower for tok in ("success", "paid", "complet")):
        return "completed"
    return "unknown"


def parse_receipt_datetime_checked(raw: str | None, *, fallback_date_iso: str) -> tuple[str, bool]:
    """Convert observed receipt/bank date strings into (YYYY-MM-DD, used_fallback)."""
    if not raw or not str(raw).strip():
        return (fallback_date_iso, True)
    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    cleaned = cleaned.replace("\u2019", "'").replace("\u2018", "'")
    cleaned = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE)
    cleaned_upper = re.sub(r"\b(am|pm)\b", lambda m: m.group(1).upper(), cleaned, flags=re.IGNORECASE)
    # Strip trailing timezone Z or +05:30 on ISO timestamps
    iso_clean = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", cleaned_upper).strip()
    for candidate in (cleaned_upper, iso_clean):
        for fmt in _DATE_FORMATS:
            try:
                return (datetime.strptime(candidate, fmt).date().isoformat(), False)
            except ValueError:
                continue
    return (fallback_date_iso, True)


def parse_receipt_datetime(raw: str | None, *, fallback_date_iso: str) -> str:
    """Convert observed receipt date strings into YYYY-MM-DD."""
    return parse_receipt_datetime_checked(raw, fallback_date_iso=fallback_date_iso)[0]


def extract_time_hhmm(raw: str | None) -> str | None:
    """Extract 24-hour HH:MM from receipt timestamp strings when present."""
    if not raw:
        return None
    cleaned = re.sub(r"\s+", " ", raw.strip())
    cleaned_upper = re.sub(r"\b(am|pm)\b", lambda m: m.group(1).upper(), cleaned, flags=re.IGNORECASE)
    for fmt in _DATE_FORMATS:
        if "%H" in fmt or "%I" in fmt:
            try:
                dt = datetime.strptime(cleaned_upper, fmt)
                return dt.strftime("%H:%M")
            except ValueError:
                continue
    m = re.search(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b", cleaned, re.IGNORECASE)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hh < 12:
        hh += 12
    elif ampm == "am" and hh == 12:
        hh = 0
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}"
    return None


_INTEREST_DESC_RE = re.compile(
    r"\b(interest\s+cr\.?|interest\s+credit|interest\s+paid|int\.?\s*pd|savings\s+interest)\b",
    re.IGNORECASE,
)


def is_interest_credit_row(description: str | None, direction: str) -> bool:
    """Detect daily bank interest credit rows (e.g. Slice 'Interest Cr. for 05-Dec-2026')."""
    if direction != "credit" or not description:
        return False
    return bool(_INTEREST_DESC_RE.search(description))


def clean_statement_payee(description: str | None) -> str:
    """Extract a readable merchant/payee name from common Slice & SBI UPI narrations."""
    raw = re.sub(r"\s+", " ", str(description or "").strip())
    if not raw:
        return "Statement entry"
    # SBI: WDL TFR UPI/DR/609953487966/SANJAM DAS/IBKL/...
    m_sbi = re.search(r"UPI/(?:DR|CR)/\d{10,14}/([^/]+)", raw, re.IGNORECASE)
    if m_sbi:
        name = m_sbi.group(1).strip()
        if name:
            return name[:80]
    # Slice: UPI-Debit-986569011433-Swiggy-Instamart-order / Amazon Pay on Delivery-...
    m_slice = re.search(r"UPI-(?:Debit|Credit)-\d{10,14}-(.+)", raw, re.IGNORECASE)
    if m_slice:
        tail = m_slice.group(1).strip()
        # Preserve hyphenated merchant names while stripping trailing noise/reference segments (D-13).
        parts = [p.strip() for p in tail.split("-") if p.strip()]
        kept: list[str] = []
        for idx, p in enumerate(parts):
            low = p.lower()
            if idx > 0 and (
                low in {"order", "payment", "pay", "txn", "transfer", "upi", "imps", "neft", "refund"}
                or re.fullmatch(r"[a-z]{4}0[a-z0-9]{6}", low)
                or re.fullmatch(r"(?:ref|utr|rrn)?\s*\d{6,}", low)
                or re.fullmatch(r"(?:hdfc|icici|sbi|axis|kotak|yesb|utib|ibkl|paytm|slice)\w*", low)
            ):
                break
            kept.append(p)
        name = " ".join(kept).strip() if kept else (parts[0] if parts else "")
        if name:
            return name[:80]
    # Slice Fund Transfer: Fund Transfer-Credit-REF 635800059293-slice small finance bank-...
    m_ft = re.search(r"Fund\s+Transfer-(?:Credit|Debit)-REF\s+\w+-([^-]+)", raw, re.IGNORECASE)
    if m_ft:
        bank = m_ft.group(1).strip()
        if bank:
            return f"Fund transfer ({bank})"[:80]
    return raw[:80]


def aggregate_interest_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse daily bank interest credits within the same month into one Income row.

    Preserves exact integer paise totals so statement reconciliation remains accurate,
    while attaching `interest_breakdown` for expandable UI inspection before import.
    """
    regular: list[dict[str, Any]] = []
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        desc = str(row.get("raw_note") or row.get("payee") or "")
        direction = str(row.get("direction") or "debit")
        if is_interest_credit_row(desc, direction):
            dt_iso = str(row.get("date_iso") or "")
            mk = dt_iso[:7] if len(dt_iso) >= 7 else "unknown"
            buckets[mk].append(row)
        else:
            regular.append(row)

    summaries: list[dict[str, Any]] = []
    for mk, items in sorted(buckets.items()):
        if len(items) == 1:
            single = dict(items[0])
            single["category"] = "Income"
            single["kind"] = "income"
            single["is_interest_summary"] = False
            summaries.append(single)
            continue
        items_sorted = sorted(items, key=lambda r: str(r.get("date_iso") or ""))
        total_paise = sum(int(r["amount_paise"]) for r in items_sorted)
        last_date = str(items_sorted[-1].get("date_iso") or "")
        first_date = str(items_sorted[0].get("date_iso") or "")
        try:
            m_label = date.fromisoformat(f"{mk}-01").strftime("%b %Y")
        except ValueError:
            m_label = mk
        summaries.append(
            {
                "date_iso": last_date,
                "amount_paise": total_paise,
                "direction": "credit",
                "payee": f"Interest earned ({m_label})",
                "category": "Income",
                "kind": "income",
                "utr": None,
                "raw_note": f"{len(items_sorted)} daily interest credits ({first_date} to {last_date})",
                "date_fallback": False,
                "is_interest_summary": True,
                "summary_count": len(items_sorted),
                "interest_breakdown": [
                    {
                        "date_iso": str(it.get("date_iso") or ""),
                        "amount_paise": int(it["amount_paise"]),
                        "description": str(it.get("raw_note") or it.get("payee") or ""),
                    }
                    for it in items_sorted
                ],
            }
        )

    combined = regular + summaries
    combined.sort(key=lambda r: str(r.get("date_iso") or ""), reverse=True)
    return combined
