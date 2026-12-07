from __future__ import annotations

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as tracking_bp
from ..config import now_wib
from ..extensions import db_session, get_auth_user, paginate_select
from ..models import (
    Answer,
    LogStatus,
    Nks,
    NksAssignment,
    ProblemResume,
    Sampel,
    User,
    preserve_mysql_on_update_timestamps,
)
from ..security import (
    PrivacyValidationService,
    TilikAuthorizationError,
    can_report_position,
    can_update_sampel,
    can_view_nks,
    can_view_sampel,
    nks_accessible_clause,
    role_required,
    safe_referrer_redirect,
    tilik_login_required,
)
from ..services.dashboard_service import DashboardService
from ..services.pdf_service import PdfReportService
from ..services.status_service import StatusTrackingService
from ._helpers import flash_errors, get_or_404, pdf_download_response, save_old_input


@tracking_bp.route("/nks", methods=["GET"])
@tilik_login_required
def nks_index():
    user = get_auth_user()
    search = (request.args.get("search") or "").strip()
    kecamatan = (request.args.get("kecamatan") or "").strip()

    stmt = (
        select(Nks)
        .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
        .order_by(Nks.kode_nks.asc())
    )
    if not user.is_global_viewer():
        stmt = stmt.where(nks_accessible_clause(user))
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))
    if kecamatan:
        stmt = stmt.where(Nks.kecamatan == kecamatan)

    nks_list = paginate_select(stmt, per_page=15, endpoint="tilik.nks_index")
    nks_ids = [n.id for n in nks_list.items]
    counts: dict[int, int] = {}
    if nks_ids:
        rows = db_session.execute(
            select(Sampel.nks_id, func.count(Sampel.id))
            .where(Sampel.nks_id.in_(nks_ids))
            .group_by(Sampel.nks_id)
        ).all()
        counts = {int(r[0]): int(r[1]) for r in rows}
    for n in nks_list.items:
        n.sampels_count = counts.get(n.id, 0)

    kec_stmt = select(Nks.kecamatan).distinct().order_by(Nks.kecamatan.asc())
    if not user.is_global_viewer():
        kec_stmt = kec_stmt.where(nks_accessible_clause(user))
    kecamatans = list(db_session.scalars(kec_stmt).all())

    return render_template(
        "tilik/nks/index.html",
        nks_list=nks_list,
        kecamatans=kecamatans,
        filters={"search": search, "kecamatan": kecamatan},
    )


@tracking_bp.route("/nks/<int:nks_id>", methods=["GET"])
@tilik_login_required
def nks_show(nks_id: int):
    user = get_auth_user()
    nks = db_session.scalar(
        select(Nks)
        .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
        .where(Nks.id == nks_id)
    )
    if not nks:
        abort(404, "Data NKS tidak ditemukan.")
    if not can_view_nks(user, nks):
        abort(403, "Anda tidak memiliki akses ke NKS ini.")

    sampel_stmt = (
        select(Sampel)
        .options(selectinload(Sampel.pemegang), selectinload(Sampel.nks))
        .where(and_(Sampel.nks_id == nks.id, Sampel.is_active.is_(True)))
        .order_by(Sampel.bulan.asc(), Sampel.no_urut_sampel.asc())
    )
    sampels = paginate_select(sampel_stmt, per_page=20, endpoint="tilik.nks_show")
    return render_template("tilik/nks/show.html", nks=nks, sampels=sampels)


@tracking_bp.route("/sampel", methods=["GET"])
@tilik_login_required
def sampel_index():
    user = get_auth_user()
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

    per_page = DashboardService.resolve_per_page(filters.get("per_page", 20), 20)
    stmt = DashboardService.build_sampel_stmt(user, filters)
    if filters.get("sort"):
        stmt = DashboardService.apply_sampel_sort(stmt, filters["sort"], filters.get("dir", "asc"))
    else:
        stmt = stmt.order_by(Sampel.nks_id.asc(), Sampel.bulan.asc(), Sampel.no_urut_sampel.asc())

    sampels = paginate_select(stmt, per_page=per_page, endpoint="tilik.sampel_index")
    filter_options = DashboardService.get_filter_options(user)
    return render_template(
        "tilik/sampel/index.html",
        sampels=sampels,
        filter_options=filter_options,
        filters=filters,
    )


