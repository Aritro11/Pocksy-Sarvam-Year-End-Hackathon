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
        "Plan": "योजना",
        "Speak": "बोलें",
        "Review": "समीक्षा",
        "Add": "जोड़ें",
        "Set aside": "बचाएँ",
        "Bills": "बिल",
        "Balances": "शेष राशि",
        "Dues": "बकाया",
        "Even pace": "समान गति",
        "Recurring": "आवर्ती",
        "Type": "टाइप",
        "Today": "आज",
        "See all": "सभी देखें",
        "Demo": "डेमो",
        "Receipt": "रसीद",
        "Income": "आय",
        "Buy?": "खरीदें?",
        "Transactions": "लेनदेन",
        "Insights": "अंतर्दृष्टि",
        "Goals": "लक्ष्य",
        "Promises": "वादे",
    },
    "ur-IN": {
        "Pip": "پِپ",
        "Ask Pip": "پِپ سے پوچھیں",
        "Ask Pip or log a spend": "پِپ سے پوچھیں یا خرچ درج کریں",
        "Needs check": "جانچ باقی",
        "Play answer": "جواب سنیں",
        "Home": "گھر",
        "Plan": "منصوبہ",
        "Speak": "بولیں",
        "Review": "جائزہ",
        "Add": "شامل کریں",
        "Set aside": "الگ رکھیں",
        "Bills": "بلز",
        "Balances": "بیلنس",
        "Dues": "بقایا",
        "Even pace": "یکساں رفتار",
        "Recurring": "بار بار",
        "Type": "ٹائپ",
        "Today": "آج",
        "See all": "سب دیکھیں",
        "Demo": "ڈیمو",
        "Receipt": "رسید",
        "Income": "آمدنی",
        "Buy?": "خریدیں؟",
        "Transactions": "معاملات",
        "Insights": "بصیرتیں",
        "Goals": "اہداف",
        "Promises": "وعدے",
        "Save balances": "بیلنس محفوظ کریں",
        "Send": "بھیجیں",
        "Open menu": "مینو کھولیں",
    },
    "bn-IN": {
        "Pip": "পিপ",
        "Ask Pip": "পিপকে জিজ্ঞাসা করুন",
        "Needs check": "যাচাই বাকি",
        "Play answer": "উত্তর শুনুন",
        "Home": "হোম",
        "Plan": "পরিকল্পনা",
        "Speak": "বলুন",
        "Review": "পর্যালোচনা",
        "Set aside": "আলাদা রাখুন",
        "Bills": "বিল",
        "Balances": "ব্যালেন্স",
        "Dues": "বাকি",
        "Even pace": "সমান গতি",
        "Recurring": "নিয়মিত",
        "Type": "টাইপ",
        "Today": "আজ",
        "See all": "সব দেখুন",
        "Demo": "ডেমো",
        "Receipt": "রসিদ",
        "Income": "আয়",
        "Buy?": "কিনবেন?",
        "Transactions": "লেনদেন",
        "Insights": "বিশ্লেষণ",
    },
    "mr-IN": {
        "Pip": "पीप",
        "Home": "होम",
        "Plan": "योजना",
        "Speak": "बोला",
        "Review": "आढावा",
        "Set aside": "बाजूला ठेवा",
        "Bills": "बिले",
        "Balances": "शिल्लक",
        "Dues": "येणे-देणे",
        "Even pace": "समान वेग",
        "Recurring": "नियमित",
        "Type": "टाइप",
        "Today": "आज",
        "See all": "सर्व पहा",
        "Demo": "डेमो",
        "Transactions": "व्यवहार",
        "Insights": "माहिती",
    },
    "ta-IN": {
        "Pip": "பிப்",
        "Home": "முகப்பு",
        "Plan": "திட்டம்",
        "Speak": "பேசவும்",
        "Review": "ஆய்வு",
        "Set aside": "ஒதுக்குக",
        "Bills": "கட்டணம்",
        "Balances": "இருப்பு",
        "Dues": "பாக்கி",
        "Even pace": "சீரான வேகம்",
        "Recurring": "தொடர்",
        "Type": "தட்டச்சு",
        "Today": "இன்று",
        "See all": "அனைத்தும்",
        "Demo": "டெமோ",
        "Receipt": "ரசீது",
        "Income": "வருவாய்",
        "Buy?": "வாங்க?",
        "Transactions": "பதிவுகள்",
        "Insights": "தகவல்",
    },
    "te-IN": {
        "Pip": "పిప్",
        "Home": "హోమ్",
        "Plan": "ప్రణాళిక",
        "Speak": "మాట్లాడు",
        "Review": "సమీక్ష",
        "Set aside": "పక్కన పెట్టు",
        "Bills": "బిల్లులు",
        "Balances": "బ్యాలెన్స్",
        "Dues": "బకాయిలు",
        "Even pace": "సమాన వేగం",
        "Recurring": "పునరావృత",
        "Type": "టైప్",
        "Today": "ఈరోజు",
        "See all": "అన్నీ చూడు",
        "Demo": "డెమో",
        "Transactions": "లావాదేవీలు",
        "Insights": "విశ్లేషణ",
    },
    "od-IN": {
        "Pip": "ପିପ୍",
        "Home": "ହୋମ୍",
        "Plan": "ଯୋଜନା",
        "Speak": "କୁହନ୍ତୁ",
        "Review": "ସମୀକ୍ଷା",
        "Set aside": "ରଖନ୍ତୁ",
        "Bills": "ବିଲ୍",
        "Balances": "ବ୍ୟାଲେନ୍ସ",
        "Dues": "ବାକି",
        "Even pace": "ସମାନ ଗତି",
        "Recurring": "ନିୟମିତ",
        "Type": "ଟାଇପ୍",
        "Today": "ଆଜି",
        "See all": "ସବୁ ଦେଖନ୍ତୁ",
        "Demo": "ଡେମୋ",
        "Transactions": "କାରବାର",
        "Insights": "ବିଶ୍ଳେଷଣ",
    },
    "kn-IN": {
        "Pip": "ಪಿಪ್",
        "Home": "ಹೋಮ್",
        "Plan": "ಯೋಜನೆ",
        "Speak": "ಮಾತನಾಡಿ",
        "Review": "ವಿಮರ್ಶೆ",
        "Set aside": "ಬದಿಗಿಡಿ",
        "Bills": "ಬಿಲ್ಲುಗಳು",
        "Balances": "ಬ್ಯಾಲೆನ್ಸ್",
        "Dues": "ಬಾಕಿ",
        "Even pace": "ಸಮಾನ ವೇಗ",
        "Recurring": "ನಿಯಮିତ",
        "Type": "ಟೈಪ್",
        "Today": "ಇಂದು",
        "See all": "ಎಲ್ಲ ನೋಡಿ",
        "Demo": "ಡೆಮೊ",
        "Transactions": "ವ್ಯವಹಾರ",
        "Insights": "ಒಳನೋಟ",
    },
    "ml-IN": {
        "Pip": "പിപ്",
        "Home": "ഹോം",
        "Plan": "പ്ലാൻ",
        "Speak": "പറയൂ",
        "Review": "അവലോകനം",
        "Set aside": "മാറ്റിവയ്ക്കൂ",
        "Bills": "ബില്ലുകൾ",
        "Balances": "ബാലൻസ്",
        "Dues": "ബാക്കി",
        "Even pace": "സമാന വേഗം",
        "Recurring": "പതിവ്",
        "Type": "ടൈപ്പ്",
        "Income": "വരുമാനം",
        "Buy?": "വാങ്ങണോ",
        "Today": "ഇന്ന്",
        "See all": "എല്ലാം",
        "Demo": "ഡെമോ",
        "Transactions": "ഇടപാട്",
        "Insights": "അറിവ്",
    },
    "pa-IN": {
        "Pip": "ਪਿਪ",
        "Home": "ਹੋਮ",
        "Plan": "ਯੋਜਨਾ",
        "Speak": "ਬੋਲੋ",
        "Review": "ਸਮੀਖਿਆ",
        "Set aside": "ਵੱਖ ਰੱਖੋ",
        "Bills": "ਬਿੱਲ",
        "Balances": "ਬੈਲੈਂਸ",
        "Dues": "ਬਕਾਇਆ",
        "Even pace": "ਇੱਕੋ ਗਤੀ",
        "Recurring": "ਨਿਯਮਤ",
        "Type": "ਟਾਈਪ",
        "Today": "ਅੱਜ",
        "See all": "ਸਭ ਵੇਖੋ",
        "Demo": "ਡੈਮੋ",
        "Transactions": "ਲੈਣ-ਦੇਣ",
        "Insights": "ਵੇਰਵੇ",
    },
}

