from pathlib import Path
import importlib.util
import os
import sys
from urllib.parse import unquote, urlparse


BASE_DIR = Path(__file__).resolve().parent.parent
_VENV_SITE_PACKAGES = BASE_DIR.parent / ".venv" / "Lib" / "site-packages"
if _VENV_SITE_PACKAGES.exists() and str(_VENV_SITE_PACKAGES) not in sys.path:
    sys.path.append(str(_VENV_SITE_PACKAGES))


def load_env_file() -> None:
    env_path = BASE_DIR.parent / ".env"
    if not env_path.exists():
        return

    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _resolve_sqlite_db_path() -> Path:
    explicit_path = os.getenv("SQLITE_DB_PATH", "").strip()
    if explicit_path:
        target = Path(explicit_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    repo_db = BASE_DIR / "db.sqlite3"
    local_appdata = os.getenv("LOCALAPPDATA", "").strip()
    # SQLite WAL files (-wal / -shm) suffer transient "disk I/O error" locks inside OneDrive.
    # Automatically relocate active runtime storage to %LOCALAPPDATA%\TradeFlowAI\db.sqlite3
    # and perform a one-time atomic SQLite backup from the workspace DB if needed.
    if os.name == "nt" and local_appdata and "onedrive" in str(BASE_DIR).lower():
        local_db = Path(local_appdata) / "TradeFlowAI" / "db.sqlite3"
        local_db.parent.mkdir(parents=True, exist_ok=True)
        if repo_db.exists() and not local_db.exists():
            import shutil
            import sqlite3

            try:
                src_conn = sqlite3.connect(str(repo_db))
                dst_conn = sqlite3.connect(str(local_db))
                with dst_conn:
                    src_conn.backup(dst_conn)
                dst_conn.close()
                src_conn.close()
            except Exception:
                shutil.copy2(repo_db, local_db)
        return local_db

    return repo_db


def build_database_config():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": _resolve_sqlite_db_path(),
            "OPTIONS": {
                "timeout": 20,
            },
        }

    parsed = urlparse(database_url)
    if parsed.scheme not in {"postgresql", "postgres"}:
        raise ValueError("Only PostgreSQL DATABASE_URL values are supported.")

    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parsed.path.lstrip("/"),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "localhost",
        "PORT": parsed.port or 5432,
    }


load_env_file()

DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "insecure-local-development-key" if DEBUG else "")
if not SECRET_KEY:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false.")
ALLOWED_HOSTS = [host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",") if host.strip()]
RENDER_EXTERNAL_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if RENDER_EXTERNAL_HOSTNAME and RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "platform_api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if importlib.util.find_spec("whitenoise") else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "platform_api.middleware.SimpleCorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "tradeflow_api.urls"

TEMPLATES = [
    {
      "BACKEND": "django.template.backends.django.DjangoTemplates",
      "DIRS": [],
      "APP_DIRS": True,
      "OPTIONS": {
        "context_processors": [
          "django.template.context_processors.request",
          "django.contrib.auth.context_processors.auth",
          "django.contrib.messages.context_processors.messages",
        ],
      },
    }
]

WSGI_APPLICATION = "tradeflow_api.wsgi.application"
ASGI_APPLICATION = "tradeflow_api.asgi.application"

DATABASES = {"default": build_database_config()}

AUTH_PASSWORD_VALIDATORS = []

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",
    ],
}

CORS_ALLOWED_ORIGINS = list(
    dict.fromkeys(
        [
            origin.strip()
            for origin in os.getenv(
                "DJANGO_CORS_ALLOWED_ORIGINS",
                "",
            ).split(",")
            if origin.strip()
        ]
    )
)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = os.getenv("DJANGO_SESSION_COOKIE_SAMESITE", "Lax" if DEBUG else "None")
SESSION_COOKIE_SECURE = not DEBUG
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = SESSION_COOKIE_SAMESITE
CSRF_COOKIE_SECURE = not DEBUG
CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS

DJANGO_ADMIN_EMAIL = os.getenv("DJANGO_ADMIN_EMAIL", "admin@tradeflow.local")
DJANGO_ADMIN_PASSWORD = os.getenv("DJANGO_ADMIN_PASSWORD", "change-me")
ECON_CALENDAR_URL = os.getenv("ECON_CALENDAR_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
ECON_CALENDAR_TIMEOUT_SECONDS = int(os.getenv("ECON_CALENDAR_TIMEOUT_SECONDS", "10"))
BINANCE_API_BASE_URL = os.getenv("BINANCE_API_BASE_URL", "https://api.binance.com")
MARKET_DATA_CACHE_TTL_SECONDS = int(os.getenv("MARKET_DATA_CACHE_TTL_SECONDS", "60"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
MARKET_DATA_FALLBACK_MODE = os.getenv("MARKET_DATA_FALLBACK_MODE", "synthetic" if DEBUG else "strict")

# Paper-account defaults are environment-configurable so micro-account tests
# never inherit the platform's larger demonstration balance and risk limits.
PAPER_STARTING_BALANCE = float(os.getenv("PAPER_STARTING_BALANCE", "10000"))
PAPER_MAX_ORDER_NOTIONAL = float(os.getenv("PAPER_MAX_ORDER_NOTIONAL", "2500"))
PAPER_MAX_OPEN_POSITIONS = int(os.getenv("PAPER_MAX_OPEN_POSITIONS", "3"))
PAPER_MAX_DAILY_LOSS = float(os.getenv("PAPER_MAX_DAILY_LOSS", "500"))
PAPER_TRADING_ENABLED = os.getenv("PAPER_TRADING_ENABLED", "true").lower() == "true"
TRADEFLOW_MICRO_ACCOUNT_MODE = os.getenv("TRADEFLOW_MICRO_ACCOUNT_MODE", "false").lower() == "true"


# Trading broker configuration (Alpaca, OANDA, etc.)
TRADING_BROKER = os.getenv("TRADING_BROKER", "alpaca")
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_API_SECRET = os.getenv("ALPACA_API_SECRET", "")
ALPACA_MODE = os.getenv("ALPACA_MODE", "paper")
ALPACA_PAPER_BASE_URL = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
ALPACA_LIVE_BASE_URL = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")
ALPACA_DATA_URL = os.getenv("ALPACA_DATA_URL", "https://data.alpaca.markets")
OANDA_ACCESS_TOKEN = os.getenv("OANDA_ACCESS_TOKEN", "")
OANDA_ACCOUNT_ID = os.getenv("OANDA_ACCOUNT_ID", "")
OANDA_ENVIRONMENT = os.getenv("OANDA_ENVIRONMENT", "practice")

# Only deployment-reviewed, frozen research records may authorize automatic routing.
TRADEFLOW_APPROVALS = {}
