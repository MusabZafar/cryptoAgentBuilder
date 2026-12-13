"""Web server entrypoint."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import uvicorn

CRYPTO_DIR = Path(__file__).resolve().parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from infrastructure.settings import load_settings  # noqa: E402
from presentation.api import create_app  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)

settings = load_settings()
app = create_app()

if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port)
