from __future__ import annotations

import hashlib

from flask import render_template, request, url_for
from sqlalchemy import and_, func, select

from .blueprint import tilik_bp
from .config import PACKAGE_DIR, format_id_datetime, is_pre_january_field_only
from .extensions import db_session, get_auth_user, init_tilik_extensions
from .models import (
    Answer,
    DocumentBatch,
    FieldReport,
    IncidentReport,
    NksAssignment,
    Notification,
    ProblemResume,
    Question,
    Sampel,
    User,
)
from . import routes as _tilik_routes  # noqa: F401
from .routes._helpers import get_old_input, media_version_token
from .security import can_report_position, can_update_sampel, can_view_nks, can_view_sampel


def _build_static_hashes() -> dict[str, str]:
    static_root = PACKAGE_DIR / "static"
    hashes: dict[str, str] = {}
    if not static_root.is_dir():
        return hashes
    for file_path in static_root.rglob("*"):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(static_root).as_posix()
        if rel.startswith("build/assets/"):
            continue
        hashes[rel] = hashlib.sha256(file_path.read_bytes()).hexdigest()[:8]
    return hashes


_STATIC_HASHES = _build_static_hashes()


@tilik_bp.record_once
def _on_register(state):
    init_tilik_extensions(state.app)


@tilik_bp.app_template_filter("id_dt")
def _id_dt_filter(value, style: str = "full") -> str:
    return format_id_datetime(value, style)


@tilik_bp.app_template_filter("media_v")
def _media_v_filter(rel_path: str | None) -> str | None:
    return media_version_token(rel_path)


@tilik_bp.url_defaults
def _add_static_version(endpoint: str, values: dict) -> None:
    if endpoint == "tilik.static" and "v" not in values:
        filename = str(values.get("filename") or "").lstrip("/")
        if filename in _STATIC_HASHES:
            values["v"] = _STATIC_HASHES[filename]


@tilik_bp.after_request
def _apply_static_cache_headers(response):
    if request.endpoint == "tilik.static" and response.status_code == 200:
        # Remove session Vary so CDN/browser cache can reuse static files across users.
        response.vary.discard("Cookie")
        filename = str((request.view_args or {}).get("filename") or "").lstrip("/")
        if filename.startswith("build/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=604800, stale-while-revalidate=86400"
    return response


@tilik_bp.context_processor
def _inject_tilik_context():
    user = get_auth_user()
    unread_notifications: list[Notification] = []
    unread_count = 0
    pending_validation_count = 0

    if user:
        unread_notifications = list(
            db_session.scalars(
                select(Notification)
                .where(
                    and_(
                        Notification.notifiable_id == user.id,
                        Notification.notifiable_type == "App\\Models\\User",
                        Notification.read_at.is_(None),
                    )
                )
                .order_by(Notification.created_at.desc())
                .limit(8)
            ).all()
        )
        if len(unread_notifications) < 8:
            unread_count = len(unread_notifications)
        else:
            unread_count = int(
                db_session.scalar(
                    select(func.count(Notification.id)).where(
                        and_(
                            Notification.notifiable_id == user.id,
                            Notification.notifiable_type == "App\\Models\\User",
                            Notification.read_at.is_(None),
                        )
                    )
                )
                or 0
            )
        if user.has_role([User.ROLE_PJ_SPKRT, User.ROLE_ADMIN]):
            pending_validation_count = int(
                db_session.scalar(
                    select(func.count(Question.id)).where(
                        Question.status == Question.STATUS_MENUNGGU_VALIDASI
                    )
                )
                or 0
            )

    def url_with_query(endpoint: str | None = None, **updates) -> str:
        target_endpoint = endpoint or (request.endpoint or "tilik.dashboard")
        params: dict = {}
        if endpoint is None or endpoint == request.endpoint:
            params.update(request.view_args or {})
        params.update(request.args.to_dict(flat=True))
        for k, v in updates.items():
            if v is None or v == "":
                params.pop(k, None)
            else:
                params[k] = v
        return url_for(target_endpoint, **params)

    def is_route(*prefixes: str) -> bool:
        ep = request.endpoint or ""
        return any(ep == p or (p.endswith("*") and ep.startswith(p[:-1])) for p in prefixes)

    old_data = get_old_input()

    def old_val(key: str, default=None):
        return old_data.get(key, default)

    return {
        "tilik_user": user,
        "pre_january_mode": is_pre_january_field_only(),
        "unread_notifications": unread_notifications,
        "unread_count": unread_count,
        "pending_validation_count": pending_validation_count,
        "url_with_query": url_with_query,
        "is_route": is_route,
        "old": old_val,
        "can_view_nks": can_view_nks,
        "can_view_sampel": can_view_sampel,
        "can_update_sampel": can_update_sampel,
        "can_report_position": can_report_position,
        "Sampel": Sampel,
        "DocumentBatch": DocumentBatch,
        "ProblemResume": ProblemResume,
        "IncidentReport": IncidentReport,
        "FieldReport": FieldReport,
        "Question": Question,
        "Answer": Answer,
        "NksAssignment": NksAssignment,
        "UserModel": User,
    }


@tilik_bp.errorhandler(403)
def _handle_403(err):
    return (
        render_template(
            "tilik/errors/error.html",
            code=403,
            title="Akses Ditolak",
            message=getattr(err, "description", None)
            or "Anda tidak memiliki izin akses untuk membuka halaman atau tindakan ini.",
        ),
        403,
    )


@tilik_bp.errorhandler(404)
def _handle_404(err):
    return (
        render_template(
            "tilik/errors/error.html",
            code=404,
            title="Data Tidak Ditemukan",
            message=getattr(err, "description", None)
            or "Halaman atau data yang diminta tidak tersedia.",
        ),
        404,
    )


@tilik_bp.errorhandler(413)
def _handle_413(err):
    return (
        render_template(
            "tilik/errors/error.html",
            code=413,
            title="Ukuran File Terlalu Besar",
            message="Total ukuran berkas yang diunggah melebihi batas maksimum server (35 MB). "
            "Silakan pilih foto berukuran lebih kecil atau unggah satu per satu.",
        ),
        413,
    )


__all__ = ["tilik_bp"]
