"""Pocksy — Track 3 (Save More Money) FastAPI PWA entrypoint.

Modular architecture:
- app/domain/        Pure exact-integer paise math, rules, recurring/leak/pacing insights (zero AI)
- app/i18n.py        11-language registry (incl. Urdu RTL & Odia) + translation routing
- app/sarvam_client.py  Document AI, Saaras v4, Sarvam 105B, Mayura/Translate, Bulbul, Prism
- app/services.py    Extraction pipelines, uniform display_lang normalization, Ask Pocksy tools
- app/routes/        Focused FastAPI routers (onboarding, home, capture, buy, review, ask, settings)
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.db import init_db
from app.html_translate import detect_html_lang, translate_html_document
from app.routes import ask, buy, capture, dues, home, logs, onboarding, plan, review, settings, statement_import
from app.routes.common import client_ip

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env.local")
load_dotenv(ROOT_DIR / ".env")

_enable_docs = os.getenv("POCKSY_ENABLE_DOCS", "") == "1"
app = FastAPI(
    title="Pocksy",
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)
init_db()


@app.middleware("http")
async def _csrf_origin_middleware(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin", "").strip()
        if origin:
            origin_host = urlparse(origin).netloc.lower()
            req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip().lower()
            if not origin_host or (req_host and origin_host != req_host):
                return Response(content="Forbidden: cross-origin request rejected", status_code=403)
    return await call_next(request)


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
            html_text = await translate_html_document(html_text, lang_code, ip_addr=client_ip(request))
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
app.include_router(statement_import.router)
app.include_router(ask.router)
app.include_router(settings.router)
