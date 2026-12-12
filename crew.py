"""CLI entrypoint."""
from __future__ import annotations

import sys
from pathlib import Path

CRYPTO_DIR = Path(__file__).resolve().parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from presentation.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
