import base64
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _date(name: str, default: str) -> datetime:
    try:
        return datetime.fromisoformat(os.getenv(name, default))
    except ValueError:
        return datetime.fromisoformat(default)


@dataclass(frozen=True)
class Settings:
    google_api_key: str = os.getenv("GOOGLE_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-flash-latest").strip()
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    council_interval: float = float(os.getenv("COUNCIL_INTERVAL", "45"))
    event_start: datetime = _date("EVENT_START", "2027-08-25T08:00:00")
    event_end: datetime = _date("EVENT_END", "2027-08-27T18:00:00")
    unity_token: str = os.getenv("UNITY_TOKEN", "").strip()
    admin_token: str = os.getenv("ADMIN_TOKEN", "").strip()
    db_path: Path = BASE_DIR / "datos" / "ciudad.db"
    firebase_credentials: Path = Path(os.getenv("FIREBASE_CREDENTIALS", "").strip() or "credenciales/firebase-admin.json")
    # En la nube (App Platform) la clave va en una variable secreta, no en un archivo:
    # el JSON completo de la cuenta de servicio, tal cual o en base64.
    firebase_credentials_json: str = os.getenv("FIREBASE_CREDENTIALS_JSON", "").strip()
    firestore_root: str = os.getenv("FIRESTORE_ROOT", "ciudad_agentica/dev").strip().strip("/")
    db_backend: str = ""

    def __post_init__(self):
        cred = self.firebase_credentials if self.firebase_credentials.is_absolute() else BASE_DIR / self.firebase_credentials
        object.__setattr__(self, "firebase_credentials", cred)
        backend = os.getenv("DB_BACKEND", "").strip().lower()
        if backend not in ("firestore", "sqlite"):
            backend = "firestore" if (self.firebase_credentials_json or cred.is_file()) else "sqlite"
        object.__setattr__(self, "db_backend", backend)
        if self.firestore_root.count("/") != 1:
            raise ValueError("FIRESTORE_ROOT debe ser 'coleccion/documento', por ejemplo ciudad_agentica/dev")

    @property
    def ai_enabled(self) -> bool:
        return bool(self.google_api_key)

    def firebase_credentials_info(self) -> dict | str:
        """El dict de la cuenta de servicio (si viene en FIREBASE_CREDENTIALS_JSON) o la ruta del archivo."""
        raw = self.firebase_credentials_json
        if not raw:
            return str(self.firebase_credentials)
        if not raw.startswith("{"):
            raw = base64.b64decode(raw).decode("utf-8")
        return json.loads(raw)


settings = Settings()
