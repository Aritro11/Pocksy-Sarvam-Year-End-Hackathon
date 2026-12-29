"""Automatic HTML text-node translator backed by the global immutable SQLite cache.

Translates visible static English UI copy across every page and tab when display_lang != 'en-IN'.
Strict safety invariants:
- Never touches <script>, <style>, <pre>, <code>, <textarea>, <svg>, or .lang-select options.
- Never modifies form input values or links.
- Never sends strings containing rupee digits (₹123) to the translation API so numbers stay exact.
- Uses the global SQLite translations table (first-write-wins, shared identically across all users).
"""

from __future__ import annotations

import asyncio
import html
from html.parser import HTMLParser
import os
import re
from typing import Any

from app.db import consume_sarvam_quota, get_conn
from app.i18n import normalize_lang_code, text_hash
from app.services import _warm_string_list

_SKIP_TAGS = {"script", "style", "pre", "code", "textarea", "svg"}
_SKIP_CLASSES = {
    "toast",
    "pip-reply-body",
    "ask-question",
    "ledger-title",
    "worth-title",
    "pip-chat-item",
    "warn-callout",
}
_LANG_ATTR_RE = re.compile(r'<html[^>]*\blang="([a-z]{2}-IN)"', re.IGNORECASE)
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_NON_LATIN_SCRIPT_RE = re.compile(r"[\u0600-\u06FF\u0900-\u0DFF]")
_RUPEE_DIGIT_RE = re.compile(r"₹\s*\d")
_DATE_OR_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{1,2}:\d{2}$")
_SKIP_EXACT = {
    "Pocksy",
    "Pocksy.",
    "UPI",
    "CSV",
    "PDF",
    "JSON",
    "INR",
    "EMI",
    "SBI",
    "HDFC",
    "ICICI",
    "Axis",
    "Kotak",
    "Slice",
    "UTR",
    "OK",
    "USD",
    "Pip",
}

# Exact brand/UI overrides (applied before cache lookup) so key labels stay natural.
BRAND_TERM_GLOSSARY: dict[str, dict[str, str]] = {
    "hi-IN": {
        "Pip": "पीप",
        "Ask Pip": "पीप से पूछें",
        "Ask Pip or log a spend": "पीप से पूछें या खर्च जोड़ें",
        "Needs check": "जाँच बाक़ी",
        "Play answer": "जवाब सुनें",
        "Home": "होम",
        "Add": "जोड़ें",
    },
    "bn-IN": {
        "Pip": "পিপ",
        "Ask Pip": "পিপকে জিজ্ঞাসা করুন",
        "Needs check": "যাচাই বাকি",
        "Play answer": "উত্তর শুনুন",
    },
}

# Post-translation literal-mistake fixes inside longer translated sentences.
_TERM_SUBSTITUTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "hi-IN": (
        ("पाइप", "पीप"),
        ("नाटक का उत्तर", "जवाब सुनें"),
        ("नाटक", "प्ले"),
    ),
    "bn-IN": (
        ("পাইপ", "পিপ"),
        ("নাটক", "প্লে"),
    ),
}


def _should_translate(raw: str) -> bool:
    s = raw.strip()
    if len(s) < 2 or len(s) > 360:
        return False
    if s in _SKIP_EXACT:
        return False
    if not _ASCII_LETTER_RE.search(s):
        return False
    if _NON_LATIN_SCRIPT_RE.search(s):
        return False
    if _RUPEE_DIGIT_RE.search(s):
        return False
    if _DATE_OR_TIME_RE.match(s):
        return False
    if s.startswith(("http://", "https://", "/")):
        return False
    # Skip single-token uppercase abbreviations/codes (e.g. "DEMO", "P")
    if len(s) <= 2 and s.isupper():
        return False
    return True


def _load_lang_cache(conn: Any, lang_code: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT src_hash, translated_text FROM translations WHERE source_lang = 'en-IN' AND target_lang = ?",
        (lang_code,),
    ).fetchall()
    return {str(r["src_hash"]): str(r["translated_text"]) for r in rows}


def _apply_term_fixes(text: str, lang_code: str) -> str:
    rules = _TERM_SUBSTITUTIONS.get(lang_code)
    if not rules:
        return text
    out = text
    for bad, good in rules:
        if bad in out:
            out = out.replace(bad, good)
    return out


def _replace_with_cache(
    text: str,
    lang_code: str,
    cache: dict[str, str],
    misses: list[str],
    seen_misses: set[str],
) -> str:
    stripped = text.strip()
    glossary = BRAND_TERM_GLOSSARY.get(lang_code)
    if glossary and stripped in glossary:
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        return f"{lead}{glossary[stripped]}{trail}"
    if not _should_translate(stripped):
        return _apply_term_fixes(text, lang_code)
    h = text_hash(stripped)
    cached = cache.get(h)
    if cached:
        # Preserve original leading/trailing whitespace verbatim
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        return f"{lead}{_apply_term_fixes(cached, lang_code)}{trail}"
    if h not in seen_misses:
        seen_misses.add(h)
        misses.append(stripped)
    return _apply_term_fixes(text, lang_code)


