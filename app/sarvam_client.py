"""Thin async client for all Sarvam AI APIs used by Pocksy:
1. Document AI (Sarvam Vision) — receipt extract w/ confidence annotations + multi-page PDF statement extract
2. Saaras v4 — STT with auto-detect + translate/codemix modes (22 Indian languages + English)
3. Sarvam 105B — structured extraction, resolution summary, and read-only tool-calling Q&A
4. Mayura / Sarvam Translate — multilingual UI & uniform display-language translation (all 11 languages incl. Urdu)
5. Bulbul v4-flash — natural multilingual Text-to-Speech for spoken 15s briefs (10 Indic + English)
6. Sarvam Prism — fast categorical merchant triage (/v2/systemone); NEVER used in 'Buy?' or arithmetic

API key is read exclusively from the SARVAM_API_KEY environment variable.
Never log keys or raw statement/receipt contents.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx

from app.i18n import choose_translation_model, get_lang_spec

BASE_URL = "https://api.sarvam.ai"

PAYMENT_RECEIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "amount_inr": {
            "type": "string",
            "description": "Exact transaction amount in INR (digits and optional decimals only, no currency symbol).",
        },
        "direction": {
            "type": "string",
            "description": "debit, credit, or unknown",
        },
        "payee_or_sender": {
            "type": "string",
            "description": "Merchant, recipient, or sender display name.",
        },
        "upi_id": {
            "type": "string",
            "description": "UPI VPA handle if visible (e.g. name@bank).",
        },
        "utr_or_ref": {
            "type": "string",
            "description": "12-digit UTR, RRN, or transaction reference ID if visible.",
        },
        "payment_date_time": {
            "type": "string",
            "description": "Date and time shown on the receipt.",
        },
        "status": {
            "type": "string",
            "description": "Payment status: paid, completed, pending, failed, or unknown.",
        },
        "source_account_hint": {
            "type": "string",
            "description": "Bank name and last digits of the debited/credited account or card if visible.",
        },
        "app_name": {
            "type": "string",
            "description": "Payment app name if visible (e.g. GPay, PhonePe, Paytm, BHIM, Navi, Slice).",
        },
    },
}

BANK_STATEMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "account_holder": {"type": "string", "description": "Account holder name if shown."},
        "account_number": {"type": "string", "description": "Account number or masked last 4 digits."},
        "opening_balance": {"type": "string", "description": "Opening balance amount in digits only."},
        "closing_balance": {"type": "string", "description": "Closing balance amount in digits only."},
        "transactions": {
            "type": "array",
            "description": "Every row from the transaction table across all pages.",
            "items": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Transaction date."},
                    "description": {"type": "string", "description": "Narration or merchant description."},
                    "utr_or_ref": {"type": "string", "description": "12-digit UTR/RRN (often inside Details/Narration) or reference if shown."},
                    "debit": {"type": "string", "description": "Debit/withdrawal amount in digits or null."},
                    "credit": {"type": "string", "description": "Credit/deposit amount in digits or null."},
                    "amount": {"type": "string", "description": "Signed transaction amount in digits (e.g. '-3026' for debit, '6000' for credit) when the table uses a single Amount column."},
                    "balance": {"type": "string", "description": "Running balance in digits or null."},
                },
            },
        },
    },
}

TERMINAL_JOB_STATES = {"completed", "partially_completed", "failed", "rejected"}


def get_api_key() -> str:
    key = os.getenv("SARVAM_API_KEY", "").strip()
    if not key:
        raise RuntimeError("SARVAM_API_KEY is not set. Add it to .env.local.")
    return key


def parse_friendly_error(raw_error: str | None, fallback: str = "Service request failed. Please try again.") -> str:
    """Turn Sarvam JSON error payloads into a concise human-readable message."""
    if not raw_error:
        return fallback
    text = raw_error.strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            err = obj.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])[:220]
            if obj.get("message"):
                return str(obj["message"])[:220]
            if obj.get("detail"):
                return str(obj["detail"])[:220]
        except json.JSONDecodeError:
            pass
    return text[:220] if text else fallback


def extract_field_confidences(doc_ai_data: dict[str, Any] | None) -> dict[str, float]:
    """Read per-field confidence scores (0.0–1.0) from Document AI annotations."""
    if not isinstance(doc_ai_data, dict):
        return {}
    anns = doc_ai_data.get("annotations") or {}
    if not isinstance(anns, dict):
        return {}
    out: dict[str, float] = {}
    for key, val in anns.items():
        if isinstance(val, (int, float)):
            out[str(key)] = float(val)
        elif isinstance(val, dict) and isinstance(val.get("confidence"), (int, float)):
            out[str(key)] = float(val["confidence"])
    return out


async def _run_doc_ai_extract(
    file_bytes: bytes,
    filename: str,
    content_type: str,
    schema: dict[str, Any],
    *,
    poll_interval_sec: float = 2.0,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    headers = {"api-subscription-key": get_api_key()}
    started = time.monotonic()

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        submit_resp = await client.post(
            "/doc-ai/v1/job/extract",
            headers=headers,
            files={"file": (filename, file_bytes, content_type or "image/jpeg")},
            data={"schema": json.dumps(schema)},
        )
        if submit_resp.status_code >= 400:
            return {
                "ok": False,
                "stage": "submit",
                "status_code": submit_resp.status_code,
                "error": parse_friendly_error(submit_resp.text),
                "elapsed_sec": round(time.monotonic() - started, 2),
            }

        submit_data = submit_resp.json()
        job_id = submit_data.get("job_id")
        if not job_id:
            return {
                "ok": False,
                "stage": "submit",
                "error": "No job_id returned by Document AI.",
                "elapsed_sec": round(time.monotonic() - started, 2),
            }

        last_status = str(submit_data.get("status", "pending")).lower()
        poll_count = 0
        while last_status not in TERMINAL_JOB_STATES:
            if time.monotonic() - started > timeout_sec:
                return {
                    "ok": False,
                    "stage": "poll_timeout",
                    "job_id": job_id,
                    "last_status": last_status,
                    "polls": poll_count,
                    "elapsed_sec": round(time.monotonic() - started, 2),
                }
            await asyncio.sleep(poll_interval_sec)
            poll_count += 1
            st_resp = await client.get(f"/doc-ai/v1/job/{job_id}/status", headers=headers)
            if st_resp.status_code >= 400:
                return {
                    "ok": False,
                    "stage": "status",
                    "job_id": job_id,
                    "status_code": st_resp.status_code,
                    "error": parse_friendly_error(st_resp.text),
                    "elapsed_sec": round(time.monotonic() - started, 2),
                }
            st_data = st_resp.json()
            last_status = str(st_data.get("status") or st_data.get("job_state") or "").lower()

        if last_status not in {"completed", "partially_completed"}:
            return {
                "ok": False,
                "stage": "terminal_non_success",
                "job_id": job_id,
                "status": last_status,
                "error": f"Document AI job ended with status: {last_status}",
                "elapsed_sec": round(time.monotonic() - started, 2),
            }

        res_resp = await client.get(
            f"/doc-ai/v1/job/{job_id}/results",
            headers=headers,
            params={"format": "json"},
        )
        if res_resp.status_code >= 400:
            return {
                "ok": False,
                "stage": "results",
                "job_id": job_id,
                "status_code": res_resp.status_code,
                "error": parse_friendly_error(res_resp.text),
                "elapsed_sec": round(time.monotonic() - started, 2),
            }

        payload = res_resp.json()
        return {
            "ok": True,
            "job_id": job_id,
            "status": last_status,
            "polls": poll_count,
            "elapsed_sec": round(time.monotonic() - started, 2),
            "confidences": extract_field_confidences(payload),
            "data": payload,
        }


async def extract_payment_receipt(
    file_bytes: bytes,
    filename: str,
    content_type: str,
    *,
    poll_interval_sec: float = 2.0,
    timeout_sec: float = 90.0,
) -> dict[str, Any]:
    """Submit a payment screenshot or PDF receipt to Sarvam Document AI Extract."""
    return await _run_doc_ai_extract(
        file_bytes,
        filename,
        content_type,
        PAYMENT_RECEIPT_SCHEMA,
        poll_interval_sec=poll_interval_sec,
        timeout_sec=timeout_sec,
    )


async def extract_bank_statement_pdf(
    file_bytes: bytes,
    filename: str,
    *,
    content_type: str = "application/pdf",
    poll_interval_sec: float = 2.5,
    timeout_sec: float = 150.0,
) -> dict[str, Any]:
    """Submit a single or multi-page PDF bank/card statement to Sarvam Document AI Extract."""
    return await _run_doc_ai_extract(
        file_bytes,
        filename,
        content_type,
        BANK_STATEMENT_SCHEMA,
        poll_interval_sec=poll_interval_sec,
        timeout_sec=timeout_sec,
    )


def normalize_audio_mime(content_type: str | None) -> str:
    """Strip parameters like ';codecs=opus' so Sarvam STT accepts browser MediaRecorder uploads."""
    base = (content_type or "audio/webm").split(";", 1)[0].strip().lower()
    allowed = {
        "audio/mpeg", "audio/mp3", "audio/mpeg3", "audio/x-mpeg-3", "audio/x-mp3",
        "audio/wav", "audio/x-wav", "audio/wave", "audio/pcm_s16le", "audio/l16", "audio/raw",
        "application/octet-stream", "audio/aac", "audio/x-aac", "audio/aiff", "audio/x-aiff",
        "audio/ogg", "audio/opus", "audio/flac", "audio/x-flac",
        "audio/mp4", "audio/x-m4a", "audio/amr", "audio/x-ms-wma",
        "audio/webm", "video/webm",
    }
    return base if base in allowed else "audio/webm"


async def transcribe_voice_note(
    file_bytes: bytes,
    filename: str,
    content_type: str = "audio/webm",
    *,
    language_code: str = "unknown",
    mode: str = "codemix",
) -> dict[str, Any]:
    """Transcribe/translate a voice note using Sarvam Saaras v4 (supports code-mixed speech)."""
    headers = {"api-subscription-key": get_api_key()}
    started = time.monotonic()
    clean_mime = normalize_audio_mime(content_type)
    safe_mode = mode if mode in {"transcribe", "translate", "verbatim", "translit", "codemix"} else "codemix"
    data = {"model": "saaras:v4", "mode": safe_mode}
    if language_code and language_code != "unknown":
        data["language_code"] = language_code
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        resp = await client.post(
            "/speech-to-text",
            headers=headers,
            files={"file": (filename, file_bytes, clean_mime)},
            data=data,
        )
        elapsed = round(time.monotonic() - started, 2)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "error": parse_friendly_error(resp.text, "Voice transcription failed."),
                "elapsed_sec": elapsed,
            }
        return {"ok": True, "elapsed_sec": elapsed, "data": resp.json()}


async def extract_structured_text(user_text: str, system_prompt: str) -> dict[str, Any]:
    """Call Sarvam 105B to extract structured JSON fields from text/transcripts."""
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    started = time.monotonic()
    payload = {
        "model": "sarvam-105b",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.0,
    }
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        resp = await client.post("/v2/chat/completions", headers=headers, json=payload)
        elapsed = round(time.monotonic() - started, 2)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "error": parse_friendly_error(resp.text, "Text extraction failed."),
                "elapsed_sec": elapsed,
            }
        return {"ok": True, "elapsed_sec": elapsed, "data": resp.json()}


async def chat_with_tools_105b(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str = "auto",
    temperature: float = 0.2,
    reasoning_effort: str | None = "low",
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Call Sarvam 105B V2 chat completions with explicit tuning & tool definitions."""
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    resolved_max_tokens = max_tokens if max_tokens is not None else (3000 if reasoning_effort else 800)
    payload: dict[str, Any] = {
        "model": "sarvam-105b",
        "messages": messages,
        "temperature": temperature,
        "max_tokens": resolved_max_tokens,
    }
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
    started = time.monotonic()
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        resp = await client.post("/v2/chat/completions", headers=headers, json=payload)
        elapsed = round(time.monotonic() - started, 2)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "error": parse_friendly_error(resp.text, "Assistant request failed."),
                "elapsed_sec": elapsed,
            }
        return {"ok": True, "elapsed_sec": elapsed, "data": resp.json()}


