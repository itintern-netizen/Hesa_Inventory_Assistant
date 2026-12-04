"""Shared helpers: .env access, database connections and PIN hashing."""
import hashlib
import hmac
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
PIN_ITERATIONS = 600_000


def read_env():
    """Return .env as a dict. Surrounding quotes are removed, as Docker Compose does."""
    values = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    return values


def setting(key):
    return os.environ.get(key) or read_env().get(key)


def append_env(key, value):
    """Add a key to .env. Refuses to overwrite an existing one."""
    if key in read_env():
        raise SystemExit(f"{key} is already in .env; not overwriting it.")
    text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.is_file() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    ENV_FILE.write_text(f"{text}{key}={value}\n", encoding="utf-8")


def connect(login="admin", autocommit=False):
    """login='admin' uses sa (migrations and admin scripts only); 'app' uses the restricted login."""
    import pymssql

    if login == "admin":
        user, password = "sa", setting("MSSQL_SA_PASSWORD")
    else:
        user, password = setting("APP_DB_USER") or "wh_app", setting("APP_DB_PASSWORD")
    if not password:
        raise SystemExit(f"No password for the {login} login in .env.")
    conn = pymssql.connect(server=setting("DB_HOST") or "localhost",
                           port=str(setting("DB_PORT") or 1436),
                           user=user, password=password, database="inventory",
                           charset="UTF-8")
    conn.autocommit(autocommit)
    return conn


def hash_pin(pin, salt=None, iterations=PIN_ITERATIONS):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)
    return digest, salt, iterations


def verify_pin(pin, digest, salt, iterations):
    return hmac.compare_digest(hash_pin(pin, bytes(salt), iterations)[0], bytes(digest))


def normalize_phone(text):
    """Return an Indian mobile number in E.164 form (+91XXXXXXXXXX), or None if it is not one.

    Accepts spaces, dashes, brackets, a leading 0, 91 or +91.
    """
    import re
    digits = re.sub(r"[\s\-().]", "", str(text or ""))
    if digits.startswith("+"):
        digits = digits[1:]
        if not digits.startswith("91"):
            return None
    if not digits.isdigit():
        return None
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    return "+91" + digits
