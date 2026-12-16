"""Точка входу Vercel Functions для мікросервісу CORPUS CRM (FastAPI)."""

import sys
from pathlib import Path

# 1. Додаємо директорію src/ у sys.path для прямих імпортів модулів CORPUS CRM
_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# 2. Реекспортуємо ASGI-застосунок FastAPI для рантайму Vercel Functions
from crm_api import app  # noqa: E402

__all__ = ["app"]