# Post-translation literal-mistake fixes inside longer translated sentences.
_TERM_SUBSTITUTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "hi-IN": (
        ("पाइप", "पीप"),
        ("नाटक का उत्तर", "जवाब सुनें"),
        ("नाटक", "प्ले"),
        ("व्यतीत", "खर्च"),
        ("तेज़ गति", "समान गति"),
        ("नोट (", "बिल ("),
    ),
    "bn-IN": (
        ("পাইপ", "পিপ"),
        ("নাটক", "প্লে"),
        ("আজকাল", "আজ"),
    ),
    "ur-IN": (
        ("ماحول کو محفوظ کریں", "الگ رکھیں"),
        ("دوبارہ خرچ کریں", "بار بار"),
        ("جاँच باقی", "جانچ باقی"),
    ),
    "ta-IN": (
        ("பைதான்", "பிப்"),
        ("முகப்பு பக்கம்", "முகப்பு"),
        ("11 நாட்கள் உள்ள", "11 நாட்கள் உள்ளன"),
    ),
    "ml-IN": (
        ("പിച്ചവ", "പിപ്"),
        ("ആസ്ഥാനം", "ഹോം"),
        ("വാടക", "ബാക്കി"),
    ),
    "te-IN": (
        ("స్వదేశం", "హోమ్"),
        ("టైప్ చేసే వ్యక్తి", "టైప్"),
    ),
    "od-IN": (
        ("ପଇଁତିଶ", "ପିପ୍"),
        ("ବିତାହୋଇଥିବା", "ଖର୍ଚ୍ଚ"),
        ("ଛାଡ଼ିଦେଇ", "ରଖନ୍ତୁ"),
    ),
    "pa-IN": (
        ("ਵਿਅਰਥ", "ਖਰਚ"),
        ("ਪਾਈਪ", "ਪਿਪ"),
    ),
    "kn-IN": (
        ("ಪೈಪ್", "ಪಿಪ್"),
        ("నుండి", "ನಿಂದ"),
        ("ಋಣಭಾರ", "ಬ್ಯಾಲೆನ್ಸ್"),
    ),
}

