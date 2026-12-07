from __future__ import annotations

import json
import re
import uuid
from functools import wraps
from typing import Iterable
from urllib.parse import urlparse

import bcrypt
from flask import abort, flash, redirect, request, url_for
from sqlalchemy import and_, or_, select

from .config import now_wib
from .extensions import db_session, get_auth_user
from .models import ActivityLog, FieldReport, Nks, NksAssignment, Notification, ProblemResume, Sampel, User


class TilikAuthorizationError(PermissionError):
    """Raised when an actor lacks role or NKS assignment authorization."""


def verify_laravel_password(plain_password: str, stored_hash: str) -> bool:
    """Verify Laravel $2y$ bcrypt hashes alongside standard $2b$/$2a$ hashes."""
    if not plain_password or not stored_hash:
        return False
    normalized = stored_hash
    if normalized.startswith("$2y$") or normalized.startswith("$2a$"):
        normalized = "$2b$" + normalized[4:]
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), normalized.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def hash_password(plain_password: str) -> str:
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def is_safe_redirect_url(target: str | None) -> bool:
    if not target or "\\" in target:
        return False
    parsed = urlparse(target)
    return (
        parsed.scheme == ""
        and parsed.netloc == ""
        and target.startswith("/tilik")
        and not target.startswith("//")
    )


def safe_referrer_redirect(fallback_url: str) -> str:
    referrer = (request.referrer or "").strip()
    if not referrer or "\\" in referrer:
        return fallback_url
    ref = urlparse(referrer)
    host = urlparse(request.host_url)
    if ref.scheme not in {"http", "https"} or ref.netloc != host.netloc:
        return fallback_url
    rel = ref.path + (f"?{ref.query}" if ref.query else "")
    if not is_safe_redirect_url(rel):
        return fallback_url
    return rel


def tilik_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_auth_user()
        if not user:
            flash("Silakan masuk menggunakan akun petugas Anda.", "warning")
            return redirect(url_for("tilik.login", next=request.full_path.rstrip("?")))
        if not user.is_active:
            abort(403, "Akun Anda tidak aktif. Silakan hubungi Admin SPKRT.")
        return fn(*args, **kwargs)

    return wrapper


def role_required(*roles: str):
    allowed = set(roles)

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_auth_user()
            if not user:
                flash("Silakan masuk menggunakan akun petugas Anda.", "warning")
                return redirect(url_for("tilik.login", next=request.full_path.rstrip("?")))
            if not user.is_active:
                abort(403, "Akun Anda tidak aktif. Silakan hubungi Admin SPKRT.")
            if user.role not in allowed:
                abort(403, "Anda tidak memiliki izin akses untuk halaman atau tindakan ini.")
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def nks_accessible_clause(user: User):
    if user.is_global_viewer():
        return True
    active_subq = select(NksAssignment.nks_id).where(
        and_(NksAssignment.user_id == user.id, NksAssignment.is_active.is_(True))
    )
    if user.has_role(User.ROLE_PPL) and user.kode_petugas:
        return or_(Nks.id.in_(active_subq), Nks.ppl_kode == user.kode_petugas)
    return Nks.id.in_(active_subq)


def can_view_nks(user: User, nks: Nks) -> bool:
    if user.is_global_viewer():
        return True
    if user.has_role(User.ROLE_PPL) and user.kode_petugas and nks.ppl_kode == user.kode_petugas:
        return True
    exists = db_session.scalar(
        select(NksAssignment.id).where(
            and_(
                NksAssignment.nks_id == nks.id,
                NksAssignment.user_id == user.id,
                NksAssignment.is_active.is_(True),
            )
        )
    )
    return exists is not None


def can_view_sampel(user: User, sampel: Sampel) -> bool:
    if user.is_global_viewer():
        return True
    if user.has_role(User.ROLE_PPL) and user.kode_petugas and sampel.nks and sampel.nks.ppl_kode == user.kode_petugas:
        return True
    exists = db_session.scalar(
        select(NksAssignment.id).where(
            and_(
                NksAssignment.nks_id == sampel.nks_id,
                NksAssignment.user_id == user.id,
                NksAssignment.is_active.is_(True),
            )
        )
    )
    return exists is not None


def can_update_sampel(user: User, sampel: Sampel) -> bool:
    if user.has_role(User.ROLE_ADMIN):
        return True
    if user.has_role(User.ROLE_OPERATOR):
        role_filter = NksAssignment.ROLE_OPERATOR
    elif user.has_role(User.ROLE_PML):
        role_filter = NksAssignment.ROLE_PML_OPERATOR
    else:
        return False

    exists = db_session.scalar(
        select(NksAssignment.id).where(
            and_(
                NksAssignment.nks_id == sampel.nks_id,
                NksAssignment.user_id == user.id,
                NksAssignment.is_active.is_(True),
                NksAssignment.assignment_role == role_filter,
            )
        )
    )
    return exists is not None


