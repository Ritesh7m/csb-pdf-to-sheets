"""Load local configuration without exposing credentials to the browser."""
from pathlib import Path
import os

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


def settings() -> dict:
    # Disable interpolation: credentials must retain literal dollar signs and escapes.
    # OS environment variables take precedence for future deployments.
    return {**dotenv_values(ENV_FILE, interpolate=False), **os.environ}


def service_account_info() -> dict:
    values = settings()
    private_key = values.get("GOOGLE_PRIVATE_KEY") or ""
    return {
        "type": "service_account",
        "project_id": values.get("GOOGLE_PROJECT_ID") or "",
        "private_key_id": values.get("GOOGLE_PRIVATE_KEY_ID") or "",
        "private_key": private_key.replace("\\n", "\n"),
        "client_email": values.get("GOOGLE_CLIENT_EMAIL") or "",
        "client_id": values.get("GOOGLE_CLIENT_ID") or "",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


def credentials_configured() -> bool:
    info = service_account_info()
    return all(info[field].strip() for field in ("project_id", "client_email", "private_key"))
