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
    "nav_ask": "Pip",
    "safe_today": "You can still spend",
    "over_today": "You are over by",
    "fixed_label": "Fixed",
    "spent_label": "Spent",
    "safe_guide": "Set each morning.",
    "spending_pool": "Spending balance",
    "set_aside": "Set aside",
    "set_aside_sub": "Kept separate",
    "bills_reserved": "Upcoming bills",
    "savings_kept_separate": "in savings",
    "needs_review": "Needs check",
    "tx_history": "History",
    "listen_brief": "Listen",
    "brief_urdu_note": "Text brief shown below in Urdu.",
    "check_balances_cta": "Update",
    "add_title": "Add",
    "tab_receipt": "Receipt",
    "tab_voice": "Voice",
    "tab_type": "Type",
    "tab_csv": "Statement",
    "tab_inflow": "Income",
    "try_sample_receipt": "Try demo receipt",
    "voice_guide": "Speak in 11 languages or mixed English.",
    "type_guide": "Check before saving.",
    "confirm_save": "Save entries",
    "cancel": "Cancel",
    "buy_title": "Before you buy",
    "buy_guide": "See how this changes today and tomorrow.",
    "compare_btn": "Compare",
    "review_title": "Review",
    "tab_balances": "Balances",
    "tab_bills": "Goals & Bills",
    "tab_insights": "Insights",
    "tab_promise": "Promise",
    "tab_worth": "Worth it?",
    "balances_guide": "Update weekly to catch missing cash or UPI Lite spends.",
    "ask_title": "Pip",
    "ask_guide": "Ask about spending, log items, or plan a buy.",
    "ask_placeholder": "Ask Pip or log a spend",
    "ask_btn": "Send",
    "demo_profile": "Demo profile",
    "my_data": "My data",
    "undo": "Undo",
    "this_week_promise": "This week's promise",
    "kept": "Kept",
    "partial": "Partial",
    "missed": "Missed",
    "pending_check": "Check balance",
    "pending_invoices": "Pending invoices",
    "recurring_title": "Repeats",
    "pacing_title": "Spending pace",
    "onb_headline": "A smarter way of managing your finance pockets.",
    "onb_audience": "Built for every income and saving style.",
    "onb_try_demo": "Try Live Demo",
    "onb_start_fresh": "Start fresh",
    "onb_back": "Back",
    "onb_continue": "Continue",
    "onb_create_ledger": "Start",
    "onb_step1_title": "About you",
    "onb_step1_sub": "Saved to this browser session. Don't clear cookies.",
    "onb_name_label": "Name",
    "onb_income_label": "Income type",
    "onb_income_note": "Sets your daily math.",
    "onb_step2_title": "Your goal",
    "onb_step2_sub": "Pick how you want to save.",
    "onb_focus_label": "Main focus",
    "onb_resolution_label": "Your goal in one line",
    "onb_step3_title": "Starting numbers",
    "onb_step3_sub": "Sets today's budget.",
    "onb_balance_label": "Current spending balance (₹)",
    "onb_next_inflow_label": "Next income date",
    "onb_optional_goal": "Add a savings target (optional)",
    "onb_step_of": "Step {cur} of {total}",
    "onb_cashflow_q": "How does money come in?",
    "onb_cashflow_note": "Sets your daily math.",
    "onb_cf_fixed_t": "Fixed / Regular",
    "onb_cf_fixed_d": "Salary, pension, or set allowance",
    "onb_cf_irreg_t": "Irregular",
    "onb_cf_irreg_d": "Freelance, gigs, or uneven timing",
    "onb_cf_mixed_t": "Mixed",
    "onb_cf_mixed_d": "Base amount plus extra income",
    "onb_style_q": "How do you want to save?",
    "onb_style_sf_t": "Save first",
    "onb_style_sf_d": "Set savings aside first, spend the rest",
    "onb_style_cap_t": "Spending limit",
    "onb_style_cap_d": "Set a total limit (bills + spends) and stay under it",
    "onb_focus_small": "Small daily spends",
    "onb_focus_short": "Running short early",
    "onb_focus_impulse": "Impulse buys",
    "onb_focus_missing": "Missing cash and UPI",
    "onb_cadence_label": "How often?",
    "onb_runway_label": "Days to make this last",
    "onb_runway_note": "No payday needed.",
    "onb_floor_label": "Base amount per cycle (₹, optional)",
    "onb_cap_label": "Total limit (₹, incl. bills)",
    "onb_buffer_label": "Extra cushion %",
    "onb_sf_target_label": "Save each cycle (₹)",
    "onb_sf_pct_label": "Or % of new income",
    "onb_cad_monthly": "Monthly (30d)",
    "onb_cad_biweekly": "Every 2 weeks (14d)",
    "onb_cad_weekly": "Weekly (7d)",
}

