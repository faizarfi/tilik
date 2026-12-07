from __future__ import annotations

import math
import re
import threading
import time

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import and_, or_, select

from ..blueprint import tilik_bp as auth_bp
from ..config import now_wib
from ..extensions import db_session, get_auth_user, login_tilik_user, logout_tilik_user
from ..models import Notification, User
from ..security import (
    is_safe_redirect_url,
    log_activity,
    safe_referrer_redirect,
    tilik_login_required,
    verify_laravel_password,
)
from ._helpers import flash_errors, save_old_input

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LOGIN_LOCK = threading.Lock()
_LOGIN_WINDOW_SECONDS = 15 * 60
_LOGIN_MAX_PER_ACCOUNT = 8
_LOGIN_MAX_PER_IP = 25
_LOGIN_FAILURES: dict[str, list[float]] = {}


def _prune_attempts(key: str, now_ts: float) -> list[float]:
    cutoff = now_ts - _LOGIN_WINDOW_SECONDS
    recent = [ts for ts in _LOGIN_FAILURES.get(key, []) if ts > cutoff]
    if recent:
        _LOGIN_FAILURES[key] = recent
    else:
        _LOGIN_FAILURES.pop(key, None)
    return recent


def _login_rate_limit_wait(ip_addr: str, login_key: str) -> int:
    now_ts = time.monotonic()
    acct_key = f"acct:{ip_addr}:{login_key}"
    ip_key = f"ip:{ip_addr}"
    with _LOGIN_LOCK:
        acct_attempts = _prune_attempts(acct_key, now_ts)
        ip_attempts = _prune_attempts(ip_key, now_ts)
        wait_seconds = 0
        if len(acct_attempts) >= _LOGIN_MAX_PER_ACCOUNT:
            wait_seconds = max(wait_seconds, int(math.ceil(_LOGIN_WINDOW_SECONDS - (now_ts - acct_attempts[0]))))
        if len(ip_attempts) >= _LOGIN_MAX_PER_IP:
            wait_seconds = max(wait_seconds, int(math.ceil(_LOGIN_WINDOW_SECONDS - (now_ts - ip_attempts[0]))))
        return max(0, wait_seconds)


def _record_login_failure(ip_addr: str, login_key: str) -> None:
    now_ts = time.monotonic()
    with _LOGIN_LOCK:
        if len(_LOGIN_FAILURES) > 2000:
            for k in list(_LOGIN_FAILURES.keys()):
                _prune_attempts(k, now_ts)
        for key in (f"acct:{ip_addr}:{login_key}", f"ip:{ip_addr}"):
            recent = _prune_attempts(key, now_ts)
            recent.append(now_ts)
            _LOGIN_FAILURES[key] = recent


def _clear_login_failures(ip_addr: str, login_key: str) -> None:
    with _LOGIN_LOCK:
        _LOGIN_FAILURES.pop(f"acct:{ip_addr}:{login_key}", None)


