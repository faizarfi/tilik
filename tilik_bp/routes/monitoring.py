from __future__ import annotations

from typing import Any

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as monitoring_bp
from ..config import now_wib
from ..extensions import Pagination, db_session, get_auth_user, paginate_select
from ..models import DocumentBatch, Nks, NksAssignment, ProblemResume, Sampel, User
from ..security import (
    PrivacyValidationService,
    TilikAuthorizationError,
    can_view_nks,
    log_activity,
    nks_accessible_clause,
    problem_resume_accessible_clause,
    role_required,
)
from ..services.dashboard_service import DashboardService
from ..services.pdf_service import PdfReportService
from ..services.resume_service import ResumeProblemService
from ..services.webentry_service import WebentryService
from ._helpers import (
    flash_errors,
    get_or_404,
    pdf_download_response,
    private_bytes_response,
    save_old_input,
    validate_uploaded_image,
)


@monitoring_bp.route("/monitoring", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def monitoring_index():
    user = get_auth_user()
    tab = (request.args.get("tab") or "tertahan").strip()
    if tab not in {"tertahan", "kecamatan", "ppl", "pml", "operator"}:
        tab = "tertahan"

    filters = {
        k: request.args.get(k, "").strip()
        for k in ("kecamatan", "nks_id", "bulan", "posisi", "search", "per_page")
        if request.args.get(k, "").strip() != ""
    }
    per_page = DashboardService.resolve_per_page(filters.get("per_page", 15), 15)

    stalled_filters = dict(filters)
    stalled_filters["status_diam"] = "tertahan"
    stalled_stmt = DashboardService.build_sampel_stmt(user, stalled_filters).order_by(
        Sampel.last_position_at.asc()
    )
    stalled_samples = paginate_select(
        stalled_stmt,
        per_page=per_page,
        page_param="tertahan_page",
        endpoint="tilik.monitoring_index",
    )

    ppl_monitoring = WebentryService.get_ppl_monitoring(
        user, per_page, filters, endpoint="tilik.monitoring_index"
    )
    pml_monitoring = WebentryService.get_pml_monitoring(
        user, per_page, filters, endpoint="tilik.monitoring_index"
    )
    operator_monitoring = WebentryService.get_operator_monitoring(
        user, per_page, filters, endpoint="tilik.monitoring_index"
    )
    weekly_summary = WebentryService.get_weekly_quality_summary(user)
    kecamatan_summary = WebentryService.get_kecamatan_summary(user, filters)
    filter_options = DashboardService.get_filter_options(user)

    return render_template(
        "tilik/monitoring/index.html",
        tab=tab,
        filters=filters,
        filter_options=filter_options,
        stalled_samples=stalled_samples,
        kecamatan_summary=kecamatan_summary,
        ppl_monitoring=ppl_monitoring,
        pml_monitoring=pml_monitoring,
        operator_monitoring=operator_monitoring,
        weekly_summary=weekly_summary,
        webentry_integrated=WebentryService.is_integrated(current_app.config),
    )


@monitoring_bp.route("/monitoring/pdf", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def monitoring_pdf():
    user = get_auth_user()
    filters = {
        k: request.args.get(k, "").strip()
        for k in ("kecamatan", "nks_id", "bulan", "search")
        if request.args.get(k, "").strip() != ""
    }
    pdf_bytes, filename = PdfReportService.render_monitoring_pdf(
        user,
        {
            "weekly_summary": WebentryService.get_weekly_quality_summary(user),
            "kecamatan_summary": WebentryService.get_kecamatan_summary(user, filters),
            "operator_rows": WebentryService.get_operator_monitoring(user, 100, filters).items,
        },
    )
    return pdf_download_response(pdf_bytes, filename)


@monitoring_bp.route("/monitoring/pengolahan", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def monitoring_pengolahan():
    user = get_auth_user()
    filters = {
        k: request.args.get(k, "").strip()
        for k in ("kecamatan", "nks_id", "search", "per_page")
        if request.args.get(k, "").strip() != ""
    }
    per_page = DashboardService.resolve_per_page(filters.get("per_page", 15), 15)
    operator_monitoring = WebentryService.get_operator_monitoring(
        user, per_page, filters, endpoint="tilik.monitoring_pengolahan"
    )
    dok_filters = dict(filters)
    dok_filters["posisi"] = Sampel.POSISI_PENGOLAHAN
    dok_stmt = DashboardService.build_sampel_stmt(user, dok_filters).order_by(
        Sampel.last_position_at.desc()
    )
    dokumen_pengolahan = paginate_select(
        dok_stmt, per_page=per_page, endpoint="tilik.monitoring_pengolahan"
    )
    return render_template(
        "tilik/monitoring/pengolahan.html",
        filters=filters,
        filter_options=DashboardService.get_filter_options(user),
        operator_monitoring=operator_monitoring,
        dokumen_pengolahan=dokumen_pengolahan,
        webentry_integrated=WebentryService.is_integrated(current_app.config),
    )


@monitoring_bp.route("/resume-masalah", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def resume_index():
    user = get_auth_user()

    if request.method == "POST":
        if not user.has_role([User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR]):
            abort(403, "Anda tidak memiliki izin mencatat resume masalah.")

        sampel_id_raw = (request.form.get("sampel_id") or "").strip()
        kategori = (request.form.get("kategori") or "").strip()
        uraian = (request.form.get("uraian_masalah") or "").strip()

        errors: list[str] = []
        sampel: Sampel | None = None
        if not sampel_id_raw:
            errors.append("Sampel dokumen wajib dipilih.")
        else:
            try:
                sampel = db_session.scalar(
                    select(Sampel)
                    .options(
                        selectinload(Sampel.nks)
                        .selectinload(Nks.active_assignments)
                        .selectinload(NksAssignment.user)
                    )
                    .where(and_(Sampel.id == int(sampel_id_raw), Sampel.is_active.is_(True)))
                )
            except ValueError:
                sampel = None
            if not sampel:
                errors.append("Sampel tidak ditemukan.")

        if not kategori:
            errors.append("Kategori masalah wajib dipilih.")
        elif kategori not in ProblemResume.KATEGORI_LIST:
            errors.append("Kategori masalah tidak valid.")

        if not uraian:
            errors.append("Uraian masalah wajib diisi.")
        elif len(uraian) < 8:
            errors.append("Uraian masalah minimal 8 karakter.")
        elif len(uraian) > 2000:
            errors.append("Uraian masalah maksimal 2000 karakter.")

        if PrivacyValidationService.contains_personal_data(uraian):
            errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

        if errors or not sampel:
            save_old_input(
                {"sampel_id": sampel_id_raw, "kategori": kategori, "uraian_masalah": uraian}
            )
            flash_errors(errors)
            return redirect(url_for("tilik.resume_index"))

        try:
            ResumeProblemService.create_resume(
                actor=user,
                sampel=sampel,
                kategori=kategori,
                uraian_masalah=uraian,
                ip_address=request.remote_addr,
            )
        except TilikAuthorizationError as exc:
            db_session.rollback()
            abort(403, str(exc))

        kode_nks = sampel.nks.kode_nks if sampel.nks else "-"
        flash(
            f"Resume masalah untuk NKS {kode_nks} sampel {sampel.no_urut_sampel} berhasil dicatat.",
            "status",
        )
        return redirect(url_for("tilik.resume_index"))

    clause = problem_resume_accessible_clause(user)
    stmt = (
        select(ProblemResume)
        .options(
            selectinload(ProblemResume.sampel),
            selectinload(ProblemResume.nks),
            selectinload(ProblemResume.reporter),
            selectinload(ProblemResume.pml_confirmer),
            selectinload(ProblemResume.resolver),
        )
        .where(clause)
        .order_by(ProblemResume.created_at.desc(), ProblemResume.id.desc())
    )

    status = (request.args.get("status") or "").strip()
    kategori = (request.args.get("kategori") or "").strip()
    nks_id = (request.args.get("nks_id") or "").strip()
    if status:
        stmt = stmt.where(ProblemResume.status == status)
    if kategori:
        stmt = stmt.where(ProblemResume.kategori == kategori)
    if nks_id:
        try:
            stmt = stmt.where(ProblemResume.nks_id == int(nks_id))
        except ValueError:
            stmt = stmt.where(ProblemResume.id == -1)

    resumes = paginate_select(stmt, per_page=15, endpoint="tilik.resume_index")

    sampel_stmt = (
        select(Sampel)
        .options(selectinload(Sampel.nks))
        .where(Sampel.is_active.is_(True))
        .order_by(Sampel.nks_id.asc(), Sampel.bulan.asc(), Sampel.no_urut_sampel.asc())
    )
    if not user.is_global_viewer():
        accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(user))
        sampel_stmt = sampel_stmt.where(Sampel.nks_id.in_(accessible_nks_subq))
    sampel_options = list(db_session.scalars(sampel_stmt).all())

    nks_stmt = select(Nks).order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    pml_total = int(
        db_session.scalar(
            select(func.count(ProblemResume.id)).where(
                and_(clause, ProblemResume.pml_confirmed_at.is_not(None))
            )
        )
        or 0
    )
    pml_on_time = int(
        db_session.scalar(
            select(func.count(ProblemResume.id)).where(
                and_(clause, ProblemResume.within_one_workday.is_(True))
            )
        )
        or 0
    )

    return render_template(
        "tilik/resume/index.html",
        resumes=resumes,
        sampel_options=sampel_options,
        nks_list=nks_list,
        kategori_list=ProblemResume.KATEGORI_LIST,
        status_list=ProblemResume.STATUS_LIST,
        filters={"status": status, "kategori": kategori, "nks_id": nks_id},
        pml_sla_stats={
            "total": pml_total,
            "on_time": pml_on_time,
            "percent": round((pml_on_time / pml_total) * 100, 1) if pml_total > 0 else None,
        },
    )


@monitoring_bp.route("/resume-masalah/<int:resume_id>/confirm-pml", methods=["POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML)
def resume_confirm_pml(resume_id: int):
    user = get_auth_user()
    resume = db_session.scalar(
        select(ProblemResume)
        .options(selectinload(ProblemResume.nks), selectinload(ProblemResume.sampel), selectinload(ProblemResume.reporter))
        .where(ProblemResume.id == resume_id)
    )
    if not resume:
        abort(404, "Resume masalah tidak ditemukan.")

    note = (request.form.get("pml_confirmation_note") or "").strip()
    errors: list[str] = []
    if not note:
        errors.append("Catatan konfirmasi lapangan PML wajib diisi.")
    elif len(note) < 5:
        errors.append("Catatan konfirmasi minimal 5 karakter.")
    elif len(note) > 1500:
        errors.append("Catatan konfirmasi maksimal 1500 karakter.")
    if PrivacyValidationService.contains_personal_data(note):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    if errors:
        flash_errors(errors)
        return redirect(url_for("tilik.resume_index"))

    try:
        ResumeProblemService.confirm_by_pml(
            actor=user,
            resume=resume,
            note=note,
            ip_address=request.remote_addr,
        )
    except TilikAuthorizationError as exc:
        db_session.rollback()
        abort(403, str(exc))

    flash("Konfirmasi lapangan PML berhasil disimpan.", "status")
    return redirect(url_for("tilik.resume_index"))


@monitoring_bp.route("/resume-masalah/<int:resume_id>/resolve", methods=["POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR)
def resume_resolve(resume_id: int):
    user = get_auth_user()
    resume = db_session.scalar(
        select(ProblemResume)
        .options(selectinload(ProblemResume.sampel))
        .where(ProblemResume.id == resume_id)
    )
    if not resume:
        abort(404, "Resume masalah tidak ditemukan.")

    note = (request.form.get("resolution_note") or "").strip()
    errors: list[str] = []
    if not note:
        errors.append("Catatan penyelesaian atau sumber koreksi wajib diisi.")
    elif len(note) < 5:
        errors.append("Catatan minimal 5 karakter.")
    elif len(note) > 1500:
        errors.append("Catatan maksimal 1500 karakter.")
    if PrivacyValidationService.contains_personal_data(note):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    if errors:
        flash_errors(errors)
        return redirect(url_for("tilik.resume_index"))

    try:
        ResumeProblemService.resolve_resume(
            actor=user,
            resume=resume,
            note=note,
            ip_address=request.remote_addr,
        )
    except TilikAuthorizationError as exc:
        db_session.rollback()
        abort(403, str(exc))

    flash("Resume masalah / konfirmasi warning berhasil diselesaikan.", "status")
    return redirect(url_for("tilik.resume_index"))


def _build_batch_collection(
    user: User,
    selected_bulan: str,
    kecamatan: str | None,
    *,
    paginate: bool,
    status: str | None = None,
    search: str | None = None,
):
    stmt = (
        select(Nks)
        .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
        .where(Nks.status == "aktif")
        .order_by(Nks.kode_nks.asc())
    )
    if not user.is_global_viewer():
        stmt = stmt.where(nks_accessible_clause(user))
    if kecamatan:
        stmt = stmt.where(Nks.kecamatan == kecamatan)
    if search:
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))

    if status == "belum_diisi":
        existing_nks_subq = select(DocumentBatch.nks_id).where(DocumentBatch.bulan == selected_bulan)
        stmt = stmt.where(~Nks.id.in_(existing_nks_subq))
    elif status and status in DocumentBatch.STATUS_LIST:
        matching_nks_subq = select(DocumentBatch.nks_id).where(
            and_(DocumentBatch.bulan == selected_bulan, DocumentBatch.status == status)
        )
        stmt = stmt.where(Nks.id.in_(matching_nks_subq))

    if paginate:
        result: Pagination = paginate_select(stmt, per_page=15, endpoint="tilik.batch_index")
        items = result.items
    else:
        items = list(db_session.scalars(stmt).all())
        result = items  # type: ignore[assignment]

    nks_ids = [n.id for n in items]
    sampels_by_nks: dict[int, list[Sampel]] = {}
    batches_by_nks: dict[int, DocumentBatch] = {}
    if nks_ids:
        for s in db_session.scalars(
            select(Sampel).where(
                and_(Sampel.is_active.is_(True), Sampel.nks_id.in_(nks_ids), Sampel.bulan == selected_bulan)
            )
        ).all():
            sampels_by_nks.setdefault(s.nks_id, []).append(s)

        for b in db_session.scalars(
            select(DocumentBatch)
            .options(selectinload(DocumentBatch.checker))
            .where(and_(DocumentBatch.nks_id.in_(nks_ids), DocumentBatch.bulan == selected_bulan))
        ).all():
            batches_by_nks[b.nks_id] = b

    for nks in items:
        docs = sampels_by_nks.get(nks.id, [])
        nks.batch_total_active = len(docs)
        nks.batch_in_pengolahan = sum(1 for d in docs if d.posisi == Sampel.POSISI_PENGOLAHAN)
        nks.batch_in_pml = sum(1 for d in docs if d.posisi == Sampel.POSISI_PML)
        nks.batch_record = batches_by_nks.get(nks.id)

    return result


@monitoring_bp.route("/batch", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def batch_index():
    user = get_auth_user()

    if request.method == "POST":
        if not user.has_role([User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_OPERATOR]):
            abort(403, "Anda tidak memiliki izin memperbarui kelengkapan batch.")

        nks_id_raw = (request.form.get("nks_id") or "").strip()
        bulan = (request.form.get("bulan") or "").strip()
        status_val = (request.form.get("status") or "").strip()
        catatan = (request.form.get("catatan") or "").strip() or None
        foto_bukti = request.files.get("foto_bukti")
        has_photo = bool(foto_bukti and foto_bukti.filename)
        konfirmasi_pii = request.form.get("konfirmasi_tanpa_pii") in {"1", "true", "on", "yes"}

        errors: list[str] = []
        nks: Nks | None = None
        if not nks_id_raw:
            errors.append("NKS wajib dipilih.")
        else:
            try:
                nks = db_session.get(Nks, int(nks_id_raw))
            except ValueError:
                nks = None
            if not nks:
                errors.append("NKS tidak ditemukan.")

        if not bulan:
            errors.append("Bulan wajib dipilih.")
        if status_val not in DocumentBatch.STATUS_LIST:
            errors.append("Status batch tidak valid.")
        if catatan and len(catatan) > 500:
            errors.append("Catatan maksimal 500 karakter.")
        if PrivacyValidationService.contains_personal_data(catatan):
            errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

        if has_photo:
            ok, err_msg = validate_uploaded_image(foto_bukti, field_label="Lampiran foto bukti", max_mb=15)
            if not ok and err_msg:
                errors.append(err_msg)
            if not konfirmasi_pii:
                errors.append("Centang pernyataan bahwa foto tidak menampilkan data pribadi responden.")

        if errors or not nks:
            flash_errors(errors)
            return redirect(url_for("tilik.batch_index", bulan=bulan or "BL-1"))

        if not can_view_nks(user, nks):
            abort(403, "Anda tidak memiliki akses ke NKS ini.")

        now = now_wib()
        db_session.scalar(select(Nks.id).where(Nks.id == nks.id).with_for_update())
        existing = db_session.scalar(
            select(DocumentBatch).where(
                and_(DocumentBatch.nks_id == nks.id, DocumentBatch.bulan == bulan)
            )
        )

        old_proof_path = existing.proof_pdf_path if existing else None
        proof_path = old_proof_path
        proof_uploaded_at = existing.proof_uploaded_at if existing else None
        new_proof_path: str | None = None
        if has_photo and foto_bukti:
            new_proof_path = PdfReportService.convert_photo_to_pdf(
                photo=foto_bukti,
                meta={
                    "judul": "Bukti Serah Terima / Kelengkapan Batch",
                    "jenis": DocumentBatch.STATUS_LIST.get(status_val, status_val),
                    "nks": f"NKS {nks.kode_nks} ({nks.kecamatan}) · {bulan}",
                    "keterangan": catatan or "Lampiran foto map batch non-responden",
                    "petugas": f"{user.name} ({user.role_label()})",
                },
                directory="proofs/batches",
                old_path=None,
            )
            proof_path = new_proof_path
            proof_uploaded_at = now

        try:
            if existing:
                batch = existing
                batch.status = status_val
                batch.catatan = catatan
                batch.checked_by = user.id
                batch.checked_at = now
                batch.proof_pdf_path = proof_path
                batch.proof_uploaded_at = proof_uploaded_at
                batch.updated_at = now
            else:
                batch = DocumentBatch(
                    nks_id=nks.id,
                    bulan=bulan,
                    status=status_val,
                    catatan=catatan,
                    proof_pdf_path=proof_path,
                    proof_uploaded_at=proof_uploaded_at,
                    checked_by=user.id,
                    checked_at=now,
                    created_at=now,
                    updated_at=now,
                )
                db_session.add(batch)
                db_session.flush()

            log_activity(
                user_id=user.id,
                action="batch.updated",
                subject_type="App\\Models\\DocumentBatch",
                subject_id=batch.id,
                description=(
                    f"Status batch NKS {nks.kode_nks} ({bulan}) diubah menjadi {batch.status_label()}"
                    + (" dengan bukti PDF." if has_photo else "")
                ),
                ip_address=request.remote_addr,
            )
            db_session.commit()
        except IntegrityError:
            db_session.rollback()
            if new_proof_path:
                PdfReportService.delete_private_file(new_proof_path)
            flash_errors(["Status batch bentrok dengan penyimpanan bersamaan. Silakan coba simpan ulang."])
            return redirect(url_for("tilik.batch_index", bulan=bulan))
        except Exception:
            db_session.rollback()
            if new_proof_path:
                PdfReportService.delete_private_file(new_proof_path)
            raise

        if new_proof_path and old_proof_path and old_proof_path != new_proof_path:
            PdfReportService.delete_private_file(old_proof_path)

        flash(
            f"Status kelengkapan batch NKS {nks.kode_nks} ({bulan}) diperbarui menjadi {batch.status_label()}.",
            "status",
        )
        return redirect(url_for("tilik.batch_index", bulan=bulan))

    selected_bulan = (request.args.get("bulan") or "BL-1").strip() or "BL-1"
    kecamatan = (request.args.get("kecamatan") or "").strip() or None
    status_filter = (request.args.get("status") or "").strip() or None
    search = (request.args.get("search") or "").strip() or None
    bulans = ["BL-1", "BL-2", "BL-3"]

    nks_list = _build_batch_collection(
        user, selected_bulan, kecamatan, paginate=True, status=status_filter, search=search
    )
    kec_stmt = select(Nks.kecamatan).distinct().order_by(Nks.kecamatan.asc())
    if not user.is_global_viewer():
        kec_stmt = kec_stmt.where(nks_accessible_clause(user))
    kecamatans = list(db_session.scalars(kec_stmt).all())

    return render_template(
        "tilik/batch/index.html",
        nks_list=nks_list,
        bulans=bulans,
        selected_bulan=selected_bulan,
        kecamatans=kecamatans,
        status_list=DocumentBatch.STATUS_LIST,
        filters={
            "bulan": selected_bulan,
            "kecamatan": kecamatan or "",
            "status": status_filter or "",
            "search": search or "",
        },
    )


@monitoring_bp.route("/batch/pdf", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def batch_pdf():
    user = get_auth_user()
    selected_bulan = (request.args.get("bulan") or "BL-1").strip() or "BL-1"
    kecamatan = (request.args.get("kecamatan") or "").strip() or None
    status_filter = (request.args.get("status") or "").strip() or None
    search = (request.args.get("search") or "").strip() or None

    rows = _build_batch_collection(
        user, selected_bulan, kecamatan, paginate=False, status=status_filter, search=search
    )
    pdf_bytes, filename = PdfReportService.render_batch_pdf(user, selected_bulan, kecamatan, rows)
    return pdf_download_response(pdf_bytes, filename)


@monitoring_bp.route("/batch/<int:batch_id>/proof-pdf", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_OPERATOR)
def batch_proof(batch_id: int):
    user = get_auth_user()
    batch = db_session.scalar(
        select(DocumentBatch).options(selectinload(DocumentBatch.nks)).where(DocumentBatch.id == batch_id)
    )
    if not batch:
        abort(404, "Data batch tidak ditemukan.")
    if not batch.nks or not can_view_nks(user, batch.nks):
        abort(403, "Anda tidak memiliki akses ke bukti batch NKS ini.")

    loaded = PdfReportService.read_private_bytes(batch.proof_pdf_path)
    if not loaded:
        abort(404, "File PDF bukti batch belum tersedia.")

    data, _ = loaded
    filename = f"bukti-batch-{batch.nks.kode_nks}-{batch.bulan}.pdf"
    return private_bytes_response(
        data,
        "application/pdf",
        rel_path=batch.proof_pdf_path,
        download_name=filename,
    )