_DAYS_LEFT_RE = re.compile(r"^(\d+)\s+days?\s+left$", re.IGNORECASE)
_AMT_SPENT_RE = re.compile(r"^(₹[\d,]+(?:\.\d+)?)\s+spent(?:\s*\((?:showing\s+)?(\d+)\s+of\s+(\d+)\))?$", re.IGNORECASE)
_SET_ASIDE_Q_RE = re.compile(r"^Set aside\s+(₹[\d,]+(?:\.\d+)?)\?$", re.IGNORECASE)
_ITEMS_CHECK_RE = re.compile(r"^(\d+)\s+items?\s+need\s+a\s+quick\s+check$", re.IGNORECASE)
_CHECKINS_RE = re.compile(r"^(\d+)\s+check-ins?\s+since\s+(.+)$", re.IGNORECASE)
_RUPEE_RUN_RE = re.compile(r"(₹[\d,]+(?:\.\d+)?)")

_DYNA_TPL: dict[str, dict[str, str]] = {
    "hi-IN": {"days": "{n} दिन शेष", "spent": "{a} खर्च", "spent_of": "{a} खर्च ({x}/{y})", "aside_q": "{a} बचाएँ?", "check": "{n} आइटम जाँच बाक़ी", "ci": "{d} से {n} चेक-इन"},
    "ur-IN": {"days": "{n} دن باقی", "spent": "{a} خرچ", "spent_of": "{a} خرچ ({x}/{y})", "aside_q": "{a} الگ رکھیں؟", "check": "{n} آئٹم کی جانچ باقی", "ci": "{d} سے {n} چیک ان"},
    "bn-IN": {"days": "{n} দিন বাকি", "spent": "{a} খরচ", "spent_of": "{a} খরচ ({x}/{y})", "aside_q": "{a} আলাদা রাখুন?", "check": "{n}টি আইটেম যাচাই বাকি", "ci": "{d} থেকে {n} চেক-ইন"},
    "mr-IN": {"days": "{n} दिवस शिल्लक", "spent": "{a} खर्च", "spent_of": "{a} खर्च ({x}/{y})", "aside_q": "{a} बाजूला ठेवा?", "check": "{n} नोंदी तपासणी बाकी", "ci": "{d} पासून {n} चेक-इन"},
    "ta-IN": {"days": "{n} நாட்கள் உள்ளன", "spent": "{a} செலவு", "spent_of": "{a} செலவு ({x}/{y})", "aside_q": "{a} ஒதுக்க?", "check": "{n} பதிவுகள் சரிபார்க்க", "ci": "{d} முதல் {n} சரிபார்ப்பு"},
    "te-IN": {"days": "{n} రోజులు మిగిలి", "spent": "{a} ఖర్చు", "spent_of": "{a} ఖర్చు ({x}/{y})", "aside_q": "{a} పక్కన పెట్టాలా?", "check": "{n} అంశాలు తనిఖీ", "ci": "{d} నుండి {n} చెక్-ఇన్"},
    "od-IN": {"days": "{n} ଦିନ ବାକି", "spent": "{a} ଖର୍ଚ୍ଚ", "spent_of": "{a} ଖର୍ଚ୍ଚ ({x}/{y})", "aside_q": "{a} ରଖିବେ?", "check": "{n} ଆଇଟମ୍ ଯାଞ୍ଚ ବାକି", "ci": "{d} ରୁ {n} ଚେକ୍-ଇନ୍"},
    "kn-IN": {"days": "{n} ದಿನ ಬಾಕಿ", "spent": "{a} ಖರ್ಚು", "spent_of": "{a} ಖರ್ಚು ({x}/{y})", "aside_q": "{a} ಬದಿಗಿಡಲಾ?", "check": "{n} ಐಟಂ ಪರಿಶೀಲನೆ", "ci": "{d} ನಿಂದ {n} ಚೆಕ್-ಇನ್"},
    "ml-IN": {"days": "{n} ദിവസം ബാക്കി", "spent": "{a} ചെലവ്", "spent_of": "{a} ചെലവ് ({x}/{y})", "aside_q": "{a} മാറ്റിവയ്ക്കണോ?", "check": "{n} ഇനങ്ങൾ പരിശോധിക്കണം", "ci": "{d} മുതൽ {n} ചെക്ക്-ഇൻ"},
    "pa-IN": {"days": "{n} ਦਿਨ ਬਾਕੀ", "spent": "{a} ਖਰਚ", "spent_of": "{a} ਖਰਚ ({x}/{y})", "aside_q": "{a} ਵੱਖ ਰੱਖੀਏ?", "check": "{n} ਆਈਟਮਾਂ ਦੀ ਜਾਂਚ ਬਾਕੀ", "ci": "{d} ਤੋਂ {n} ਚੈੱਕ-ਇਨ"},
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
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()) :]
    glossary = BRAND_TERM_GLOSSARY.get(lang_code)
    if glossary and stripped in glossary:
        return f"{lead}{glossary[stripped]}{trail}"
    tpl = _DYNA_TPL.get(lang_code)
    if tpl:
        m = _DAYS_LEFT_RE.match(stripped)
        if m:
            return f"{lead}{tpl['days'].format(n=m.group(1))}{trail}"
        m = _AMT_SPENT_RE.match(stripped)
        if m:
            if m.group(2) and m.group(3):
                return f"{lead}{tpl['spent_of'].format(a=m.group(1), x=m.group(2), y=m.group(3))}{trail}"
            return f"{lead}{tpl['spent'].format(a=m.group(1))}{trail}"
        m = _SET_ASIDE_Q_RE.match(stripped)
        if m:
            return f"{lead}{tpl['aside_q'].format(a=m.group(1))}{trail}"
        m = _ITEMS_CHECK_RE.match(stripped)
        if m:
            return f"{lead}{tpl['check'].format(n=m.group(1))}{trail}"
        m = _CHECKINS_RE.match(stripped)
        if m:
            return f"{lead}{tpl['ci'].format(n=m.group(1), d=m.group(2))}{trail}"
    if not _should_translate(stripped):
        return _apply_term_fixes(text, lang_code)
    h = text_hash(stripped)
    cached = cache.get(h)
    if cached:
        fixed = _apply_term_fixes(cached, lang_code)
        # Numeric integrity guard: never let MT alter or drop digits present in source (P2-11).
        src_nums = re.findall(r"\d+", stripped)
        if src_nums and any(n not in fixed for n in src_nums):
            return text
        return f"{lead}{fixed}{trail}"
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
        replaced = _replace_with_cache(data, self.lang_code, self.cache, self.misses, self.seen_misses)
        if self.lang_code == "ur-IN" and "₹" in replaced:
            replaced = _RUPEE_RUN_RE.sub(r'<span class="bidi-ltr">\1</span>', replaced)
        self.out.append(replaced)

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