@tracking_bp.route("/sampel/<int:sampel_id>", methods=["GET"])
@tilik_login_required
def sampel_show(sampel_id: int):
    user = get_auth_user()
    sampel = db_session.scalar(
        select(Sampel)
        .options(
            selectinload(Sampel.nks).selectinload(Nks.active_assignments).selectinload(NksAssignment.user),
            selectinload(Sampel.pemegang),
            selectinload(Sampel.replaced_by),
            selectinload(Sampel.warning_confirmer),
            selectinload(Sampel.log_statuses).selectinload(LogStatus.user),
            selectinload(Sampel.problem_resumes).selectinload(ProblemResume.reporter),
        )
        .where(Sampel.id == sampel_id)
    )
    if not sampel:
        abort(404, "Data sampel tidak ditemukan.")
    if not can_view_sampel(user, sampel):
        abort(403, "Anda tidak memiliki akses ke sampel ini.")

    return render_template("tilik/sampel/show.html", sampel=sampel)


@tracking_bp.route("/sampel/<int:sampel_id>/edit", methods=["GET", "POST", "PUT"])
@tilik_login_required
def sampel_edit(sampel_id: int):
    user = get_auth_user()
    sampel = db_session.scalar(
        select(Sampel).options(selectinload(Sampel.nks)).where(Sampel.id == sampel_id)
    )
    if not sampel:
        abort(404, "Data sampel tidak ditemukan.")
    if not can_update_sampel(user, sampel):
        abort(403, "Anda tidak berhak menyunting sampel ini.")

    if request.method == "GET":
        return render_template(
            "tilik/sampel/edit.html",
            sampel=sampel,
            jenis_list=Sampel.JENIS_LIST,
        )

    jenis = (request.form.get("jenis") or "").strip()
    no_urut = (request.form.get("no_urut_sampel") or "").strip()
    errors: list[str] = []

    if jenis not in Sampel.JENIS_LIST:
        errors.append("Jenis sampel wajib dipilih.")
    if not no_urut:
        errors.append("Nomor urut sampel wajib diisi.")
    elif len(no_urut) > 10:
        errors.append("Nomor urut sampel maksimal 10 karakter.")
    else:
        dup = db_session.scalar(
            select(Sampel.id).where(
                and_(
                    Sampel.nks_id == sampel.nks_id,
                    Sampel.bulan == sampel.bulan,
                    Sampel.no_urut_sampel == no_urut,
                    Sampel.id != sampel.id,
                )
            )
        )
        if dup is not None:
            errors.append("Nomor urut sampel sudah digunakan pada NKS dan bulan ini.")

    if errors:
        save_old_input({"jenis": jenis, "no_urut_sampel": no_urut})
        flash_errors(errors)
        return render_template(
            "tilik/sampel/edit.html",
            sampel=sampel,
            jenis_list=Sampel.JENIS_LIST,
        ), 422

    sampel.jenis = jenis
    sampel.no_urut_sampel = no_urut
    sampel.updated_at = now_wib()
    preserve_mysql_on_update_timestamps(sampel, "last_position_at")
    db_session.commit()

    flash("Data sampel berhasil diperbarui.", "status")
    return redirect(url_for("tilik.sampel_show", sampel_id=sampel.id))


