"""Settings for Rx Verbatim Review: one computer, one data folder, no network.

Environment variables
    RXREVIEW_DATA_DIR   where the database, input/ and output/ live   (default: <project>/RxReviewData)
    RXREVIEW_DEBUG      "1" turns Django's debug pages on             (default: off)
    RXREVIEW_TIME_ZONE  IANA time zone for the times shown            (default: the computer's own)
"""
import os
import sys
from pathlib import Path

from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------------------- data folder
DATA_DIR = Path(os.environ.get("RXREVIEW_DATA_DIR") or BASE_DIR / "RxReviewData").resolve()
INPUT_DIR = DATA_DIR / "input"          # the folder the Load data screen offers
OUTPUT_DIR = DATA_DIR / "output"        # output/<site>/<reviewer>/<id>/
SET_ASIDE_DIR = DATA_DIR / "set_aside"  # unfinished files of documents the administrator reset: set_aside/<reviewer>/<id>_<time>/
for _d in (DATA_DIR, INPUT_DIR, OUTPUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _secret_key() -> str:
    """The key lives with the data, not in the code, and is created on first start."""
    path = DATA_DIR / "secret_key.txt"
    if not path.exists():
        path.write_text(get_random_secret_key(), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text(encoding="utf-8").strip()


def _local_time_zone() -> str:
    tz = os.environ.get("RXREVIEW_TIME_ZONE")
    if tz:
        return tz
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


SECRET_KEY = _secret_key()
DEBUG = os.environ.get("RXREVIEW_DEBUG") == "1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]"]          # this computer only

# ---------------------------------------------------------------------------------------- review rules
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
TEXT_EXTENSIONS = (".txt",)
# The files in output/<reviewer>/<id>/
MODEL_FILE_NAME = "model_verbatim.txt"                              # a byte-exact copy of the model's verbatim
INTERMEDIATE_FILE_NAME = "annotated_intermediate_verbatim.txt"      # the reviewer's text until it is submitted
BACKUP_SUFFIX = ".bak"                                              # the save before the last one, next to it
ANNOTATED_FILE_NAME = "annotated_submitted_verbatim.txt"            # the submitted text: the ground truth
PREVIOUS_ANNOTATED_FILE_NAMES = ("annotated_verbatim.txt",)         # what the submitted file was called before; sync_output renames these
INFO_FILE_NAME = "review_info.json"                                 # written at submit: who and when
LOGIN_MAX_FAILURES = 5                          # wrong passwords before a user name is locked
LOGIN_LOCK_SECONDS = 300

# ---------------------------------------------------------------------------------------- Django
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "review",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "review.middleware.NoStoreMiddleware",
]

ROOT_URLCONF = "rxreview.urls"
WSGI_APPLICATION = "rxreview.wsgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "review.context.installation",
    ]},
}]

# SQLite: one writer at a time. IMMEDIATE takes the write lock when a transaction starts, so two
# reviewers who ask for a document at the same instant are served one after the other.
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3",
    "NAME": DATA_DIR / "db.sqlite3",
    "OPTIONS": {
        "timeout": 30,
        "transaction_mode": "IMMEDIATE",
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;",
    },
    "TEST": {"NAME": BASE_DIR / ".test_db.sqlite3"},      # a real file, so the concurrency tests use real locks
}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The one rule for a password: 8 characters or more (the user's decision, 2026-11-25). The application is
# reachable from this computer only; rules about common or user-name-like passwords were dropped.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 12 * 60 * 60               # a working day; logging in again loses nothing
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

LANGUAGE_CODE = "en"
TIME_ZONE = _local_time_zone()
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"

# Text documents are small, but a pasted page should never be cut off by the upload limit.
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
        "file": {"class": "logging.handlers.RotatingFileHandler", "formatter": "plain",
                 "filename": str(DATA_DIR / "rxreview.log"), "maxBytes": 2_000_000, "backupCount": 3, "encoding": "utf-8"},
    },
    # ids, user names and counts only: never document text
    "loggers": {"review": {"handlers": ["console", "file"], "level": "INFO"},
                "django.request": {"handlers": ["console", "file"], "level": "WARNING", "propagate": False}},
}
if len(sys.argv) > 1 and sys.argv[1] == "test":      # tests stay quiet and write nothing into the data folder
    LOGGING["loggers"] = {"review": {"handlers": [], "level": "CRITICAL", "propagate": False},
                          "django.request": {"handlers": [], "level": "CRITICAL", "propagate": False}}
