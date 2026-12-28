"""Pocksy — Track 3 (Save More Money) FastAPI PWA entrypoint.

Modular architecture:
- app/domain/        Pure exact-integer paise math, rules, recurring/leak/pacing insights (zero AI)
- app/i18n.py        11-language registry (incl. Urdu RTL & Odia) + translation routing
- app/sarvam_client.py  Document AI, Saaras v4, Sarvam 105B, Mayura/Translate, Bulbul, Prism
- app/services.py    Extraction pipelines, uniform display_lang normalization, Ask Pocksy tools
- app/routes/        Focused FastAPI routers (onboarding, home, capture, buy, review, ask, settings)
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.db import init_db
from app.html_translate import detect_html_lang, translate_html_document
from app.routes import ask, buy, capture, dues, home, logs, onboarding, plan, review, settings

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env.local")
load_dotenv(ROOT_DIR / ".env")

app = FastAPI(title="Pocksy")
init_db()


@app.middleware("http")
async def _auto_translate_html_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.method != "GET" and request.method != "POST":
        return response
    ctype = (response.headers.get("content-type") or "").lower()
    if "text/html" not in ctype or response.status_code != 200:
        return response
    body_bytes = b""
    async for chunk in response.body_iterator:
        body_bytes += chunk
    html_text = body_bytes.decode("utf-8", errors="ignore")
    lang_code = detect_html_lang(html_text)
    if lang_code != "en-IN":
        try:
            html_text = await translate_html_document(html_text, lang_code)
        except Exception:  # noqa: BLE001
            pass
    headers = {
        k: v
        for k, v in response.headers.items()
        if k.lower() not in {"content-length", "content-encoding"}
    }
    return Response(content=html_text, status_code=response.status_code, headers=headers, media_type="text/html; charset=utf-8")

app.include_router(onboarding.router)
app.include_router(home.router)
app.include_router(capture.router)
app.include_router(plan.router)
app.include_router(logs.router)
app.include_router(dues.router)
app.include_router(buy.router)
app.include_router(review.router)
app.include_router(ask.router)
app.include_router(settings.router)
