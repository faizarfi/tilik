from __future__ import annotations

from datetime import date

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as kegiatan_bp
from ..config import format_id_datetime, now_wib
from ..extensions import db_session, get_auth_user, paginate_select
from ..models import (
    AppSetting,
    FieldReport,
    IncidentReport,
    Nks,
    NksAssignment,
    User,
    preserve_mysql_on_update_timestamps,
)
from ..security import (
    PrivacyValidationService,
    can_view_nks,
    field_report_accessible_clause,
    log_activity,
    nks_accessible_clause,
    role_required,
    send_system_alert,
    tilik_login_required,
)
from ..services.pdf_service import PdfReportService
from ._helpers import (
    flash_errors,
    get_or_404,
    pdf_download_response,
    private_bytes_response,
    save_old_input,
    validate_uploaded_image,
)


_SETTINGS_TABLE_READY_ENGINES: set[int] = set()


def _ensure_settings_table() -> bool:
    engine = current_app.extensions.get("tilik_db_engine")
    if engine is None:
        return False
    eid = id(engine)
    if eid in _SETTINGS_TABLE_READY_ENGINES:
        return True
    try:
        AppSetting.__table__.create(bind=engine, checkfirst=True)
        _SETTINGS_TABLE_READY_ENGINES.add(eid)
        return True
    except SQLAlchemyError:
        return False


def _get_default_anggaran() -> str:
    if _ensure_settings_table():
        try:
            row = db_session.get(AppSetting, AppSetting.KEY_DEFAULT_ANGGARAN)
            if row and row.value and row.value.strip():
                return row.value.strip()
        except SQLAlchemyError:
            pass
    return FieldReport.DEFAULT_ANGGARAN


