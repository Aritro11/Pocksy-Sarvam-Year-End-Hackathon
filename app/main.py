"""Pocksy — Track 3 (Save More Money) FastAPI PWA entrypoint.

Modular architecture:
- app/domain/        Pure exact-integer paise math, rules, recurring/leak/pacing insights (zero AI)
- app/i18n.py        11-language registry (incl. Urdu RTL & Odia) + translation routing
- app/sarvam_client.py  Document AI, Saaras v4, Sarvam 105B, Mayura/Translate, Bulbul, Prism
- app/services.py    Extraction pipelines, uniform display_lang normalization, Ask Pocksy tools
- app/routes/        Focused FastAPI routers (onboarding, home, capture, buy, review, ask)
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI

from app.db import init_db
from app.routes import ask, buy, capture, home, onboarding, review

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env.local")
load_dotenv(ROOT_DIR / ".env")

app = FastAPI(title="Pocksy")
init_db()

app.include_router(onboarding.router)
app.include_router(home.router)
app.include_router(capture.router)
app.include_router(buy.router)
app.include_router(review.router)
app.include_router(ask.router)