async def translate_text_api(
    text: str,
    *,
    target_language_code: str,
    source_language_code: str = "auto",
    mode: str = "formal",
) -> dict[str, Any]:
    """Translate text using Mayura (10 Indic + English, colloquial) or Sarvam Translate (incl. Urdu)."""
    clean = text.strip()
    if not clean:
        return {"ok": True, "translated_text": "", "model": "noop", "source_language_code": source_language_code}
    model = choose_translation_model(source_language_code, target_language_code, clean)
    payload: dict[str, Any] = {
        "input": clean[:1950] if model == "sarvam-translate:v1" else clean[:950],
        "source_language_code": source_language_code,
        "target_language_code": target_language_code,
        "model": model,
    }
    if model == "mayura:v1":
        payload["mode"] = mode
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=12.0) as client:
            resp = await client.post("/translate", headers=headers, json=payload)
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "model": model,
                    "error": parse_friendly_error(resp.text, "Translation failed."),
                }
            data = resp.json()
            return {
                "ok": True,
                "model": model,
                "translated_text": str(data.get("translated_text") or clean),
                "source_language_code": str(data.get("source_language_code") or source_language_code),
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "model": model,
            "error": str(exc) or "Translation request failed.",
        }


async def synthesize_speech_bulbul(text: str, *, language_code: str = "en-IN") -> dict[str, Any]:
    """Convert deterministic brief text to base64 WAV speech via Bulbul v4-flash.

    Bulbul supports 10 Indic + English (no Urdu). Returns honest error for ur-IN.
    """
    spec = get_lang_spec(language_code)
    if not spec.bulbul_supported:
        return {
            "ok": False,
            "unsupported_language": True,
            "error": f"Audio brief is unavailable for {spec.name}. Read the text brief below.",
        }
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    payload = {
        "text": text[:2400],
        "language_code": spec.code,
        "model": "bulbul:v4-flash",
        "speaker": spec.bulbul_speaker or "shubh_enhi_ads",
    }
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=45.0) as client:
        resp = await client.post("/text-to-speech", headers=headers, json=payload)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "error": parse_friendly_error(resp.text, "Speech synthesis failed."),
            }
        data = resp.json()
        audios = data.get("audios") or []
        if not audios:
            return {"ok": False, "error": "No audio returned by Bulbul."}
        return {"ok": True, "audio_base64": str(audios[0]), "mime": "audio/wav", "speaker": payload["speaker"]}