def _build_kegiatan_items(places: list[str], details: list[str], notes: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    count = max(len(places), len(details), len(notes))
    for i in range(count):
        tempat = (places[i] if i < len(places) else "").strip()
        detail = (details[i] if i < len(details) else "").strip()
        ket = (notes[i] if i < len(notes) else "").strip()
        if not tempat and not detail and not ket:
            continue
        items.append(
            {
                "tempat": tempat or "-",
                "detail": detail or "-",
                "keterangan": ket or "-",
            }
        )
    return items


def _validate_and_save_field_report(user: User, report: FieldReport | None = None):
    nks_id_raw = (request.form.get("nks_id") or "").strip()
    nama_petugas = (request.form.get("nama_petugas") or "").strip()
    tujuan = (request.form.get("tujuan") or "").strip()
    tanggal_raw = (request.form.get("tanggal_kunjungan") or "").strip()
    anggaran1 = (request.form.get("anggaran_membiayai") or "").strip()
    anggaran2 = (request.form.get("anggaran_diperiksa") or "").strip()
    kecamatan = (request.form.get("kecamatan") or "").strip()
    dashboard_url = (request.form.get("dashboard_url") or "").strip()
    nama_pejabat = (request.form.get("nama_pejabat") or "").strip() or None
    jabatan_pejabat = (request.form.get("jabatan_pejabat") or "").strip() or None
    permasalahan_lainnya = (request.form.get("permasalahan_lainnya") or "").strip() or "-"

    checklist = [
        v for v in request.form.getlist("permasalahan_checklist[]") if v in FieldReport.PERMASALAHAN_OPTIONS
    ]
    if not checklist:
        checklist = [
            v for v in request.form.getlist("permasalahan_checklist") if v in FieldReport.PERMASALAHAN_OPTIONS
        ]

    places = request.form.getlist("kegiatan_tempat[]") or request.form.getlist("kegiatan_tempat")
    details = request.form.getlist("kegiatan_detail[]") or request.form.getlist("kegiatan_detail")
    notes = request.form.getlist("kegiatan_keterangan[]") or request.form.getlist("kegiatan_keterangan")

    sig_data = (request.form.get("signature_data") or "").strip()
    sig_file = request.files.get("signature_file")
    foto_1 = request.files.get("foto_1")
    foto_2 = request.files.get("foto_2")
    has_photo_1 = bool(foto_1 and foto_1.filename)
    has_photo_2 = bool(foto_2 and foto_2.filename)
    has_sig_file = bool(sig_file and sig_file.filename)
    konfirmasi_pii = request.form.get("konfirmasi_tanpa_pii") in {"1", "true", "on", "yes"}

    errors: list[str] = []
    nks: Nks | None = None
    if nks_id_raw:
        try:
            nks = db_session.scalar(
                select(Nks)
                .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
                .where(Nks.id == int(nks_id_raw))
            )
        except ValueError:
            nks = None
        if not nks:
            errors.append("Kode NKS tidak valid.")
        elif not can_view_nks(user, nks):
            abort(403, "Anda tidak memiliki akses ke NKS ini.")

    if not nama_petugas:
        errors.append("Nama petugas wajib diisi.")
    if not tujuan:
        errors.append("Tujuan kegiatan wajib diisi.")
    tanggal_val: date | None = None
    if not tanggal_raw:
        errors.append("Tanggal kunjungan wajib diisi.")
    else:
        try:
            tanggal_val = date.fromisoformat(tanggal_raw)
        except ValueError:
            errors.append("Format tanggal kunjungan tidak valid.")
    if not anggaran1 or not anggaran2:
        errors.append("Kode anggaran kegiatan wajib diisi.")
    if not kecamatan:
        errors.append("Nama kecamatan wajib diisi.")
    if not dashboard_url:
        errors.append("Tautan dashboard hasil SPKRT wajib diisi.")
    if not nama_pejabat:
        errors.append("Nama Pejabat / Ketua SLS setempat wajib diisi.")
    if not jabatan_pejabat:
        errors.append("Jabatan Pejabat setempat wajib diisi.")

    kegiatan_items = _build_kegiatan_items(places, details, notes)
    if not kegiatan_items:
        errors.append("Minimal satu baris urutan kegiatan wajib diisi.")
    for item in kegiatan_items:
        if item["tempat"] == "-" or item["detail"] == "-" or item["keterangan"] == "-":
            errors.append("Kolom Tempat, Detail Kegiatan, dan Keterangan wajib diisi pada setiap baris.")
            break

    pii_fields: dict[str, str] = {"permasalahan_lainnya": permasalahan_lainnya}
    for idx, item in enumerate(kegiatan_items):
        pii_fields[f"kegiatan_detail.{idx}"] = item["detail"]
        pii_fields[f"kegiatan_keterangan.{idx}"] = item["keterangan"]
    if PrivacyValidationService.find_violating_fields(pii_fields):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    has_existing_f1 = bool(report and report.foto_1_path)
    has_existing_f2 = bool(report and report.foto_2_path)

    if not (has_photo_1 or has_existing_f1):
        errors.append("Bukti Foto Kegiatan 1 wajib diunggah.")
    if not (has_photo_2 or has_existing_f2):
        errors.append("Bukti Foto Kegiatan 2 wajib diunggah.")

    if has_sig_file:
        ok, err_msg = validate_uploaded_image(sig_file, field_label="File tanda tangan", max_mb=10)
        if not ok and err_msg:
            errors.append(err_msg)
    if has_photo_1:
        ok, err_msg = validate_uploaded_image(foto_1, field_label="Bukti Foto 1", max_mb=15)
        if not ok and err_msg:
            errors.append(err_msg)
    if has_photo_2:
        ok, err_msg = validate_uploaded_image(foto_2, field_label="Bukti Foto 2", max_mb=15)
        if not ok and err_msg:
            errors.append(err_msg)

    if (has_photo_1 or has_photo_2) and not konfirmasi_pii:
        errors.append(
            "Centang pernyataan bahwa foto kegiatan tidak memperlihatkan data pribadi/isi kuesioner responden."
        )

    if errors or tanggal_val is None:
        save_old_input(
            {
                "nks_id": nks_id_raw,
                "nama_petugas": nama_petugas,
                "tujuan": tujuan,
                "tanggal_kunjungan": tanggal_raw,
                "anggaran_membiayai": anggaran1,
                "anggaran_diperiksa": anggaran2,
                "kecamatan": kecamatan,
                "dashboard_url": dashboard_url,
                "permasalahan_checklist": checklist,
                "permasalahan_lainnya": permasalahan_lainnya,
                "nama_pejabat": nama_pejabat or "",
                "jabatan_pejabat": jabatan_pejabat or "",
                "kegiatan_tempat": places,
                "kegiatan_detail": details,
                "kegiatan_keterangan": notes,
            }
        )
        return None, errors

    old_sig = report.signature_path if report else None
    old_f1 = report.foto_1_path if report else None
    old_f2 = report.foto_2_path if report else None

    new_files: list[str] = []
    old_files_to_delete: list[str] = []

    sig_path = old_sig
    try:
        if has_sig_file and sig_file:
            new_sig = PdfReportService.store_sanitized_signature(
                sig_file, "field-reports/signatures", None
            )
            if new_sig:
                new_files.append(new_sig)
                if old_sig and old_sig != new_sig:
                    old_files_to_delete.append(old_sig)
                sig_path = new_sig
        elif sig_data.startswith("data:image/"):
            new_sig = PdfReportService.store_sanitized_signature(
                sig_data, "field-reports/signatures", None
            )
            if new_sig:
                new_files.append(new_sig)
                if old_sig and old_sig != new_sig:
                    old_files_to_delete.append(old_sig)
                sig_path = new_sig

        foto1_path = old_f1
        if has_photo_1 and foto_1:
            new_f1 = PdfReportService.store_sanitized_photo(foto_1, "field-reports/photos", None)
            new_files.append(new_f1)
            if old_f1 and old_f1 != new_f1:
                old_files_to_delete.append(old_f1)
            foto1_path = new_f1

        foto2_path = old_f2
        if has_photo_2 and foto_2:
            new_f2 = PdfReportService.store_sanitized_photo(foto_2, "field-reports/photos", None)
            new_files.append(new_f2)
            if old_f2 and old_f2 != new_f2:
                old_files_to_delete.append(old_f2)
            foto2_path = new_f2
    except Exception:
        for rel in new_files:
            PdfReportService.delete_private_file(rel)
        raise

    now = now_wib()
    if report is None:
        report = FieldReport(
            user_id=user.id,
            nks_id=nks.id if nks else None,
            peran_pelapor=user.role,
            nama_petugas=nama_petugas,
            tujuan=tujuan,
            tanggal_kunjungan=tanggal_val,
            anggaran_membiayai=anggaran1,
            anggaran_diperiksa=anggaran2,
            kecamatan=kecamatan,
            kegiatan_items="[]",
            dashboard_url=dashboard_url,
            permasalahan_checklist="[]",
            permasalahan_lainnya=permasalahan_lainnya,
            nama_pejabat=nama_pejabat,
            jabatan_pejabat=jabatan_pejabat,
            signature_path=sig_path,
            foto_1_path=foto1_path,
            foto_2_path=foto2_path,
            created_at=now,
            updated_at=now,
        )
        report.kegiatan_items_list = kegiatan_items
        report.permasalahan_checklist_list = checklist
        db_session.add(report)
        db_session.flush()

        log_activity(
            user_id=user.id,
            action="field_report.created",
            subject_type="App\\Models\\FieldReport",
            subject_id=report.id,
            description=f"Laporan Pendataan SPKRT #{report.id} ({report.kecamatan}) dibuat oleh {user.name}.",
            ip_address=request.remote_addr,
        )

        if user.has_role(User.ROLE_PPL) and nks:
            pml_assign = nks.supervising_pml_assignment()
            pml_user = pml_assign.user if pml_assign else None
            if pml_user and pml_user.id != user.id:
                send_system_alert(
                    [pml_user],
                    f"Laporan Pendataan Baru dari {user.name}",
                    f"NKS {nks.kode_nks} ({report.kecamatan}) sudah mengirim Laporan Pendataan SPKRT siap cetak PDF.",
                    url_for("tilik.kegiatan_index"),
                    "field_report",
                )
    else:
        report.nks_id = nks.id if nks else None
        report.nama_petugas = nama_petugas
        report.tujuan = tujuan
        report.tanggal_kunjungan = tanggal_val
        report.anggaran_membiayai = anggaran1
        report.anggaran_diperiksa = anggaran2
        report.kecamatan = kecamatan
        report.kegiatan_items_list = kegiatan_items
        report.dashboard_url = dashboard_url
        report.permasalahan_checklist_list = checklist
        report.permasalahan_lainnya = permasalahan_lainnya
        report.nama_pejabat = nama_pejabat
        report.jabatan_pejabat = jabatan_pejabat
        report.signature_path = sig_path
        report.foto_1_path = foto1_path
        report.foto_2_path = foto2_path
        report.updated_at = now

        log_activity(
            user_id=user.id,
            action="field_report.updated",
            subject_type="App\\Models\\FieldReport",
            subject_id=report.id,
            description=f"Laporan Pendataan SPKRT #{report.id} diperbarui oleh {user.name}.",
            ip_address=request.remote_addr,
        )

    try:
        db_session.commit()
    except Exception:
        db_session.rollback()
        for rel in new_files:
            PdfReportService.delete_private_file(rel)
        raise

    for rel in old_files_to_delete:
        PdfReportService.delete_private_file(rel)
    return report, []


def _build_field_report_compliance() -> tuple[list[dict[str, object]], dict[str, int]]:
    officers = list(
        db_session.scalars(
            select(User)
            .options(selectinload(User.active_nks_assignments).selectinload(NksAssignment.nks))
            .where(and_(User.is_active.is_(True), User.role.in_([User.ROLE_PML, User.ROLE_PPL])))
            .order_by(User.role.asc(), User.kode_petugas.asc(), User.name.asc())
        ).all()
    )

    reports_meta = db_session.execute(
        select(FieldReport.user_id, FieldReport.nks_id, FieldReport.tanggal_kunjungan)
        .order_by(FieldReport.tanggal_kunjungan.desc(), FieldReport.id.desc())
    ).all()

    count_by_user: dict[int, int] = {}
    latest_by_user: dict[int, date] = {}
    reported_nks_by_user: dict[int, set[int]] = {}
    for uid, nid, tgl in reports_meta:
        count_by_user[uid] = count_by_user.get(uid, 0) + 1
        if tgl and (uid not in latest_by_user or tgl > latest_by_user[uid]):
            latest_by_user[uid] = tgl
        if nid is not None:
            reported_nks_by_user.setdefault(uid, set()).add(nid)

    rows: list[dict[str, object]] = []
    pml_total = pml_submitted = ppl_total = ppl_submitted = 0

    for officer in officers:
        seen_nks_ids: set[int] = set()
        nks_items: list[dict[str, object]] = []
        kecamatans: list[str] = []
        rep_nks_set = reported_nks_by_user.get(officer.id, set())

        for assign in officer.active_nks_assignments:
            if assign.nks and assign.nks_id not in seen_nks_ids:
                seen_nks_ids.add(assign.nks_id)
                nks_items.append(
                    {
                        "kode_nks": assign.nks.kode_nks,
                        "kecamatan": assign.nks.kecamatan,
                        "reported": assign.nks_id in rep_nks_set,
                    }
                )
                if assign.nks.kecamatan not in kecamatans:
                    kecamatans.append(assign.nks.kecamatan)

        rep_count = count_by_user.get(officer.id, 0)
        has_submitted = rep_count > 0
        covered_nks = sum(1 for item in nks_items if item["reported"])
        latest_dt = latest_by_user.get(officer.id)

        if officer.role == User.ROLE_PML:
            pml_total += 1
            if has_submitted:
                pml_submitted += 1
        else:
            ppl_total += 1
            if has_submitted:
                ppl_submitted += 1

        rows.append(
            {
                "id": officer.id,
                "name": officer.name,
                "kode_petugas": officer.kode_petugas or "-",
                "role": officer.role,
                "role_label": "PML" if officer.role == User.ROLE_PML else "PPL",
                "nks_items": nks_items,
                "nks_search": " ".join(f"{x['kode_nks']} {x['kecamatan']}" for x in nks_items),
                "kecamatan_text": ", ".join(kecamatans) if kecamatans else "-",
                "total_nks": len(nks_items),
                "covered_nks": covered_nks,
                "report_count": rep_count,
                "has_submitted": has_submitted,
                "latest_date": format_id_datetime(latest_dt, "short_date") if latest_dt else "-",
            }
        )

    rows.sort(key=lambda r: (bool(r["has_submitted"]), str(r["role"]), str(r["kode_petugas"]), str(r["name"])))
    summary = {
        "pml_total": pml_total,
        "pml_submitted": pml_submitted,
        "pml_pending": max(0, pml_total - pml_submitted),
        "ppl_total": ppl_total,
        "ppl_submitted": ppl_submitted,
        "ppl_pending": max(0, ppl_total - ppl_submitted),
        "total_petugas": len(rows),
        "total_submitted": pml_submitted + ppl_submitted,
        "total_pending": max(0, len(rows) - (pml_submitted + ppl_submitted)),
    }
    return rows, summary


@kegiatan_bp.route("/laporan-kegiatan", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_index():
    user = get_auth_user()
    peran = (request.args.get("peran") or "").strip()
    kecamatan = (request.args.get("kecamatan") or "").strip()
    nks_id = (request.args.get("nks_id") or "").strip()
    search = (request.args.get("search") or "").strip()

    stmt = (
        select(FieldReport)
        .options(selectinload(FieldReport.user), selectinload(FieldReport.nks))
        .where(field_report_accessible_clause(user))
        .order_by(FieldReport.tanggal_kunjungan.desc(), FieldReport.id.desc())
    )
    if peran in {User.ROLE_PPL, User.ROLE_PML, User.ROLE_ADMIN}:
        stmt = stmt.where(FieldReport.peran_pelapor == peran)
    if nks_id:
        try:
            stmt = stmt.where(FieldReport.nks_id == int(nks_id))
        except ValueError:
            stmt = stmt.where(FieldReport.id == -1)
    if kecamatan:
        stmt = stmt.where(FieldReport.kecamatan == kecamatan)
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                FieldReport.nama_petugas.ilike(pattern),
                FieldReport.kecamatan.ilike(pattern),
                FieldReport.nama_pejabat.ilike(pattern),
                FieldReport.permasalahan_lainnya.ilike(pattern),
            )
        )

    reports = paginate_select(stmt, per_page=15, endpoint="tilik.kegiatan_index")

    nks_stmt = select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())
    kecamatans = sorted({n.kecamatan for n in nks_list})

    compliance_rows: list[dict[str, object]] = []
    compliance_summary: dict[str, int] = {}
    if user.is_global_viewer():
        compliance_rows, compliance_summary = _build_field_report_compliance()

    return render_template(
        "tilik/kegiatan/index.html",
        reports=reports,
        nks_list=nks_list,
        kecamatans=kecamatans,
        default_anggaran=_get_default_anggaran(),
        compliance_rows=compliance_rows,
        compliance_summary=compliance_summary,
        filters={"peran": peran, "kecamatan": kecamatan, "nks_id": nks_id, "search": search},
    )