# Pre-shipped crisp Hindi catalog (zero API latency for Hindi).
UI_HI: dict[str, str] = {
    "tagline": "अपना पैसा आख़िर तक चलाएँ।",
    "nav_home": "होम",
    "nav_buy": "ख़रीदें?",
    "nav_add": "जोड़ें",
    "nav_review": "समीक्षा",
    "nav_ask": "पिप",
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
    "ask_title": "पिप",
    "ask_guide": "आपका बचत और खर्च कोच। अनुमतियाँ पिप कंट्रोल में नियंत्रित हैं।",
    "ask_placeholder": "पिप से पूछें या खर्च जोड़ें",
    "ask_btn": "भेजें",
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
    "onb_headline": "अपने पैसों के हर हिस्से को सँभालने का स्मार्ट तरीक़ा।",
    "onb_audience": "हर तरह की आय और हर बचत लक्ष्य के लिए बनाया गया।",
    "onb_try_demo": "लाइव डेमो देखें",
    "onb_start_fresh": "नए सिरे से शुरू करें",
    "onb_back": "वापस",
    "onb_continue": "आगे बढ़ें",
    "onb_create_ledger": "खाता बनाएँ",
    "onb_step1_title": "आपकी प्रोफ़ाइल",
    "onb_step1_sub": "यह डेटा सर्वर पर इस ब्राउज़र कुकी से जुड़ा है। कुकी साफ़ करने से पहुँच चली जाएगी।",
    "onb_name_label": "नाम",
    "onb_income_label": "आय का प्रकार",
    "onb_income_note": "केवल शब्दावली बदलती है — सभी विकल्प एक ही रोज़ाना औसत गणना का उपयोग करते हैं।",
    "onb_step2_title": "आपका लक्ष्य",
    "onb_step2_sub": "चुनें कि आप किस पर नज़र रखना चाहते हैं।",
    "onb_focus_label": "मुख्य ध्यान",
    "onb_resolution_label": "एक पंक्ति का संकल्प",
    "onb_step3_title": "शुरुआती आँकड़े",
    "onb_step3_sub": "आपके रोज़ के बजट की गणना के लिए।",
    "onb_balance_label": "खर्च बैलेंस (₹)",
    "onb_next_inflow_label": "अगली आय की तारीख़",
    "onb_optional_goal": "वैकल्पिक बचत लक्ष्य",
    "onb_step_of": "चरण {cur} / {total}",
    "onb_cashflow_q": "पैसा कैसे आता है?",
    "onb_cashflow_note": "यह आज के सुरक्षित खर्च की असली गणना बदलता है।",
    "onb_cf_fixed_t": "तय / आवधिक",
    "onb_cf_fixed_d": "सैलरी, पेंशन, या तय मासिक / साप्ताहिक भत्ता",
    "onb_cf_irreg_t": "अनियमित",
    "onb_cf_irreg_d": "फ़्रीलांस, गिग्स या अनिश्चित समय (रनवे मोड)",
    "onb_cf_mixed_t": "मिश्रित",
    "onb_cf_mixed_d": "तय आधार आय और ऊपर से अतिरिक्त आय",
    "onb_style_q": "आप बचत कैसे करना चाहते हैं?",
    "onb_style_sf_t": "पहले बचत करें",
    "onb_style_sf_d": "बचत पहले अलग रखें और बाक़ी ही खर्च करें",
    "onb_style_cap_t": "खर्च सीमा (कैप)",
    "onb_style_cap_d": "बिल + नियमित खर्च + बफ़र मिलाकर कुल सीमा तय करें",
    "onb_focus_small": "छोटे रोज़मर्रा के खर्च",
    "onb_focus_short": "महीने के अंत में कमी",
    "onb_focus_impulse": "अचानक ख़रीदारी",
    "onb_focus_missing": "कैश और UPI का छूट जाना",
    "onb_cadence_label": "कितनी बार?",
    "onb_runway_label": "कितने दिन चलाना है?",
    "onb_runway_note": "सैलरी की तारीख़ ज़रूरी नहीं।",
    "onb_floor_label": "पक्की आधार आय (₹, वैकल्पिक)",
    "onb_cap_label": "कुल खर्च सीमा (₹, बिल सहित)",
    "onb_buffer_label": "अतिरिक्त बफ़र %",
    "onb_sf_target_label": "हर बार बचत लक्ष्य (₹)",
    "onb_sf_pct_label": "या नई आय का %",
    "onb_cad_monthly": "मासिक (30 दिन)",
    "onb_cad_biweekly": "हर 2 हफ़्ते (14 दिन)",
    "onb_cad_weekly": "साप्ताहिक (7 दिन)",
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
        DO NOTHING
        """,
        (source_lang, target_lang, text_hash(source_text), source_text, translated_text, model_used),
    )


def get_ui_strings(conn: sqlite3.Connection, lang_code: str | None) -> dict[str, str]:
    """Return UI strings for lang_code using built-in catalogs + SQLite translation cache, falling back to English."""
    import re as _re

    code = normalize_lang_code(lang_code)
    result = dict(UI_EN)
    if code == "en-IN":
        return result
    rows = conn.execute(
        "SELECT src_hash, translated_text FROM translations WHERE source_lang = 'en-IN' AND target_lang = ?",
        (code,),
    ).fetchall()
    by_hash = {str(r["src_hash"]): str(r["translated_text"]) for r in rows}
    for key, en_val in UI_EN.items():
        cached = by_hash.get(text_hash(en_val))
        if cached:
            req = set(_re.findall(r"\{[a-z_]+\}", en_val))
            if req:
                got = set(_re.findall(r"\{[^}]+\}", cached))
                if got != req:
                    continue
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
    "category_single": "{category} spending in the last {days} days: {total} across {count} entries.",
    "category_single_empty": "No {category} expenses recorded in the last {days} days.",
    "goal_progress": "Goal: {label}. Saved {saved} of {target} ({pct}%){by_date}.",
    "goal_empty": "No savings goal target is set yet. Current Set aside: {saved}.",
    "promise_active": "Current promise: {text}. Progress: {progress}.",
    "promise_empty": "No active weekly promise right now.",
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
    "category_single": "पिछले {days} दिनों में {category} पर खर्च: {count} एंट्री में {total}।",
    "category_single_empty": "पिछले {days} दिनों में {category} का कोई खर्च दर्ज नहीं है।",
    "goal_progress": "लक्ष्य: {label}। {target} में से {saved} बचाया ({pct}%){by_date}।",
    "goal_empty": "अभी कोई बचत लक्ष्य तय नहीं है। अलग रखी राशि: {saved}।",
    "promise_active": "मौजूदा वादा: {text}। प्रगति: {progress}।",
    "promise_empty": "अभी कोई सक्रिय साप्ताहिक वादा नहीं है।",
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