@tracking_bp.route("/laporan-posisi", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR, User.ROLE_PPL)
def laporan_posisi():
    user = get_auth_user()

    if request.method == "POST":
        nks_id_raw = (request.form.get("nks_id") or "").strip()
        bulan = (request.form.get("bulan") or "").strip()
        single_no_urut = (request.form.get("no_urut_sampel") or "").strip()
        list_no_urut = [v.strip() for v in request.form.getlist("no_urut_sampel_list[]") if v.strip()]
        if not list_no_urut:
            list_no_urut = [v.strip() for v in request.form.getlist("no_urut_sampel_list") if v.strip()]
        if not list_no_urut and single_no_urut:
            list_no_urut = [single_no_urut]
        list_no_urut = list(dict.fromkeys(list_no_urut))

        posisi_baru = (request.form.get("posisi_baru") or "").strip()
        dilaporkan_oleh = (request.form.get("dilaporkan_oleh") or "").strip()
        keterangan = (request.form.get("keterangan") or "").strip() or None

        errors: list[str] = []
        nks_id: int | None = None
        if not nks_id_raw:
            errors.append("Kode NKS wajib dipilih.")
        else:
            try:
                nks_id = int(nks_id_raw)
                if not db_session.get(Nks, nks_id):
                    errors.append("Kode NKS tidak ditemukan.")
            except ValueError:
                errors.append("Kode NKS tidak ditemukan.")

        if not bulan:
            errors.append("Bulan dokumen wajib dipilih.")
        if not list_no_urut:
            errors.append("Pilih minimal satu nomor urut sampel.")
        if posisi_baru not in Sampel.POSISI_LIST:
            errors.append("Posisi dokumen tidak valid.")
        if keterangan and len(keterangan) > 500:
            errors.append("Keterangan maksimal 500 karakter.")

        for field in PrivacyValidationService.find_violating_fields(
            {"keterangan": keterangan or "", "dilaporkan_oleh": dilaporkan_oleh}
        ):
            errors.append(f"{field}: {PrivacyValidationService.BLOCKED_MESSAGE}")

        if errors:
            save_old_input(
                {
                    "nks_id": nks_id_raw,
                    "bulan": bulan,
                    "no_urut_sampel_list": list_no_urut,
                    "posisi_baru": posisi_baru,
                    "dilaporkan_oleh": dilaporkan_oleh,
                    "keterangan": keterangan or "",
                }
            )
            flash_errors(errors)
            return redirect(url_for("tilik.laporan_posisi", nks_id=nks_id_raw, bulan=bulan))

        sampels = list(
            db_session.scalars(
                select(Sampel)
                .options(selectinload(Sampel.nks))
                .where(
                    and_(
                        Sampel.is_active.is_(True),
                        Sampel.nks_id == nks_id,
                        Sampel.bulan == bulan,
                        Sampel.no_urut_sampel.in_(list_no_urut),
                    )
                )
                .order_by(Sampel.no_urut_sampel.asc())
            ).all()
        )
        if not sampels:
            save_old_input(
                {
                    "nks_id": nks_id_raw,
                    "bulan": bulan,
                    "no_urut_sampel_list": list_no_urut,
                    "posisi_baru": posisi_baru,
                    "dilaporkan_oleh": dilaporkan_oleh,
                    "keterangan": keterangan or "",
                }
            )
            flash_errors(["Kombinasi NKS, Bulan, dan Nomor Urut Sampel tidak ditemukan."])
            return redirect(url_for("tilik.laporan_posisi", nks_id=nks_id_raw, bulan=bulan))

        pelapor = dilaporkan_oleh or user.kode_petugas or user.name

        for s in sampels:
            if not s.nks or not can_view_nks(user, s.nks):
                abort(403, "Anda tidak memiliki hak akses untuk melaporkan posisi sampel pada NKS ini.")

        if user.has_role(User.ROLE_PPL) and posisi_baru == Sampel.POSISI_PENGOLAHAN:
            save_old_input(
                {
                    "nks_id": nks_id_raw,
                    "bulan": bulan,
                    "no_urut_sampel_list": list_no_urut,
                    "posisi_baru": "pml",
                    "dilaporkan_oleh": pelapor,
                    "keterangan": keterangan or "",
                }
            )
            flash_errors(["PPL hanya dapat melaporkan posisi lapangan (Responden, PPL, atau ke PML)."])
            return redirect(url_for("tilik.laporan_posisi", nks_id=nks_id_raw, bulan=bulan))

        locked_samples = [s for s in sampels if not can_report_position(user, s)]
        if locked_samples:
            locked_codes = ", ".join(s.no_urut_sampel for s in locked_samples)
            allowed_codes = [s.no_urut_sampel for s in sampels if can_report_position(user, s)]
            save_old_input(
                {
                    "nks_id": nks_id_raw,
                    "bulan": bulan,
                    "no_urut_sampel_list": allowed_codes,
                    "posisi_baru": posisi_baru,
                    "dilaporkan_oleh": pelapor,
                    "keterangan": keterangan or "",
                }
            )
            flash_errors(
                [
                    f"Sampel {locked_codes} sudah masuk tahap Di Pengolahan (kantor BPS) "
                    f"sehingga tidak dapat diubah lagi oleh {user.role_label()}. "
                    "Silakan pilih sampel lain yang masih berstatus Responden, Di PPL, atau Di PML."
                ]
            )
            return redirect(url_for("tilik.laporan_posisi", nks_id=nks_id_raw, bulan=bulan))

        try:
            for s in sampels:
                StatusTrackingService.report_position(
                    actor=user,
                    sampel=s,
                    posisi_baru=posisi_baru,
                    dilaporkan_oleh=pelapor,
                    keterangan=keterangan,
                    ip_address=request.remote_addr,
                )
            db_session.commit()
        except TilikAuthorizationError as exc:
            db_session.rollback()
            flash_errors([str(exc)])
            return redirect(url_for("tilik.laporan_posisi", nks_id=nks_id_raw, bulan=bulan))

        first = sampels[0]
        posisi_label = Sampel.POSISI_LIST.get(posisi_baru, posisi_baru)
        kode_nks = first.nks.kode_nks if first.nks else "-"
        if len(sampels) == 1:
            msg = (
                f"Posisi sampel {first.no_urut_sampel} (NKS {kode_nks} - {first.bulan}) "
                f"berhasil diperbarui menjadi {posisi_label}."
            )
        else:
            msg = (
                f"Posisi {len(sampels)} sampel (NKS {kode_nks} - {first.bulan}) "
                f"berhasil diperbarui menjadi {posisi_label}."
            )
        flash(msg, "status")
        return redirect(url_for("tilik.laporan_posisi", nks_id=first.nks_id, bulan=first.bulan))

    nks_stmt = (
        select(Nks)
        .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
        .where(Nks.status == "aktif")
        .order_by(Nks.kode_nks.asc())
    )
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(user))
    bulan_stmt = select(Sampel.bulan).distinct().order_by(Sampel.bulan.asc())
    if not user.is_global_viewer():
        bulan_stmt = bulan_stmt.where(Sampel.nks_id.in_(accessible_nks_subq))
    bulans = list(db_session.scalars(bulan_stmt).all()) or ["BL-1", "BL-2", "BL-3"]

    selected_nks_id = request.args.get("nks_id") or (str(nks_list[0].id) if nks_list else "")
    selected_bulan = request.args.get("bulan") or bulans[0]
    selected_no_urut = request.args.get("no_urut_sampel") or request.args.get("no_urut")

    sampel_options: list[Sampel] = []
    allowed_nks_ids = {n.id for n in nks_list}
    try:
        sel_nid_int = int(selected_nks_id) if selected_nks_id else None
    except ValueError:
        sel_nid_int = None

    if sel_nid_int and sel_nid_int in allowed_nks_ids:
        sampel_options = list(
            db_session.scalars(
                select(Sampel)
                .options(selectinload(Sampel.nks), selectinload(Sampel.pemegang))
                .where(
                    and_(
                        Sampel.nks_id == sel_nid_int,
                        Sampel.bulan == selected_bulan,
                        Sampel.is_active.is_(True),
                    )
                )
                .order_by(Sampel.no_urut_sampel.asc())
            ).all()
        )

    log_stmt = (
        select(LogStatus)
        .options(selectinload(LogStatus.sampel).selectinload(Sampel.nks), selectinload(LogStatus.user))
        .order_by(LogStatus.changed_at.desc())
        .limit(8)
    )
    if not user.is_global_viewer():
        accessible_sampel_subq = select(Sampel.id).where(Sampel.nks_id.in_(accessible_nks_subq))
        log_stmt = log_stmt.where(LogStatus.sampel_id.in_(accessible_sampel_subq))
    recent_logs = list(db_session.scalars(log_stmt).all())

    posisi_list = dict(Sampel.POSISI_LIST)
    if user.has_role(User.ROLE_PPL):
        posisi_list.pop(Sampel.POSISI_PENGOLAHAN, None)

    nks_target_pml: dict[str, str] = {}
    for n in nks_list:
        pml_assign = n.supervising_pml_assignment()
        pml_user = pml_assign.user if pml_assign else None
        if pml_user:
            label = f"{pml_user.name} ({pml_user.kode_petugas})" if pml_user.kode_petugas else pml_user.name
        else:
            label = "Belum ditetapkan"
        nks_target_pml[str(n.id)] = label

    sampel_options_json = [
        {
            "no_urut_sampel": s.no_urut_sampel,
            "jenis": s.jenis_label(),
            "posisi": s.posisi,
            "posisi_label": s.posisi_label(),
            "pemegang": s.holder_display(),
            "lama_hari": s.days_at_current_position(),
            "can_report": can_report_position(user, s),
        }
        for s in sampel_options
    ]

    return render_template(
        "tilik/laporan/posisi.html",
        nks_list=nks_list,
        bulans=bulans,
        selected_nks_id=selected_nks_id,
        selected_bulan=selected_bulan,
        selected_no_urut=selected_no_urut,
        sampel_options=sampel_options,
        sampel_options_json=sampel_options_json,
        posisi_list=posisi_list,
        nks_target_pml=nks_target_pml,
        recent_logs=recent_logs,
    )


