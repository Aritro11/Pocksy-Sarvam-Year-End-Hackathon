"""In-memory PDF pre-flight helper using pypdf.

Handles encryption detection, in-memory password unlock (passwords are never stored,
logged, or forwarded to external APIs), page counting, scanned-vs-digital detection,
and page-range slicing before sending the PDF to Sarvam Document AI.
"""

from __future__ import annotations

import io
from typing import Any

from pypdf import PdfReader, PdfWriter

DEFAULT_MAX_PAGES_PER_JOB = 10


def inspect_and_prepare_pdf(
    raw_bytes: bytes,
    *,
    password: str | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES_PER_JOB,
) -> dict[str, Any]:
    """Validate, optionally decrypt, inspect, and slice a PDF entirely in memory."""
    if not raw_bytes or not raw_bytes.startswith(b"%PDF-"):
        return {"ok": False, "error": "Invalid PDF file."}

    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
    except Exception:
        return {"ok": False, "error": "Could not read this PDF. It may be corrupted."}

    was_encrypted = bool(reader.is_encrypted)
    if was_encrypted:
        pwd = (password or "").strip()
        if not pwd:
            return {
                "ok": False,
                "needs_password": True,
                "wrong_password": False,
                "error": "This PDF is password-protected. Enter the password to unlock it.",
            }
        try:
            res = reader.decrypt(pwd)
        except Exception:
            res = 0
        if not res:
            return {
                "ok": False,
                "needs_password": True,
                "wrong_password": True,
                "error": "Incorrect PDF password. Try again.",
            }

    try:
        total_pages = len(reader.pages)
    except Exception:
        return {"ok": False, "error": "Could not read pages from this PDF."}

    if total_pages <= 0:
        return {"ok": False, "error": "This PDF has no pages."}

    # Determine requested page range (1-indexed, inclusive)
    has_explicit_range = page_start is not None or page_end is not None
    if not has_explicit_range and total_pages > max_pages:
        suggested_start = max(1, total_pages - max_pages + 1)
        return {
            "ok": False,
            "needs_page_range": True,
            "total_pages": total_pages,
            "max_pages": max_pages,
            "suggested_start": suggested_start,
            "suggested_end": total_pages,
            "is_encrypted_originally": was_encrypted,
            "error": f"This PDF has {total_pages} pages. Pick up to {max_pages} pages to scan.",
        }

    s_page = max(1, min(total_pages, int(page_start or 1)))
    e_page = max(s_page, min(total_pages, int(page_end or total_pages)))
    if (e_page - s_page + 1) > max_pages:
        return {
            "ok": False,
            "needs_page_range": True,
            "total_pages": total_pages,
            "max_pages": max_pages,
            "suggested_start": s_page,
            "suggested_end": min(total_pages, s_page + max_pages - 1),
            "is_encrypted_originally": was_encrypted,
            "error": f"Select at most {max_pages} pages at a time.",
        }

    # Lightweight text-layer probe on up to 3 selected pages
    sample_chars = 0
    for idx in range(s_page - 1, min(e_page, s_page - 1 + 3)):
        try:
            txt = reader.pages[idx].extract_text() or ""
            sample_chars += len(txt.strip())
        except Exception:
            pass
    is_scanned = sample_chars < 40

    # Rebuild an unlocked (and optionally sliced) PDF in memory
    out_bytes = raw_bytes
    if was_encrypted or s_page > 1 or e_page < total_pages:
        try:
            writer = PdfWriter()
            for idx in range(s_page - 1, e_page):
                writer.add_page(reader.pages[idx])
            buf = io.BytesIO()
            writer.write(buf)
            out_bytes = buf.getvalue()
        except Exception:
            return {"ok": False, "error": "Failed to prepare PDF pages for scanning."}

    return {
        "ok": True,
        "pdf_bytes": out_bytes,
        "total_pages": total_pages,
        "selected_start": s_page,
        "selected_end": e_page,
        "selected_count": e_page - s_page + 1,
        "is_encrypted_originally": was_encrypted,
        "is_scanned": is_scanned,
    }
