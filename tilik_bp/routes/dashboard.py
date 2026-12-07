from __future__ import annotations

from datetime import timedelta
from typing import Any

from flask import current_app, redirect, render_template, request, url_for
from sqlalchemy import and_, func, select
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as dashboard_bp
from ..config import now_wib
from ..extensions import db_session, get_auth_user, paginate_select
from ..models import Nks, NksAssignment, Question, Sampel, User
from ..security import role_required, tilik_login_required
from ..services.dashboard_service import DashboardService
from ..services.webentry_service import WebentryService


def _shared_dashboard_data(user: User) -> dict[str, Any]:
    filters = {
        key: request.args.get(key, "").strip()
        for key in (
            "nks_id",
            "kecamatan",
            "bulan",
            "jenis",
            "posisi",
            "status_diam",
            "pemegang",
            "search",
            "sort",
            "dir",
            "per_page",
        )
        if request.args.get(key) is not None and request.args.get(key, "").strip() != ""
    }

    summary = DashboardService.get_position_summary(user, filters)
    filter_options = DashboardService.get_filter_options(user)

    per_page = DashboardService.resolve_per_page(filters.get("per_page", 15), 15)
    sampel_stmt = DashboardService.build_sampel_stmt(user, filters)
    sampel_stmt = DashboardService.apply_sampel_sort(
        sampel_stmt, filters.get("sort", "lama"), filters.get("dir", "asc")
    )
    sampels = paginate_select(
        sampel_stmt,
        per_page=per_page,
        endpoint=request.endpoint,
        fragment="daftar-sampel",
    )

    selected_nks = None
    if filters.get("nks_id"):
        try:
            nid = int(filters["nks_id"])
            allowed_ids = {n.id for n in filter_options["nks"]}
            if user.is_global_viewer() or nid in allowed_ids:
                selected_nks = db_session.scalar(
                    select(Nks)
                    .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
                    .where(Nks.id == nid)
                )
        except (TypeError, ValueError):
            selected_nks = None

    return {
        "user": user,
        "filters": filters,
        "summary": summary,
        "filter_options": filter_options,
        "sampels": sampels,
        "selected_nks": selected_nks,
    }


@dashboard_bp.route("/dashboard", methods=["GET"])
@tilik_login_required
def dashboard():
    user = get_auth_user()
    return redirect(url_for(user.dashboard_endpoint()))


@dashboard_bp.route("/admin/dashboard", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_dashboard():
    user = get_auth_user()
    data = _shared_dashboard_data(user)
    data["total_users"] = int(
        db_session.scalar(select(func.count(User.id)).where(User.is_active.is_(True))) or 0
    )
    data["total_nks"] = int(
        db_session.scalar(select(func.count(Nks.id)).where(Nks.status == "aktif")) or 0
    )
    data["pending_forum_count"] = int(
        db_session.scalar(
            select(func.count(Question.id)).where(
                Question.status.in_(
                    [Question.STATUS_MENUNGGU_JAWABAN, Question.STATUS_MENUNGGU_VALIDASI]
                )
            )
        )
        or 0
    )
    return render_template("tilik/dashboard/admin.html", **data)


@dashboard_bp.route("/supervisor/dashboard", methods=["GET"])
@role_required(User.ROLE_SUPERVISOR)
def supervisor_dashboard():
    user = get_auth_user()
    data = _shared_dashboard_data(user)
    threshold = now_wib() - timedelta(days=3)
    data["stalled_list"] = list(
        db_session.scalars(
            select(Sampel)
            .options(selectinload(Sampel.nks), selectinload(Sampel.pemegang))
            .where(and_(Sampel.is_active.is_(True), Sampel.last_position_at < threshold))
            .order_by(Sampel.last_position_at.asc())
            .limit(8)
        ).all()
    )
    return render_template("tilik/dashboard/supervisor.html", **data)


@dashboard_bp.route("/pj/dashboard", methods=["GET"])
@role_required(User.ROLE_PJ_SPKRT)
def pj_dashboard():
    user = get_auth_user()
    data = _shared_dashboard_data(user)
    data["pending_validation_questions"] = list(
        db_session.scalars(
            select(Question)
            .options(
                selectinload(Question.user),
                selectinload(Question.nks),
                selectinload(Question.answers),
            )
            .where(Question.status == Question.STATUS_MENUNGGU_VALIDASI)
            .order_by(Question.created_at.desc())
            .limit(10)
        ).all()
    )
    data["pending_validation_count"] = int(
        db_session.scalar(
            select(func.count(Question.id)).where(Question.status == Question.STATUS_MENUNGGU_VALIDASI)
        )
        or 0
    )
    data["unanswered_count"] = int(
        db_session.scalar(
            select(func.count(Question.id)).where(Question.status == Question.STATUS_MENUNGGU_JAWABAN)
        )
        or 0
    )
    data["validated_count"] = int(
        db_session.scalar(
            select(func.count(Question.id)).where(Question.status == Question.STATUS_TERVALIDASI)
        )
        or 0
    )
    return render_template("tilik/dashboard/pj.html", **data)


@dashboard_bp.route("/pml/dashboard", methods=["GET"])
@role_required(User.ROLE_PML)
def pml_dashboard():
    user = get_auth_user()
    data = _shared_dashboard_data(user)
    data["my_assignments"] = list(
        db_session.scalars(
            select(NksAssignment)
            .options(selectinload(NksAssignment.nks))
            .join(Nks, NksAssignment.nks_id == Nks.id)
            .where(and_(NksAssignment.user_id == user.id, NksAssignment.is_active.is_(True)))
            .order_by(Nks.kode_nks.asc())
        ).all()
    )
    return render_template("tilik/dashboard/pml.html", **data)


@dashboard_bp.route("/operator/dashboard", methods=["GET"])
@role_required(User.ROLE_OPERATOR)
def operator_dashboard():
    user = get_auth_user()
    data = _shared_dashboard_data(user)
    data["my_assignments"] = list(
        db_session.scalars(
            select(NksAssignment)
            .options(selectinload(NksAssignment.nks))
            .join(Nks, NksAssignment.nks_id == Nks.id)
            .where(and_(NksAssignment.user_id == user.id, NksAssignment.is_active.is_(True)))
            .order_by(Nks.kode_nks.asc())
        ).all()
    )
    data["operator_monitoring"] = WebentryService.get_operator_monitoring(
        user, 10, {}, endpoint="tilik.operator_dashboard"
    )
    data["webentry_integrated"] = WebentryService.is_integrated(current_app.config)
    return render_template("tilik/dashboard/operator.html", **data)
