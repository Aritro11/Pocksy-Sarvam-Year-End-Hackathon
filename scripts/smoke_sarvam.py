"""Quick CLI smoke test for all 6 Sarvam AI products integrated in Pocksy.

Never prints SARVAM_API_KEY. Reads from .env.local automatically.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env.local")
load_dotenv(ROOT_DIR / ".env")

from app.sarvam_client import (  # noqa: E402
    chat_with_tools_105b,
    classify_merchant_category_prism,
    extract_payment_receipt,
    synthesize_speech_bulbul,
    translate_text_api,
)
from app.services import ASK_TOOLS, parse_text_entries_with_105b  # noqa: E402


async def main() -> None:
    print("1) Sarvam 105B extraction (uniform English from Hinglish)...")
    items = await parse_text_entries_with_105b("Aaj auto ko 60, chai 20 diya", fallback_date_iso="2026-12-26", display_lang="en-IN")
    print("   ->", items)

    print("2) Sarvam 105B V2 tool calling check...")
    tc = await chat_with_tools_105b(
        [
            {"role": "system", "content": "Call get_safe_today_breakdown before answering."},
            {"role": "user", "content": "How much is Safe today?"},
        ],
        tools=ASK_TOOLS,
        tool_choice="auto",
    )
    if tc.get("ok"):
        msg = (((tc.get("data") or {}).get("choices") or [{}])[0].get("message")) or {}
        print("   -> tool_calls:", bool(msg.get("tool_calls")), "elapsed:", tc.get("elapsed_sec"))
    else:
        print("   -> FAILED:", tc.get("error"))

    print("3) Mayura (en-IN -> hi-IN)...")
    hi = await translate_text_api("Safe today is ₹280 left.", target_language_code="hi-IN", source_language_code="en-IN")
    print("   ->", hi.get("ok"), hi.get("model"), hi.get("translated_text") or hi.get("error"))

    print("4) Sarvam Translate (en-IN -> ur-IN)...")
    ur = await translate_text_api("Safe today is ₹280 left.", target_language_code="ur-IN", source_language_code="en-IN")
    print("   ->", ur.get("ok"), ur.get("model"), ur.get("translated_text") or ur.get("error"))

    print("5) Mayura (en-IN -> od-IN)...")
    od = await translate_text_api("Safe today is ₹280 left.", target_language_code="od-IN", source_language_code="en-IN")
    print("   ->", od.get("ok"), od.get("model"), od.get("translated_text") or od.get("error"))

    print("6) Bulbul v4-flash TTS (en-IN + hi-IN)...")
    tts_en = await synthesize_speech_bulbul("Safe to spend today is 280 rupees.", language_code="en-IN")
    tts_hi = await synthesize_speech_bulbul("आज सुरक्षित खर्च 280 रुपये है।", language_code="hi-IN")
    print("   -> en:", tts_en.get("ok"), "b64_len:", len(tts_en.get("audio_base64") or ""), tts_en.get("error") or "")
    print("   -> hi:", tts_hi.get("ok"), "b64_len:", len(tts_hi.get("audio_base64") or ""), tts_hi.get("error") or "")

    print("7) Sarvam Prism (/v2/systemone merchant triage)...")
    pr = await classify_merchant_category_prism("Swiggy late order", "food delivery")
    print("   ->", pr)

    sample = ROOT_DIR / "app" / "static" / "sample-receipt.png"
    if sample.is_file():
        print("8) Document AI on synthetic sample-receipt.png...")
        doc = await extract_payment_receipt(sample.read_bytes(), "sample-receipt.png", "image/png")
        print("   -> ok:", doc.get("ok"), "elapsed:", doc.get("elapsed_sec"), "confs:", doc.get("confidences"))
        if doc.get("ok"):
            print("   -> result:", (doc.get("data") or {}).get("result"))
        else:
            print("   -> error:", doc.get("error"))


if __name__ == "__main__":
    asyncio.run(main())
