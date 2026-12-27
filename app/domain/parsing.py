"""Normalizers for real UPI screenshots (Navi, PhonePe, GPay, Paytm, Slice) and bank CSV narrations."""

from __future__ import annotations

from datetime import datetime
import re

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