def can_report_position(user: User, sampel: Sampel) -> bool:
    if user.has_role(User.ROLE_ADMIN):
        return True
    if user.has_role([User.ROLE_OPERATOR, User.ROLE_PML]):
        assignment = db_session.scalar(
            select(NksAssignment).where(
                and_(
                    NksAssignment.nks_id == sampel.nks_id,
                    NksAssignment.user_id == user.id,
                    NksAssignment.is_active.is_(True),
                )
            )
        )
        if not assignment:
            return False
        if user.has_role(User.ROLE_PML) and assignment.assignment_role == NksAssignment.ROLE_PML:
            if sampel.posisi == Sampel.POSISI_PENGOLAHAN:
                return False
        return True
    if user.has_role(User.ROLE_PPL):
        if sampel.posisi == Sampel.POSISI_PENGOLAHAN:
            return False
        has_assign = db_session.scalar(
            select(NksAssignment.id).where(
                and_(
                    NksAssignment.nks_id == sampel.nks_id,
                    NksAssignment.user_id == user.id,
                    NksAssignment.is_active.is_(True),
                )
            )
        )
        return bool(has_assign) or bool(user.kode_petugas and sampel.nks and sampel.nks.ppl_kode == user.kode_petugas)
    return False


def field_report_accessible_clause(user: User):
    if user.is_global_viewer():
        return True
    if user.has_role(User.ROLE_PML):
        nks_ids = user.assigned_nks_ids()
        if nks_ids:
            return or_(FieldReport.user_id == user.id, FieldReport.nks_id.in_(nks_ids))
    return FieldReport.user_id == user.id


def problem_resume_accessible_clause(user: User):
    if user.is_global_viewer():
        return True
    nks_subq = select(Nks.id).where(nks_accessible_clause(user))
    return ProblemResume.nks_id.in_(nks_subq)


def log_activity(
    user_id: int | None,
    action: str,
    description: str,
    subject_type: str | None = None,
    subject_id: int | None = None,
    ip_address: str | None = None,
) -> ActivityLog:
    entry = ActivityLog(
        user_id=user_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        description=description,
        ip_address=ip_address,
        created_at=now_wib(),
    )
    db_session.add(entry)
    return entry


def send_system_alert(
    recipients: Iterable[User],
    title: str,
    message: str,
    url: str,
    category: str = "info",
) -> None:
    now = now_wib()
    payload = json.dumps(
        {
            "title": title,
            "message": message,
            "url": url,
            "category": category,
        },
        ensure_ascii=False,
    )
    seen_ids: set[int] = set()
    for user in recipients:
        if not user or user.id in seen_ids:
            continue
        seen_ids.add(user.id)
        db_session.add(
            Notification(
                id=str(uuid.uuid4()),
                type="App\\Notifications\\SystemAlertNotification",
                notifiable_type="App\\Models\\User",
                notifiable_id=user.id,
                data=payload,
                read_at=None,
                created_at=now,
                updated_at=now,
            )
        )


class PrivacyValidationService:
    BLOCKED_MESSAGE = "Data pribadi responden tidak diperbolehkan dimasukkan ke forum."

    _RE_NIK_16 = re.compile(r"(?<!\d)\d{16}(?!\d)")
    _RE_NIK_SPLIT = re.compile(r"(?<!\d)\d{6}[\s\-]\d{6}[\s\-]\d{4}(?!\d)")
    _RE_MOBILE_ID = re.compile(r"(?<!\d)(?:\+?62|0)[\s\-.]?8(?:\d[\s\-.]?){7,11}\d(?!\d)")
    _RE_LANDLINE_ID = re.compile(r"(?<!\d)\(?0[2-9]\d{1,2}\)?[\s\-]\d{6,8}(?!\d)")
    _RE_EXPLICIT_PII = re.compile(
        r"\b(?:nik|no\.?\s*hp|nomor\s*hp|no\.?\s*telp|nama\s*krt|alamat\s*krt)\s*[:=]\s*[^\s,;]{3,}",
        re.IGNORECASE,
    )

    @classmethod
    def contains_personal_data(cls, text: str | None) -> bool:
        if not text:
            return False
        normalized = text.strip()
        if not normalized:
            return False
        if cls._RE_NIK_16.search(normalized):
            return True
        if cls._RE_NIK_SPLIT.search(normalized):
            return True
        if cls._RE_MOBILE_ID.search(normalized):
            return True
        if cls._RE_LANDLINE_ID.search(normalized):
            return True
        if cls._RE_EXPLICIT_PII.search(normalized):
            return True
        return False

    @classmethod
    def find_violating_fields(cls, fields: dict[str, str | None]) -> list[str]:
        violations: list[str] = []
        for key, value in fields.items():
            if isinstance(value, str) and cls.contains_personal_data(value):
                violations.append(key)
        return violations