async def classify_merchant_category_prism(payee: str, note: str = "") -> dict[str, Any]:
    """Use Sarvam Prism (/v2/systemone) for fast categorical merchant triage ONLY.

    Strictly never used for 'Buy?', balances, or financial advice.
    """
    state = f"Merchant/payee: {payee.strip()[:120]}."
    if note.strip():
        state += f" Note: {note.strip()[:200]}."
    payload = {
        "model": "sarvam-prism",
        "state": state,
        "questions": {
            "category": {
                "type": "choice",
                "instructions": "Classify this Indian consumer expense into the best single category.",
                "criteria": {
                    "Food": "Restaurants, cafes, chai stalls, groceries, canteens, Swiggy, Zomato, snacks, bakeries.",
                    "Transport": "Metro, auto, Uber, Ola, Rapido, bus, train, fuel, tolls, parking.",
                    "Bills": "Electricity, Wi-Fi, mobile recharge, rent, gas, broadband, subscriptions, OTT.",
                    "Shopping": "Clothes, electronics, Amazon, Flipkart, lifestyle retail, stationery, household goods.",
                    "Study": "Books, tuition, courses, college fees, exam fees, printouts, library.",
                    "Health": "Pharmacy, clinic, hospital, lab tests, gym, medicines, dental.",
                    "Other": "Unclear personal transfers or anything that does not clearly fit above.",
                },
            }
        },
    }
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15.0) as client:
        resp = await client.post("/v2/systemone", headers=headers, json=payload)
        if resp.status_code >= 400:
            return {"ok": False, "error": parse_friendly_error(resp.text, "Prism classification failed.")}
        data = resp.json()
        ans = ((data.get("answers") or {}).get("category")) or {}
        probs = ans.get("probabilities") or {}
        top = str(ans.get("top") or ans.get("choice") or ans.get("value") or "")
        if not top and isinstance(probs, dict) and probs:
            top = str(max(probs.items(), key=lambda kv: float(kv[1]))[0])
        conf = float(ans.get("confidence") or 0.0)
        return {
            "ok": True,
            "category": top if top in {"Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other"} else "Other",
            "confidence": conf,
            "probabilities": probs,
        }