@kegiatan_bp.route("/laporan-kegiatan/mata-anggaran", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def kegiatan_update_anggaran():
    user = get_auth_user()
    kode = (request.form.get("mata_anggaran") or "").strip()
    apply_existing = request.form.get("apply_existing") in {"1", "true", "on", "yes"}

    if not kode:
        flash_errors(["Kode mata anggaran wajib diisi."])
        return redirect(url_for("tilik.kegiatan_index"))
    if len(kode) > 60:
        flash_errors(["Kode mata anggaran maksimal 60 karakter."])
        return redirect(url_for("tilik.kegiatan_index"))

    _ensure_settings_table()
    now = now_wib()
    db_session.merge(
        AppSetting(
            key=AppSetting.KEY_DEFAULT_ANGGARAN,
            value=kode,
            updated_by=user.id,
            updated_at=now,
        )
    )
    updated_count = 0
    if apply_existing:
        res = db_session.execute(
            update(FieldReport).values(
                anggaran_membiayai=kode,
                anggaran_diperiksa=kode,
                updated_at=now,
            )
        )
        updated_count = int(res.rowcount or 0)

    log_activity(
        user_id=user.id,
        action="field_report.budget_updated",
        subject_type="App\\Models\\FieldReport",
        subject_id=None,
        description=(
            f"Mata anggaran default Laporan Pendataan diubah menjadi {kode} oleh {user.name}"
            + (f" (diterapkan ke {updated_count} laporan tersimpan)." if apply_existing else ".")
        ),
        ip_address=request.remote_addr,
    )
    db_session.commit()

    msg = f"Mata anggaran default berhasil diperbarui menjadi {kode}."
    if apply_existing:
        msg += f" ({updated_count} laporan yang sudah ada ikut diperbarui.)"
    flash(msg, "status")
    return redirect(url_for("tilik.kegiatan_index"))


@kegiatan_bp.route("/laporan-kegiatan/create", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_create():
    user = get_auth_user()
    nks_stmt = select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())
    default_nks = nks_list[0] if nks_list else None
    is_pml = user.has_role(User.ROLE_PML)
    default_tujuan = (
        "Pengawasan dan Pemeriksaan Hasil Pendataan Survei Pola Konsumsi Rumah Tangga (SPKRT) 2027"
        if is_pml
        else "Pendataan Survei Pola Konsumsi Rumah Tangga (SPKRT) 2027"
    )

    if request.method == "POST":
        report, errors = _validate_and_save_field_report(user, None)
        if not errors and report:
            flash(
                "Laporan Pendataan SPKRT berhasil disimpan dan siap diunduh sebagai PDF resmi.",
                "status",
            )
            return redirect(url_for("tilik.kegiatan_index"))
        flash_errors(errors)
        return render_template(
            "tilik/kegiatan/form.html",
            report=None,
            nks_list=nks_list,
            default_nks=default_nks,
            default_tujuan=default_tujuan,
            default_anggaran=_get_default_anggaran(),
            permasalahan_options=FieldReport.PERMASALAHAN_OPTIONS,
            today_iso=now_wib().strftime("%Y-%m-%d"),
        ), 422

    return render_template(
        "tilik/kegiatan/form.html",
        report=None,
        nks_list=nks_list,
        default_nks=default_nks,
        default_tujuan=default_tujuan,
        default_anggaran=_get_default_anggaran(),
        permasalahan_options=FieldReport.PERMASALAHAN_OPTIONS,
        today_iso=now_wib().strftime("%Y-%m-%d"),
    )


@kegiatan_bp.route("/laporan-kegiatan/<int:report_id>/edit", methods=["GET", "POST", "PUT"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_edit(report_id: int):
    user = get_auth_user()
    report = db_session.scalar(
        select(FieldReport).options(selectinload(FieldReport.nks)).where(FieldReport.id == report_id)
    )
    if not report:
        abort(404, "Laporan pendataan tidak ditemukan.")
    if not report.can_be_edited_by(user):
        abort(403, "Anda tidak memiliki akses mengubah laporan ini.")

    nks_stmt = select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    if request.method in {"POST", "PUT"}:
        updated, errors = _validate_and_save_field_report(user, report)
        if not errors and updated:
            flash("Laporan Pendataan SPKRT berhasil diperbarui.", "status")
            return redirect(url_for("tilik.kegiatan_index"))
        flash_errors(errors)
        return render_template(
            "tilik/kegiatan/form.html",
            report=report,
            nks_list=nks_list,
            default_nks=report.nks or (nks_list[0] if nks_list else None),
            default_tujuan=report.tujuan,
            permasalahan_options=FieldReport.PERMASALAHAN_OPTIONS,
            today_iso=now_wib().strftime("%Y-%m-%d"),
        ), 422

    return render_template(
        "tilik/kegiatan/form.html",
        report=report,
        nks_list=nks_list,
        default_nks=report.nks or (nks_list[0] if nks_list else None),
        default_tujuan=report.tujuan,
        permasalahan_options=FieldReport.PERMASALAHAN_OPTIONS,
        today_iso=now_wib().strftime("%Y-%m-%d"),
    )


@kegiatan_bp.route("/laporan-kegiatan/<int:report_id>/pdf", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_pdf(report_id: int):
    user = get_auth_user()
    report = db_session.scalar(
        select(FieldReport)
        .options(selectinload(FieldReport.user), selectinload(FieldReport.nks))
        .where(FieldReport.id == report_id)
    )
    if not report:
        abort(404, "Laporan pendataan tidak ditemukan.")
    if not report.can_be_viewed_by(user):
        abort(403, "Anda tidak memiliki akses ke PDF laporan ini.")

    pdf_bytes, filename = PdfReportService.render_field_report_pdf(report)
    return pdf_download_response(pdf_bytes, filename)


@kegiatan_bp.route("/laporan-kegiatan/<int:report_id>/media/<slot>", methods=["GET"])
@role_required(User.ROLE_ADMIN, User.ROLE_SUPERVISOR, User.ROLE_PJ_SPKRT, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_media(report_id: int, slot: str):
    user = get_auth_user()
    report = get_or_404(FieldReport, report_id, "Laporan pendataan tidak ditemukan.")
    if not report.can_be_viewed_by(user):
        abort(403, "Anda tidak memiliki akses ke lampiran laporan ini.")

    rel_path = {
        "signature": report.signature_path,
        "foto_1": report.foto_1_path,
        "foto_2": report.foto_2_path,
    }.get(slot)
    loaded = PdfReportService.read_private_bytes(rel_path)
    if not loaded:
        abort(404, "Lampiran belum tersedia.")

    data, mime = loaded
    return private_bytes_response(data, mime, rel_path=rel_path)


@kegiatan_bp.route("/laporan-kegiatan/<int:report_id>/delete", methods=["POST", "DELETE"])
@role_required(User.ROLE_ADMIN, User.ROLE_PML, User.ROLE_PPL)
def kegiatan_delete(report_id: int):
    user = get_auth_user()
    report = get_or_404(FieldReport, report_id, "Laporan pendataan tidak ditemukan.")
    if not report.can_be_deleted_by(user):
        abort(403, "Anda hanya dapat menghapus laporan pendataan milik Anda sendiri.")

    files_to_remove = [p for p in (report.signature_path, report.foto_1_path, report.foto_2_path) if p]
    rep_id = report.id
    rep_petugas = report.nama_petugas
    rep_kec = report.kecamatan

    db_session.delete(report)
    log_activity(
        user_id=user.id,
        action="field_report.deleted",
        subject_type="App\\Models\\FieldReport",
        subject_id=rep_id,
        description=f"Laporan Pendataan SPKRT #{rep_id} ({rep_petugas} - {rep_kec}) dihapus oleh {user.name}.",
        ip_address=request.remote_addr,
    )
    db_session.commit()

    for rel_path in files_to_remove:
        PdfReportService.delete_private_file(rel_path)

    flash("Laporan Pendataan SPKRT beserta lampirannya berhasil dihapus.", "status")
    return redirect(url_for("tilik.kegiatan_index"))


def _authorize_incident_view(user: User, incident: IncidentReport) -> None:
    if not user.is_global_viewer() and incident.reported_by != user.id:
        abort(403, "Anda tidak memiliki akses ke laporan insiden ini.")


@kegiatan_bp.route("/insiden", methods=["GET", "POST"])
@tilik_login_required
def insiden_index():
    user = get_auth_user()

    if request.method == "POST":
        jenis = (request.form.get("jenis_insiden") or "").strip()
        nks_id_raw = (request.form.get("nks_id") or "").strip()
        uraian = (request.form.get("uraian") or "").strip()
        foto_bukti = request.files.get("foto_bukti")
        has_photo = bool(foto_bukti and foto_bukti.filename)
        konfirmasi_pii = request.form.get("konfirmasi_tanpa_pii") in {"1", "true", "on", "yes"}

        errors: list[str] = []
        nks: Nks | None = None
        if nks_id_raw:
            try:
                nks = db_session.get(Nks, int(nks_id_raw))
            except ValueError:
                nks = None
            if not nks:
                errors.append("NKS tidak ditemukan.")
            elif not can_view_nks(user, nks):
                errors.append("Anda tidak memiliki akses pada NKS yang dipilih.")

        if jenis not in IncidentReport.JENIS_LIST:
            errors.append("Jenis insiden wajib dipilih.")
        if not uraian:
            errors.append("Uraian kronologi insiden wajib diisi.")
        elif len(uraian) < 10:
            errors.append("Uraian minimal 10 karakter.")
        elif len(uraian) > 2000:
            errors.append("Uraian maksimal 2000 karakter.")

        if PrivacyValidationService.contains_personal_data(uraian):
            errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

        if has_photo:
            ok, err_msg = validate_uploaded_image(foto_bukti, field_label="Lampiran foto bukti", max_mb=15)
            if not ok and err_msg:
                errors.append(err_msg)
            if not konfirmasi_pii:
                errors.append("Centang pernyataan bahwa foto tidak menampilkan data pribadi responden.")

        if errors:
            save_old_input({"jenis_insiden": jenis, "nks_id": nks_id_raw, "uraian": uraian})
            flash_errors(errors)
            return redirect(url_for("tilik.insiden_index"))

        now = now_wib()
        proof_pdf_path = None
        if has_photo and foto_bukti:
            proof_pdf_path = PdfReportService.convert_photo_to_pdf(
                photo=foto_bukti,
                meta={
                    "judul": "Lampiran Foto Bukti Laporan Insiden",
                    "jenis": IncidentReport.JENIS_LIST.get(jenis, jenis),
                    "nks": f"NKS {nks.kode_nks} ({nks.kecamatan})" if nks else "Umum / Lintas NKS",
                    "keterangan": uraian,
                    "petugas": f"{user.name} ({user.role_label()})",
                },
                directory="proofs/incidents",
            )

        try:
            incident = IncidentReport(
                reported_by=user.id,
                jenis_insiden=jenis,
                nks_id=nks.id if nks else None,
                uraian=uraian,
                proof_pdf_path=proof_pdf_path,
                status=IncidentReport.STATUS_DILAPORKAN,
                occurred_at=now,
                created_at=now,
                updated_at=now,
            )
            db_session.add(incident)
            db_session.flush()

            log_activity(
                user_id=user.id,
                action="incident.reported",
                subject_type="App\\Models\\IncidentReport",
                subject_id=incident.id,
                description=(
                    f"Laporan insiden {incident.jenis_label()} oleh {user.name}"
                    + (" (disertai bukti PDF)." if proof_pdf_path else "")
                ),
                ip_address=request.remote_addr,
            )

            recipients = list(
                db_session.scalars(
                    select(User).where(
                        and_(
                            User.role.in_([User.ROLE_ADMIN, User.ROLE_PJ_SPKRT, User.ROLE_SUPERVISOR]),
                            User.is_active.is_(True),
                            User.id != user.id,
                        )
                    )
                ).all()
            )
            if recipients:
                send_system_alert(
                    recipients,
                    "Laporan Insiden Keamanan / Dokumen",
                    f"{user.name} melaporkan insiden: {incident.jenis_label()}.",
                    url_for("tilik.insiden_index"),
                    "danger",
                )

            db_session.commit()
        except Exception:
            db_session.rollback()
            if proof_pdf_path:
                PdfReportService.delete_private_file(proof_pdf_path)
            raise
        flash("Laporan insiden tercatat pada hari ini dan telah diteruskan ke Admin/PJK.", "status")
        return redirect(url_for("tilik.insiden_index"))

    jenis_filter = (request.args.get("jenis_insiden") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    nks_filter = (request.args.get("nks_id") or "").strip()
    search = (request.args.get("search") or "").strip()

    stmt = (
        select(IncidentReport)
        .options(
            selectinload(IncidentReport.reporter),
            selectinload(IncidentReport.nks),
            selectinload(IncidentReport.handler),
        )
        .order_by(IncidentReport.occurred_at.desc())
    )
    if not user.is_global_viewer():
        stmt = stmt.where(IncidentReport.reported_by == user.id)
    if jenis_filter:
        stmt = stmt.where(IncidentReport.jenis_insiden == jenis_filter)
    if status_filter:
        stmt = stmt.where(IncidentReport.status == status_filter)
    if nks_filter:
        try:
            stmt = stmt.where(IncidentReport.nks_id == int(nks_filter))
        except ValueError:
            stmt = stmt.where(IncidentReport.id == -1)
    if search:
        pattern = f"%{search}%"
        r_subq = select(User.id).where(or_(User.name.ilike(pattern), User.kode_petugas.ilike(pattern)))
        n_subq = select(Nks.id).where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))
        stmt = stmt.where(
            or_(
                IncidentReport.uraian.ilike(pattern),
                IncidentReport.reported_by.in_(r_subq),
                IncidentReport.nks_id.in_(n_subq),
            )
        )

    incidents = paginate_select(stmt, per_page=15, endpoint="tilik.insiden_index", fragment="daftar-insiden")
    nks_stmt = select(Nks).order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    return render_template(
        "tilik/insiden/index.html",
        incidents=incidents,
        jenis_list=IncidentReport.JENIS_LIST,
        status_list=IncidentReport.STATUS_LIST,
        nks_list=nks_list,
        filters={
            "jenis_insiden": jenis_filter,
            "status": status_filter,
            "nks_id": nks_filter,
            "search": search,
        },
    )


@kegiatan_bp.route("/insiden/<int:incident_id>/pdf", methods=["GET"])
@tilik_login_required
def insiden_pdf(incident_id: int):
    user = get_auth_user()
    incident = db_session.scalar(
        select(IncidentReport)
        .options(
            selectinload(IncidentReport.reporter),
            selectinload(IncidentReport.nks),
            selectinload(IncidentReport.handler),
        )
        .where(IncidentReport.id == incident_id)
    )
    if not incident:
        abort(404, "Laporan insiden tidak ditemukan.")
    _authorize_incident_view(user, incident)

    pdf_bytes, filename = PdfReportService.render_incident_pdf(incident)
    return pdf_download_response(pdf_bytes, filename)


@kegiatan_bp.route("/insiden/<int:incident_id>/proof-pdf", methods=["GET"])
@tilik_login_required
def insiden_proof(incident_id: int):
    user = get_auth_user()
    incident = get_or_404(IncidentReport, incident_id, "Laporan insiden tidak ditemukan.")
    _authorize_incident_view(user, incident)

    loaded = PdfReportService.read_private_bytes(incident.proof_pdf_path)
    if not loaded:
        abort(404, "File PDF bukti foto insiden belum tersedia.")

    data, _ = loaded
    return private_bytes_response(
        data,
        "application/pdf",
        rel_path=incident.proof_pdf_path,
        download_name=f"bukti-foto-insiden-{incident.id}.pdf",
    )


@kegiatan_bp.route("/insiden/<int:incident_id>/status", methods=["POST", "PATCH"])
@role_required(User.ROLE_ADMIN, User.ROLE_PJ_SPKRT)
def insiden_update_status(incident_id: int):
    user = get_auth_user()
    incident = get_or_404(IncidentReport, incident_id, "Laporan insiden tidak ditemukan.")

    status_val = (request.form.get("status") or "").strip()
    catatan = (request.form.get("catatan_penanganan") or "").strip()
    errors: list[str] = []
    if status_val not in IncidentReport.STATUS_LIST:
        errors.append("Status penanganan tidak valid.")
    if len(catatan) > 1000:
        errors.append("Catatan penanganan maksimal 1000 karakter.")
    if catatan and PrivacyValidationService.contains_personal_data(catatan):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    if errors:
        flash_errors(errors)
        return redirect(url_for("tilik.insiden_index"))

    now = now_wib()
    incident.status = status_val
    incident.catatan_penanganan = catatan or incident.catatan_penanganan
    incident.handled_by = user.id
    incident.handled_at = now
    incident.updated_at = now
    preserve_mysql_on_update_timestamps(incident, "occurred_at")

    log_activity(
        user_id=user.id,
        action="incident.updated",
        subject_type="App\\Models\\IncidentReport",
        subject_id=incident.id,
        description=f"Status insiden #{incident.id} diubah menjadi {incident.status_label()}",
        ip_address=request.remote_addr,
    )
    db_session.commit()

    flash("Status penanganan insiden berhasil diperbarui.", "status")
    return redirect(url_for("tilik.insiden_index"))