@tracking_bp.route("/laporan-posisi/sampel-options", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR, User.ROLE_PPL)
def laporan_sampel_options():
    user = get_auth_user()
    try:
        nks_id = int(request.args.get("nks_id", ""))
    except ValueError:
        return jsonify({"message": "Akses NKS ditolak."}), 403
    bulan = (request.args.get("bulan") or "").strip()

    nks = db_session.get(Nks, nks_id)
    if not nks or not can_view_nks(user, nks):
        return jsonify({"message": "Akses NKS ditolak."}), 403

    sampels = list(
        db_session.scalars(
            select(Sampel)
            .options(selectinload(Sampel.nks), selectinload(Sampel.pemegang))
            .where(and_(Sampel.nks_id == nks_id, Sampel.bulan == bulan, Sampel.is_active.is_(True)))
            .order_by(Sampel.no_urut_sampel.asc())
        ).all()
    )
    payload = [
        {
            "id": s.id,
            "no_urut_sampel": s.no_urut_sampel,
            "jenis": s.jenis_label(),
            "posisi": s.posisi,
            "posisi_label": s.posisi_label(),
            "pemegang": s.holder_display(),
            "lama_hari": s.days_at_current_position(),
            "can_report": can_report_position(user, s),
        }
        for s in sampels
    ]
    return jsonify({"sampels": payload})