async def check_duplicate_prism(
    entry_a: dict[str, Any],
    entry_b: dict[str, Any],
) -> dict[str, Any]:
    """Ask Sarvam Prism whether two same-day, same-amount entries are likely the same purchase or separate.

    Never auto-merges; callers always ask the user and only add a plain-text hint when confident.
    """
    state = (
        f"Two Indian payment entries have the same amount ({entry_a.get('amount')}) on {entry_a.get('date')}.\n"
        f"Entry A: payee='{entry_a.get('payee')}', source='{entry_a.get('source')}', time='{entry_a.get('time') or 'unknown'}'.\n"
        f"Entry B: payee='{entry_b.get('payee')}', source='{entry_b.get('source')}', time='{entry_b.get('time') or 'unknown'}'."
    )
    payload = {
        "model": "sarvam-prism",
        "state": state,
        "questions": {
            "relation": {
                "type": "choice",
                "instructions": "Are Entry A and Entry B the same real-world purchase (e.g. typed note plus later UPI screenshot), or two separate payments?",
                "criteria": {
                    "same": "One looks like a manual/typed note or duplicate capture of the same payment as the other.",
                    "separate": "They look like two distinct real-world payments (different merchants/items or clear time gap).",
                },
            }
        },
    }
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=12.0) as client:
            resp = await client.post("/v2/systemone", headers=headers, json=payload)
            if resp.status_code >= 400:
                return {"ok": False, "error": parse_friendly_error(resp.text, "Prism duplicate check failed.")}
            ans = ((resp.json().get("answers") or {}).get("relation")) or {}
            probs = ans.get("probabilities") or {}
            same_p = float(probs.get("same") or 0.0)
            sep_p = float(probs.get("separate") or 0.0)
            top = str(ans.get("top") or ans.get("choice") or ans.get("value") or "")
            if not top and probs:
                top = str(max(probs.items(), key=lambda kv: float(kv[1]))[0])
            return {"ok": True, "choice": top, "same_prob": same_p, "separate_prob": sep_p}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


