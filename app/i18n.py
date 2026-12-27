"""Multilingual registry (11 languages), core static UI strings, and translation routing.

Covers: English, Hindi, Bengali, Marathi, Tamil, Telugu, Odia, Kannada, Malayalam, Urdu, Punjabi.
Routing notes (verified against docs.sarvam.ai):
- mayura:v1 supports 10 Indic + English (no ur-IN), max 1,000 chars, colloquial/code-mixed.
- sarvam-translate:v1 supports all 11 including ur-IN and od-IN, max 2,000 chars.
- bulbul:v4-flash supports 10 Indic + English (od-IN for Odia; NO ur-IN TTS support).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import sqlite3
from typing import Any


@dataclass(frozen=True)
class LangSpec:
    code: str
    name: str
    native: str
    rtl: bool
    mayura_supported: bool
    bulbul_supported: bool
    saaras_code: str
    bulbul_speaker: str


SUPPORTED_LANGUAGES: dict[str, LangSpec] = {
    "en-IN": LangSpec("en-IN", "English", "English", False, True, True, "en-IN", "simran_en_customer"),
    "hi-IN": LangSpec("hi-IN", "Hindi", "हिन्दी", False, True, True, "hi-IN", "kavya_hi_conversational"),
    "bn-IN": LangSpec("bn-IN", "Bengali", "বাংলা", False, True, True, "bn-IN", "shubh_enhi_ads"),
    "mr-IN": LangSpec("mr-IN", "Marathi", "मराठी", False, True, True, "mr-IN", "shubh_enhi_ads"),
    "ta-IN": LangSpec("ta-IN", "Tamil", "தமிழ்", False, True, True, "ta-IN", "shubh_enhi_ads"),
    "te-IN": LangSpec("te-IN", "Telugu", "తెలుగు", False, True, True, "te-IN", "shubh_enhi_ads"),
    "od-IN": LangSpec("od-IN", "Odia", "ଓଡ଼ିଆ", False, True, True, "od-IN", "shubh_enhi_ads"),
    "kn-IN": LangSpec("kn-IN", "Kannada", "ಕನ್ನಡ", False, True, True, "kn-IN", "shubh_enhi_ads"),
    "ml-IN": LangSpec("ml-IN", "Malayalam", "മലയാളം", False, True, True, "ml-IN", "shubh_enhi_ads"),
    "ur-IN": LangSpec("ur-IN", "Urdu", "اردو", True, False, False, "ur-IN", ""),
    "pa-IN": LangSpec("pa-IN", "Punjabi", "ਪੰਜਾਬੀ", False, True, True, "pa-IN", "shubh_enhi_ads"),
}

DEFAULT_LANG = "en-IN"


def normalize_lang_code(code: str | None) -> str:
    if code and code in SUPPORTED_LANGUAGES:
        return code
    return DEFAULT_LANG


def get_lang_spec(code: str | None) -> LangSpec:
    return SUPPORTED_LANGUAGES[normalize_lang_code(code)]


def choose_translation_model(source_code: str, target_code: str, text: str) -> str:
    """Use mayura:v1 for colloquial/code-mixed short text when both langs are supported; otherwise sarvam-translate:v1."""
    if len(text) > 950:
        return "sarvam-translate:v1"
    tgt = SUPPORTED_LANGUAGES.get(target_code)
    src = SUPPORTED_LANGUAGES.get(source_code)
    if target_code == "ur-IN" or source_code == "ur-IN":
        return "sarvam-translate:v1"
    if tgt and not tgt.mayura_supported:
        return "sarvam-translate:v1"
    if src and source_code != "auto" and not src.mayura_supported:
        return "sarvam-translate:v1"
    return "mayura:v1"


# Core UI keys rendered across navigation, Home, Capture, Buy?, Review, Ask Pocksy, and Onboarding.
UI_EN: dict[str, str] = {
    "tagline": "Make your money last.",
    "nav_home": "Home",
    "nav_buy": "Buy?",
    "nav_add": "Add",
    "nav_review": "Review",
    "nav_ask": "Ask",
    "safe_today": "You can still spend",
    "over_today": "You are over by",
    "fixed_label": "Fixed",
    "spent_label": "Spent",
    "safe_guide": "Locked each morning.",
    "spending_pool": "Spending pool",
    "set_aside": "Set aside",
    "set_aside_sub": "Excluded from today",
    "bills_reserved": "Bills reserved",
    "savings_kept_separate": "savings separate",
    "needs_review": "Needs review",
    "tx_history": "History",
    "listen_brief": "Listen",
    "brief_urdu_note": "Text brief shown below in Urdu.",
    "check_balances_cta": "Update",
    "add_title": "Add entry",
    "tab_receipt": "Receipt",
    "tab_voice": "Voice",
    "tab_type": "Type",
    "tab_csv": "Statement",
    "tab_inflow": "Inflow",
    "try_sample_receipt": "Try sample receipt",
    "voice_guide": "11 languages or mixed English.",
    "type_guide": "Preview before saving.",
    "confirm_save": "Save entries",
    "cancel": "Cancel",
    "buy_title": "Before you buy",
    "buy_guide": "See how a purchase shifts today and tomorrow.",
    "compare_btn": "Compare",
    "review_title": "Weekly review",
    "tab_balances": "Balances",
    "tab_bills": "Bills & Goal",
    "tab_insights": "Insights",
    "tab_promise": "Promise",
    "tab_worth": "Worth it?",
    "balances_guide": "Check balances weekly to spot missing cash or UPI Lite spends.",
    "ask_title": "Ask Pocksy",
    "ask_guide": "Type or speak in any supported language.",
    "ask_placeholder": "How much did I spend on food this week?",
    "ask_btn": "Ask",
    "demo_profile": "Demo profile",
    "my_data": "My data",
    "undo": "Undo",
    "this_week_promise": "This week's promise",
    "kept": "Kept",
    "partial": "Partial",
    "missed": "Missed",
    "pending_check": "Pending check",
    "pending_invoices": "Pending invoices",
    "recurring_title": "Recurring spends",
    "pacing_title": "Cycle pacing",
}

# Pre-shipped crisp Hindi catalog (zero API latency for Hindi).
UI_HI: dict[str, str] = {
    "tagline": "अपना पैसा आख़िर तक चलाएँ।",
    "nav_home": "होम",
    "nav_buy": "ख़रीदें?",
    "nav_add": "जोड़ें",
    "nav_review": "समीक्षा",
    "nav_ask": "पूछें",
    "safe_today": "आज सुरक्षित खर्च",
    "over_today": "आज अधिक खर्च",
    "fixed_label": "तय",
    "spent_label": "खर्च",
    "safe_guide": "हर सुबह तय · ज़्यादा खर्च कल पर असर डालता है, आज के लक्ष्य पर नहीं।",
    "spending_pool": "खर्च पूल",
    "set_aside": "अलग रखा",
    "set_aside_sub": "आज के सुरक्षित खर्च से बाहर",
    "bills_reserved": "बिल आरक्षित",
    "savings_kept_separate": "बचत अलग रखी",
    "needs_review": "समीक्षा चाहिए",
    "tx_history": "लेन-देन इतिहास",
    "listen_brief": "सुनें (15 से.)",
    "brief_urdu_note": "ऑडियो ब्रीफ़ 10 भारतीय भाषाओं और अंग्रेज़ी में उपलब्ध है; उर्दू में टेक्स्ट नीचे है।",
    "check_balances_cta": "अंतर बंद करने के लिए बैलेंस अपडेट करें",
    "add_title": "जोड़ें",
    "tab_receipt": "रसीद",
    "tab_voice": "आवाज़",
    "tab_type": "लिखें",
    "tab_csv": "स्टेटमेंट",
    "tab_inflow": "आय",
    "try_sample_receipt": "सैंपल रसीद आज़माएँ",
    "voice_guide": "11 भाषाओं में से किसी में या इंग्लिश + स्थानीय भाषा मिलाकर बोलें।",
    "type_guide": "सेव करने से पहले AI आइटम दिखाएगा — कुछ भी चुपचाप लॉग नहीं होगा।",
    "confirm_save": "पुष्टि करें और सेव करें",
    "cancel": "रद्द करें",
    "buy_title": "ख़रीदें?",
    "buy_guide": "शुद्ध गणित · शून्य AI। आज, कल और अलग रखी राशि पर असर दिखाता है।",
    "compare_btn": "तुलना करें",
    "review_title": "समीक्षा",
    "tab_balances": "बैलेंस",
    "tab_bills": "बिल और लक्ष्य",
    "tab_insights": "विश्लेषण",
    "tab_promise": "वादा",
    "tab_worth": "वसूल?",
    "balances_guide": "हफ़्ते में एक बार मौजूदा बैलेंस डालें ताकि छूटे हुए कैश या UPI Lite खर्च दिख सकें।",
    "ask_title": "Pocksy से पूछें",
    "ask_guide": "किसी भी समर्थित भाषा में पूछें। सभी आँकड़े Python टूल्स से आते हैं — कोई AI गणित नहीं।",
    "ask_placeholder": "इस हफ़्ते खाने पर कितना खर्च हुआ?",
    "ask_btn": "पूछें",
    "demo_profile": "डेमो प्रोफ़ाइल",
    "my_data": "मेरा डेटा",
    "undo": "पूर्ववत",
    "this_week_promise": "इस हफ़्ते का वादा",
    "kept": "पूरा",
    "partial": "आंशिक",
    "missed": "छूटा",
    "pending_check": "जाँच बाक़ी",
    "pending_invoices": "लंबित इनवॉइस (आज के खर्च से बाहर)",
    "recurring_title": "बार-बार होने वाले खर्च",
    "pacing_title": "खर्च गति",
}


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def get_cached_translation(conn: sqlite3.Connection, source_lang: str, target_lang: str, text: str) -> str | None:
    h = text_hash(text)
    row = conn.execute(
        "SELECT translated_text FROM translations WHERE source_lang = ? AND target_lang = ? AND src_hash = ?",
        (source_lang, target_lang, h),
    ).fetchone()
    return str(row["translated_text"]) if row else None


def put_cached_translation(
    conn: sqlite3.Connection,
    source_lang: str,
    target_lang: str,
    source_text: str,
    translated_text: str,
    model_used: str,
) -> None:
    conn.execute(
        """
        INSERT INTO translations(source_lang, target_lang, src_hash, source_text, translated_text, model_used)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_lang, target_lang, src_hash)
        DO UPDATE SET translated_text = excluded.translated_text, model_used = excluded.model_used
        """,
        (source_lang, target_lang, text_hash(source_text), source_text, translated_text, model_used),
    )


def get_ui_strings(conn: sqlite3.Connection, lang_code: str | None) -> dict[str, str]:
    """Return UI strings for lang_code using built-in catalogs + SQLite translation cache, falling back to English."""
    code = normalize_lang_code(lang_code)
    result = dict(UI_EN)
    if code == "en-IN":
        return result
    if code == "hi-IN":
        result.update(UI_HI)
        return result
    rows = conn.execute(
        "SELECT src_hash, translated_text FROM translations WHERE source_lang = 'en-IN' AND target_lang = ?",
        (code,),
    ).fetchall()
    by_hash = {str(r["src_hash"]): str(r["translated_text"]) for r in rows}
    for key, en_val in UI_EN.items():
        cached = by_hash.get(text_hash(en_val))
        if cached:
            result[key] = cached
    return result


def build_lang_options_html(selected_code: str) -> str:
    code = normalize_lang_code(selected_code)
    opts = []
    for spec in SUPPORTED_LANGUAGES.values():
        sel = " selected" if spec.code == code else ""
        opts.append(f'<option value="{spec.code}"{sel}>{spec.native}</option>')
    return "".join(opts)


# Code-filled templates for Ask Pocksy (placeholders are filled by Python AFTER template translation,
# so no model ever touches or rewrites a rupee figure or day count).
ASK_TEMPLATES_EN: dict[str, str] = {
    "fallback": "I can answer questions about what you can spend today, a purchase impact, category totals, not-worth-it leaks, recurring spends, and upcoming bills.",
    "safe_today": "You can still spend {remaining} today (fixed {fixed} this morning, {spent} spent). {days} days left until next inflow; tomorrow projects {tomorrow}. Pooled balance {pool}, set aside {set_aside}, unpaid bills {bills}.",
    "simulate_buy": "For {amount}: this is {days_equiv} of spending money. Buy it now and {old_daily} a day becomes {new_daily} over {days} days. Today after buy: {today_after}. Tomorrow after buy: {tomorrow_after}.",
    "simulate_dip_bills": "For {amount}: this is {days_equiv} of spending money. Buy it now and {old_daily} a day becomes {new_daily} over {days} days. It exceeds your spending pool and touches reserved bills.",
    "simulate_dip_aside": "For {amount}: this is {days_equiv} of spending money. Buy it now and {old_daily} a day becomes {new_daily} over {days} days. It exceeds your spending pool and dips into Set aside.",
    "category_empty": "No expenses recorded in the last {days} days.",
    "category_top": "Last {days} days top categories: {summary}.",
    "worth_empty": "Nothing marked not worth it yet.",
    "worth_summary": "{total} marked not worth it across {count} rated spends.",
    "recurring_empty": "No recurring spends detected yet.",
    "recurring_summary": "Recurring spends found: {summary}.",
    "bills_empty": "No unpaid bills reserved before your next inflow.",
    "bills_summary": "Unpaid bills reserved ({total}): {summary}.",
    "invalid_amount": "Could not read a valid rupee amount for that simulation.",
}

ASK_TEMPLATES_HI: dict[str, str] = {
    "fallback": "मैं आज के खर्च, किसी ख़रीद का असर, श्रेणी कुल, काम की नहीं लगी चीज़ों, बार-बार होने वाले खर्च और आने वाले बिलों पर जवाब दे सकता हूँ।",
    "safe_today": "आज आप अभी {remaining} खर्च कर सकते हैं (सुबह तय {fixed}, खर्च {spent})। अगली आय तक {days} दिन; कल अनुमानित {tomorrow}। कुल पूल {pool}, अलग रखा {set_aside}, बाकी बिल {bills}।",
    "simulate_buy": "{amount} के लिए: यह {days_equiv} का खर्च है। अभी लेने पर {days} दिनों तक {old_daily} रोज़ बदलकर {new_daily} हो जाएगा। आज बाद में: {today_after}। कल बाद में: {tomorrow_after}।",
    "simulate_dip_bills": "{amount} के लिए: यह {days_equiv} का खर्च है। अभी लेने पर {days} दिनों तक {old_daily} रोज़ बदलकर {new_daily} हो जाएगा। यह खर्च पूल से ज़्यादा है और आरक्षित बिलों को छूता है।",
    "simulate_dip_aside": "{amount} के लिए: यह {days_equiv} का खर्च है। अभी लेने पर {days} दिनों तक {old_daily} रोज़ बदलकर {new_daily} हो जाएगा। यह खर्च पूल से ज़्यादा है और अलग रखे पैसे में से कटेगा।",
    "category_empty": "पिछले {days} दिनों में कोई खर्च दर्ज नहीं है।",
    "category_top": "पिछले {days} दिनों की मुख्य श्रेणियाँ: {summary}।",
    "worth_empty": "अभी तक किसी खर्च को काम का नहीं बताया गया है।",
    "worth_summary": "{count} रेट किए गए खर्चों में {total} काम के नहीं बताए गए।",
    "recurring_empty": "अभी कोई बार-बार होने वाला खर्च नहीं मिला।",
    "recurring_summary": "बार-बार होने वाले खर्च: {summary}।",
    "bills_empty": "अगली आय से पहले कोई बिना चुकाया बिल नहीं है।",
    "bills_summary": "आरक्षित बिना चुकाए बिल ({total}): {summary}।",
    "invalid_amount": "इस तुलना के लिए सही रुपये राशि नहीं मिली।",
}


def get_ask_template(conn: sqlite3.Connection, key: str, lang_code: str | None) -> str:
    """Return a verified template string with intact {placeholders} (never translates filled numbers)."""
    import re as _re

    norm = normalize_lang_code(lang_code)
    en_tpl = ASK_TEMPLATES_EN.get(key, ASK_TEMPLATES_EN["fallback"])
    if norm == "en-IN":
        return en_tpl
    if norm == "hi-IN":
        return ASK_TEMPLATES_HI.get(key, en_tpl)
    cached = get_cached_translation(conn, "en-IN", norm, en_tpl)
    if cached:
        req = set(_re.findall(r"\{[a-z_]+\}", en_tpl))
        got = set(_re.findall(r"\{[a-z_]+\}", cached))
        if req == got:
            return cached
    return en_tpl


def fill_ask_template(conn: sqlite3.Connection, key: str, lang_code: str | None, **values: object) -> str:
    tpl = get_ask_template(conn, key, lang_code)
    try:
        return tpl.format(**values)
    except (KeyError, ValueError):
        return ASK_TEMPLATES_EN.get(key, ASK_TEMPLATES_EN["fallback"]).format(**values)
