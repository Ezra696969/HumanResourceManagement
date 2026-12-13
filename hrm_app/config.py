"""Konfigurasi dasar aplikasi HRM Kelompok 12."""
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent


def _load_dotenv(env_path: Path) -> None:
    """Memuat variabel dari berkas .env lokal ke os.environ tanpa menimpa env yang sudah disetel."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


if "pytest" not in sys.modules and os.environ.get("HRM_SKIP_DOTENV") != "1":
    _load_dotenv(PROJECT_ROOT / ".env")

if os.environ.get("VERCEL"):
    DATA_DIR = Path("/tmp/hrm_kel12_data")
else:
    DATA_DIR = PROJECT_ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

HRM_DB_PATH = Path(os.environ.get("HRM_DB_PATH", str(DATA_DIR / "hrm_kel12.db")))
HRM_PORT = int(os.environ.get("HRM_PORT", "5000"))
TOKEN_TTL_SECONDS = int(os.environ.get("HRM_TOKEN_TTL", "3600"))
DEFAULT_PERIOD = os.environ.get("HRM_DEFAULT_PERIOD", "2026-11")
