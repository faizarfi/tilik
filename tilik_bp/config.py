from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

WIB = timezone(timedelta(hours=7))

ID_MONTHS_FULL = {
    1: "Januari",
    2: "Februari",
    3: "Maret",
    4: "April",
    5: "Mei",
    6: "Juni",
    7: "Juli",
    8: "Agustus",
    9: "September",
    10: "Oktober",
    11: "November",
    12: "Desember",
}

ID_MONTHS_SHORT = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "Mei",
    6: "Jun",
    7: "Jul",
    8: "Agt",
    9: "Sep",
    10: "Okt",
    11: "Nov",
    12: "Des",
}

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent


def now_wib() -> datetime:
    """Return naive Asia/Jakarta datetime matching MySQL TIMESTAMP in +07:00."""
    return datetime.now(WIB).replace(tzinfo=None)


def format_id_datetime(dt: datetime | None, style: str = "full") -> str:
    if dt is None:
        return "-"
    if style == "full":
        return f"{dt.day:02d} {ID_MONTHS_FULL[dt.month]} {dt.year} {dt.strftime('%H:%M')}"
    if style == "full_sec":
        return f"{dt.day:02d} {ID_MONTHS_FULL[dt.month]} {dt.year} {dt.strftime('%H:%M:%S')}"
    if style == "short":
        return f"{dt.day:02d} {ID_MONTHS_SHORT[dt.month]} {dt.year} {dt.strftime('%H:%M')}"
    if style == "short_date":
        return f"{dt.day:02d} {ID_MONTHS_SHORT[dt.month]} {dt.year}"
    if style == "full_date":
        return f"{dt.day:02d} {ID_MONTHS_FULL[dt.month]} {dt.year}"
    if style == "compact":
        return dt.strftime("%d/%m %H:%M")
    if style == "slash_date":
        return dt.strftime("%d/%m/%Y")
    if style == "dmy_dash":
        return f"{dt.day}-{dt.month}-{dt.year}"
    return dt.strftime("%Y-%m-%d %H:%M")


def build_mysql_uri() -> str:
    explicit = os.environ.get("TILIK_DATABASE_URI") or os.environ.get("DATABASE_URL")
    if explicit:
        return explicit

    host = os.environ.get("DB_HOST", "127.0.0.1")
    port = os.environ.get("DB_PORT", "3306")
    database = os.environ.get("DB_DATABASE", "tilik_spkrt")
    username = quote_plus(os.environ.get("DB_USERNAME", "root"))
    password_raw = os.environ.get("DB_PASSWORD", "")
    auth = f"{username}:{quote_plus(password_raw)}" if password_raw else username
    return f"mysql+pymysql://{auth}@{host}:{port}/{database}?charset=utf8mb4"


def resolve_storage_dir(app_config: dict | None = None) -> Path:
    configured = None
    if app_config:
        configured = app_config.get("TILIK_STORAGE_DIR")
    configured = configured or os.environ.get("TILIK_STORAGE_DIR")
    if configured:
        return Path(configured).resolve()
    if os.environ.get("VERCEL"):
        return Path("/tmp/tilik_storage_private")
    return (PROJECT_ROOT / "storage_private").resolve()


def is_webentry_env_enabled(app_config: dict | None = None) -> bool:
    if app_config and "WEBENTRY_ENABLED" in app_config:
        val = app_config["WEBENTRY_ENABLED"]
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() in {"1", "true", "yes", "on"}
    return os.environ.get("WEBENTRY_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def is_pre_january_field_only() -> bool:
    """When True (default before January 2027), PPL/PML focus on Laporan Pendataan, Forum & Insiden."""
    raw = os.environ.get("TILIK_PRE_JANUARY_MODE")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return True