async def check_self_transfer_prism(payee: str, user_name: str) -> dict[str, Any]:
    """Ask Sarvam Prism whether a near-miss payee name likely belongs to the user themselves."""
    state = (
        f"The user's name is '{user_name.strip()[:80]}'. "
        f"A debit transaction went to payee '{payee.strip()[:120]}'."
    )
    payload = {
        "model": "sarvam-prism",
        "state": state,
        "questions": {
            "self_transfer": {
                "type": "choice",
                "instructions": "Is this payee likely another bank account belonging to the same person, or a different person/merchant?",
                "criteria": {
                    "yes": "Initials/surname/name variant matches the user's own name (possible transfer to self).",
                    "no": "Appears to be a business, merchant, or unrelated individual.",
                },
            }
        },
    }
    headers = {
        "api-subscription-key": get_api_key(),
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=12.0) as client:
            resp = await client.post("/v2/systemone", headers=headers, json=payload)
            if resp.status_code >= 400:
                return {"ok": False, "error": parse_friendly_error(resp.text, "Prism self-transfer check failed.")}
            ans = ((resp.json().get("answers") or {}).get("self_transfer")) or {}
            probs = ans.get("probabilities") or {}
            self_p = float(probs.get("yes") or 0.0)
            return {"ok": True, "self_prob": self_p}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