@auth_bp.route("/", methods=["GET"])
def index():
    if get_auth_user():
        return redirect(url_for("tilik.dashboard"))
    return redirect(url_for("tilik.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if get_auth_user():
        return redirect(url_for("tilik.dashboard"))

    if request.method == "GET":
        return render_template("tilik/auth/login.html", next_url=request.args.get("next", ""))

    login_value = (request.form.get("login") or "").strip()
    password = request.form.get("password") or ""
    remember = request.form.get("remember") in {"1", "true", "on", "yes"}
    next_url = request.form.get("next") or request.args.get("next") or ""

    errors: list[str] = []
    if not login_value:
        errors.append("Email atau username wajib diisi.")
    elif len(login_value) > 120:
        errors.append("Email atau username maksimal 120 karakter.")
    if not password:
        errors.append("Kata sandi wajib diisi.")

    if errors:
        save_old_input({"login": login_value, "remember": "1" if remember else ""})
        flash_errors(errors)
        return render_template("tilik/auth/login.html", next_url=next_url), 422

    client_ip = (request.remote_addr or "unknown").strip()
    login_key = login_value.lower()
    wait_seconds = _login_rate_limit_wait(client_ip, login_key)
    if wait_seconds > 0:
        wait_minutes = max(1, int(math.ceil(wait_seconds / 60)))
        save_old_input({"login": login_value, "remember": "1" if remember else ""})
        flash_errors(
            [
                f"Terlalu banyak percobaan masuk gagal. Silakan tunggu sekitar {wait_minutes} menit sebelum mencoba lagi."
            ]
        )
        return render_template("tilik/auth/login.html", next_url=next_url), 429

    is_email = bool(_EMAIL_RE.match(login_value))
    stmt = select(User).where(User.email == login_value) if is_email else select(User).where(
        or_(User.username == login_value, User.email == login_value)
    )
    user = db_session.scalar(stmt)

    if not user or not verify_laravel_password(password, user.password):
        _record_login_failure(client_ip, login_key)
        save_old_input({"login": login_value, "remember": "1" if remember else ""})
        flash_errors(["Email/username atau kata sandi tidak sesuai."])
        return render_template("tilik/auth/login.html", next_url=next_url), 401

    if not user.is_active:
        save_old_input({"login": login_value})
        flash_errors(["Akun Anda tidak aktif. Silakan hubungi Admin SPKRT."])
        return render_template("tilik/auth/login.html", next_url=next_url), 403

    _clear_login_failures(client_ip, login_key)

    now = now_wib()
    user.last_login_at = now
    user.updated_at = now
    login_tilik_user(user, remember=remember)

    log_activity(
        user_id=user.id,
        action="auth.login",
        subject_type="App\\Models\\User",
        subject_id=user.id,
        description=f"Login berhasil: {user.name} ({user.role_label()})",
        ip_address=request.remote_addr,
    )
    db_session.commit()

    if is_safe_redirect_url(next_url):
        return redirect(next_url)
    return redirect(url_for(user.dashboard_endpoint()))


@auth_bp.route("/logout", methods=["POST"])
@tilik_login_required
def logout():
    logout_tilik_user()
    flash("Anda berhasil keluar dari sistem.", "status")
    return redirect(url_for("tilik.login"))


@auth_bp.route("/notifications/<notif_id>/read", methods=["POST"])
@tilik_login_required
def notifications_read(notif_id: str):
    user = get_auth_user()
    notif = db_session.scalar(
        select(Notification).where(
            and_(
                Notification.id == notif_id,
                Notification.notifiable_id == user.id,
                Notification.notifiable_type == "App\\Models\\User",
            )
        )
    )
    if not notif:
        abort(404, "Notifikasi tidak ditemukan.")

    now = now_wib()
    notif.read_at = now
    notif.updated_at = now
    db_session.commit()

    raw_url = (notif.parsed_data.get("url") or "").strip()
    target = url_for("tilik.dashboard")
    if raw_url:
        if raw_url.startswith("/tilik"):
            target = raw_url
        elif raw_url.startswith("/"):
            target = f"/tilik{raw_url}"
        else:
            # Rewrite legacy Laravel localhost URLs if present in imported seed data.
            match = re.match(r"^https?://[^/]+(/.*)$", raw_url)
            if match:
                path_part = match.group(1)
                target = path_part if path_part.startswith("/tilik") else f"/tilik{path_part}"

    return redirect(target)


@auth_bp.route("/notifications/read-all", methods=["POST"])
@tilik_login_required
def notifications_read_all():
    user = get_auth_user()
    now = now_wib()
    unread = list(
        db_session.scalars(
            select(Notification).where(
                and_(
                    Notification.notifiable_id == user.id,
                    Notification.notifiable_type == "App\\Models\\User",
                    Notification.read_at.is_(None),
                )
            )
        ).all()
    )
    for item in unread:
        item.read_at = now
        item.updated_at = now
    db_session.commit()
    flash("Semua notifikasi telah ditandai sudah dibaca.", "status")
    return redirect(safe_referrer_redirect(url_for(user.dashboard_endpoint())))