class _HtmlTextTranslator(HTMLParser):
    def __init__(self, lang_code: str, cache: dict[str, str], misses: list[str], seen_misses: set[str]) -> None:
        super().__init__(convert_charrefs=False)
        self.lang_code = lang_code
        self.cache = cache
        self.misses = misses
        self.seen_misses = seen_misses
        self.out: list[str] = []
        self._skip_depth = 0
        self._skip_stack: list[tuple[str, bool]] = []
        self._in_lang_select = 0
        self._in_body = False

    def handle_decl(self, decl: str) -> None:
        self.out.append(f"<!{decl}>")

    def handle_comment(self, data: str) -> None:
        self.out.append(f"<!--{data}-->")

    def _render_attrs(self, tag: str, attrs: list[tuple[str, str | None]], skip_attr_tr: bool) -> str:
        parts: list[str] = []
        for k, v in attrs:
            if v is None:
                parts.append(f" {k}")
                continue
            val = v
            if not skip_attr_tr and self._in_body and k in {"placeholder", "aria-label", "title"}:
                decoded = html.unescape(val)
                replaced = _replace_with_cache(decoded, self.lang_code, self.cache, self.misses, self.seen_misses)
                if replaced != decoded:
                    val = html.escape(replaced, quote=True)
            else:
                val = html.escape(val, quote=True)
            parts.append(f' {k}="{val}"')
        return "".join(parts)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tl = tag.lower()
        if tl == "body":
            self._in_body = True
        attr_map = dict(attrs)
        cls_tokens = set(str(attr_map.get("class") or "").split())
        is_lang_sel = tl == "select" and "lang-select" in cls_tokens
        no_tr_attr = "data-no-translate" in attr_map or bool(cls_tokens & _SKIP_CLASSES)
        skip_now = self._skip_depth > 0 or self._in_lang_select > 0 or tl in _SKIP_TAGS or is_lang_sel or no_tr_attr
        self.out.append(f"<{tag}{self._render_attrs(tag, attrs, skip_now)}>")
        if tl in _SKIP_TAGS:
            self._skip_depth += 1
        elif no_tr_attr:
            self._skip_depth += 1
            self._skip_stack.append((tl, True))
        if is_lang_sel:
            self._in_lang_select += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tl = tag.lower()
        attr_map = dict(attrs)
        cls_tokens = set(str(attr_map.get("class") or "").split())
        no_tr_attr = "data-no-translate" in attr_map or bool(cls_tokens & _SKIP_CLASSES)
        skip_now = self._skip_depth > 0 or self._in_lang_select > 0 or tl in _SKIP_TAGS or no_tr_attr
        self.out.append(f"<{tag}{self._render_attrs(tag, attrs, skip_now)} />")

    def handle_endtag(self, tag: str) -> None:
        tl = tag.lower()
        if tl in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_stack and self._skip_stack[-1][0] == tl:
            self._skip_stack.pop()
            if self._skip_depth > 0:
                self._skip_depth -= 1
        if tl == "select" and self._in_lang_select > 0:
            self._in_lang_select -= 1
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._in_body or self._skip_depth > 0 or self._in_lang_select > 0:
            self.out.append(data)
            return
        self.out.append(_replace_with_cache(data, self.lang_code, self.cache, self.misses, self.seen_misses))

    def handle_entityref(self, name: str) -> None:
        self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.out.append(f"&#{name};")


def detect_html_lang(html_text: str) -> str:
    m = _LANG_ATTR_RE.search(html_text[:400])
    return normalize_lang_code(m.group(1)) if m else "en-IN"


async def translate_html_document(
    html_text: str,
    lang_code: str,
    *,
    allow_api: bool = True,
    ip_addr: str | None = None,
) -> str:
    """Translate visible static English text nodes using the global SQLite cache."""
    norm = normalize_lang_code(lang_code)
    if norm == "en-IN":
        return html_text

    has_key = allow_api and bool(os.getenv("SARVAM_API_KEY", "").strip())

    # Pass 1: collect misses and apply all cached translations immediately.
    with get_conn() as conn:
        cache = _load_lang_cache(conn, norm)
        misses: list[str] = []
        seen: set[str] = set()
        parser = _HtmlTextTranslator(norm, cache, misses, seen)
        parser.feed(html_text)
        parser.close()
        first_pass = "".join(parser.out)

        if not misses or not has_key:
            return first_pass

        if ip_addr:
            allowed, _ = consume_sarvam_quota(conn, ip_addr, units=1)
            if not allowed:
                return first_pass

        # Cap per-page live API warming to 30 uncached strings and 12s so pages stay responsive.
        try:
            await asyncio.wait_for(
                _warm_string_list(conn, misses[:30], norm, has_key=True),
                timeout=12.0,
            )
        except Exception:  # noqa: BLE001
            pass

        # Pass 2: reload cache and re-apply newly stored translations.
        cache2 = _load_lang_cache(conn, norm)
        misses2: list[str] = []
        seen2: set[str] = set()
        parser2 = _HtmlTextTranslator(norm, cache2, misses2, seen2)
        parser2.feed(html_text)
        parser2.close()
        return "".join(parser2.out)