@tracking_bp.route("/laporan-posisi/<int:sampel_id>/advance", methods=["POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR, User.ROLE_PPL)
def laporan_advance(sampel_id: int):
    user = get_auth_user()
    sampel = db_session.scalar(
        select(Sampel).options(selectinload(Sampel.nks)).where(Sampel.id == sampel_id)
    )
    if not sampel:
        abort(404, "Sampel tidak ditemukan.")
    if not sampel.is_active:
        flash_errors([f"Sampel {sampel.no_urut_sampel} sudah tidak aktif (diganti lewat FPPS) dan tidak dapat dimajukan."])
        return redirect(safe_referrer_redirect(url_for("tilik.dashboard")))
    if not can_report_position(user, sampel):
        abort(403, "Anda tidak memiliki hak akses untuk memajukan posisi sampel pada NKS ini.")

    next_posisi = sampel.next_position()
    if not next_posisi:
        flash(f"Sampel {sampel.no_urut_sampel} sudah berada pada posisi akhir (Di Pengolahan).", "status")
        return redirect(safe_referrer_redirect(url_for("tilik.dashboard")))

    pelapor = user.kode_petugas or user.name
    try:
        log = StatusTrackingService.report_position(
            actor=user,
            sampel=sampel,
            posisi_baru=next_posisi,
            dilaporkan_oleh=pelapor,
            keterangan="Dimajukan satu tahap dari dasbor",
            ip_address=request.remote_addr,
        )
        db_session.commit()
    except TilikAuthorizationError as exc:
        db_session.rollback()
        abort(403, str(exc))
    except ValueError as exc:
        db_session.rollback()
        flash_errors([str(exc)])
        return redirect(safe_referrer_redirect(url_for("tilik.dashboard")))

    kode_nks = sampel.nks.kode_nks if sampel.nks else "-"
    flash(
        f"Sampel {sampel.no_urut_sampel} (NKS {kode_nks} - {sampel.bulan}) dimajukan dari "
        f"{log.posisi_lama_label()} ke {log.posisi_baru_label()}.",
        "status",
    )
    return redirect(safe_referrer_redirect(url_for("tilik.dashboard")))


def _build_history_stmt(user: User):
    stmt = (
        select(LogStatus)
        .options(selectinload(LogStatus.sampel).selectinload(Sampel.nks), selectinload(LogStatus.user))
        .order_by(LogStatus.changed_at.desc())
    )
    if not user.is_global_viewer():
        accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(user))
        accessible_sampel_subq = select(Sampel.id).where(Sampel.nks_id.in_(accessible_nks_subq))
        stmt = stmt.where(LogStatus.sampel_id.in_(accessible_sampel_subq))

    nks_id = (request.args.get("nks_id") or "").strip()
    if nks_id:
        try:
            nid = int(nks_id)
            s_subq = select(Sampel.id).where(Sampel.nks_id == nid)
            stmt = stmt.where(LogStatus.sampel_id.in_(s_subq))
        except ValueError:
            stmt = stmt.where(LogStatus.id == -1)

    bulan = (request.args.get("bulan") or "").strip()
    if bulan:
        s_subq = select(Sampel.id).where(Sampel.bulan == bulan)
        stmt = stmt.where(LogStatus.sampel_id.in_(s_subq))

    posisi_baru = (request.args.get("posisi_baru") or "").strip()
    if posisi_baru:
        stmt = stmt.where(LogStatus.posisi_baru == posisi_baru)

    search = (request.args.get("search") or "").strip()
    if search:
        pattern = f"%{search}%"
        nks_subq = select(Nks.id).where(Nks.kode_nks.ilike(pattern))
        s_subq = select(Sampel.id).where(
            or_(Sampel.no_urut_sampel.ilike(pattern), Sampel.nks_id.in_(nks_subq))
        )
        stmt = stmt.where(
            or_(
                LogStatus.dilaporkan_oleh.ilike(pattern),
                LogStatus.keterangan.ilike(pattern),
                LogStatus.sampel_id.in_(s_subq),
            )
        )
    return stmt


@tracking_bp.route("/laporan-posisi/history", methods=["GET"])
@tilik_login_required
def laporan_history():
    user = get_auth_user()
    stmt = _build_history_stmt(user)
    logs = paginate_select(stmt, per_page=20, endpoint="tilik.laporan_history")

    nks_stmt = select(Nks).order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    filters = {
        k: request.args.get(k, "").strip()
        for k in ("nks_id", "bulan", "posisi_baru", "search")
        if request.args.get(k, "").strip() != ""
    }
    return render_template(
        "tilik/laporan/history.html",
        logs=logs,
        nks_list=nks_list,
        bulans=["BL-1", "BL-2", "BL-3"],
        posisi_list=Sampel.POSISI_LIST,
        filters=filters,
    )


@tracking_bp.route("/laporan-posisi/pdf", methods=["GET"])
@tilik_login_required
def laporan_pdf():
    user = get_auth_user()
    logs = list(db_session.scalars(_build_history_stmt(user).limit(250)).all())
    filters = {k: request.args.get(k, "").strip() for k in ("nks_id", "bulan", "posisi_baru", "search")}
    pdf_bytes, filename = PdfReportService.render_history_pdf(user, logs, filters)
    return pdf_download_response(pdf_bytes, filename)
