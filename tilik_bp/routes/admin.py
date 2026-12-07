from __future__ import annotations

import re

from flask import abort, flash, make_response, redirect, render_template, request, url_for
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as admin_bp
from ..config import now_wib
from ..extensions import db_session, get_auth_user, paginate_select
from ..models import (
    ActivityLog,
    DocumentBatch,
    Nks,
    NksAssignment,
    Sampel,
    User,
    preserve_mysql_on_update_timestamps,
)
from ..security import hash_password, log_activity, role_required
from ..services.fpps_service import FppsService
from ..services.pdf_service import PdfReportService
from ..services.webentry_service import WebentryImportService
from ._helpers import flash_errors, get_or_404, save_old_input, validate_uploaded_csv

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@admin_bp.route("/admin/users", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_users_index():
    role = (request.args.get("role") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    search = (request.args.get("search") or "").strip()

    stmt = select(User).order_by(User.role.asc(), User.name.asc())
    if role:
        stmt = stmt.where(User.role == role)
    if status_filter == "aktif":
        stmt = stmt.where(User.is_active.is_(True))
    elif status_filter == "nonaktif":
        stmt = stmt.where(User.is_active.is_(False))
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(pattern),
                User.email.ilike(pattern),
                User.username.ilike(pattern),
                User.kode_petugas.ilike(pattern),
            )
        )

    users = paginate_select(stmt, per_page=15, endpoint="tilik.admin_users_index")
    uids = [u.id for u in users.items]
    counts: dict[int, int] = {}
    if uids:
        rows = db_session.execute(
            select(NksAssignment.user_id, func.count(NksAssignment.id))
            .where(and_(NksAssignment.user_id.in_(uids), NksAssignment.is_active.is_(True)))
            .group_by(NksAssignment.user_id)
        ).all()
        counts = {int(r[0]): int(r[1]) for r in rows}
    for u in users.items:
        u.active_nks_assignments_count = counts.get(u.id, 0)

    return render_template(
        "tilik/admin/users/index.html",
        users=users,
        roles=User.ROLES,
        filters={"role": role, "status": status_filter, "search": search},
    )


@admin_bp.route("/admin/users/create", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_users_create():
    if request.method == "GET":
        return render_template("tilik/admin/users/create.html", roles=User.ROLES)

    name = (request.form.get("name") or "").strip()
    username = (request.form.get("username") or "").strip() or None
    kode_petugas = (request.form.get("kode_petugas") or "").strip() or None
    email = (request.form.get("email") or "").strip()
    role = (request.form.get("role") or "").strip()
    password = request.form.get("password") or ""
    is_pml_operator = request.form.get("is_pml_operator") in {"1", "true", "on", "yes"}
    is_active = request.form.get("is_active") in {"1", "true", "on", "yes"}

    errors: list[str] = []
    if not name:
        errors.append("Nama petugas wajib diisi.")
    if not email:
        errors.append("Email wajib diisi.")
    elif not _EMAIL_RE.match(email):
        errors.append("Format email tidak valid.")
    elif db_session.scalar(select(User.id).where(User.email == email)) is not None:
        errors.append("Email sudah terdaftar.")

    if username and db_session.scalar(select(User.id).where(User.username == username)) is not None:
        errors.append("Username sudah digunakan.")
    if not password:
        errors.append("Kata sandi wajib diisi.")
    elif len(password) < 6:
        errors.append("Kata sandi minimal 6 karakter.")
    if role not in User.ROLES:
        errors.append("Role tidak valid.")

    if errors:
        save_old_input(
            {
                "name": name,
                "username": username or "",
                "kode_petugas": kode_petugas or "",
                "email": email,
                "role": role,
                "is_pml_operator": "1" if is_pml_operator else "",
                "is_active": "1" if is_active else "",
            }
        )
        flash_errors(errors)
        return render_template("tilik/admin/users/create.html", roles=User.ROLES), 422

    now = now_wib()
    new_user = User(
        name=name,
        username=username,
        kode_petugas=kode_petugas,
        email=email,
        password=hash_password(password),
        role=role,
        is_pml_operator=is_pml_operator,
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )
    db_session.add(new_user)
    db_session.commit()
    flash("Akun petugas berhasil ditambahkan.", "status")
    return redirect(url_for("tilik.admin_users_index"))


@admin_bp.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST", "PUT"])
@role_required(User.ROLE_ADMIN)
def admin_users_edit(user_id: int):
    target_user = get_or_404(User, user_id, "User tidak ditemukan.")
    if request.method == "GET":
        return render_template("tilik/admin/users/edit.html", user=target_user, roles=User.ROLES)

    name = (request.form.get("name") or "").strip()
    username = (request.form.get("username") or "").strip() or None
    kode_petugas = (request.form.get("kode_petugas") or "").strip() or None
    email = (request.form.get("email") or "").strip()
    role = (request.form.get("role") or "").strip()
    password = request.form.get("password") or ""
    is_pml_operator = request.form.get("is_pml_operator") in {"1", "true", "on", "yes"}
    is_active = request.form.get("is_active") in {"1", "true", "on", "yes"}

    errors: list[str] = []
    if not name:
        errors.append("Nama petugas wajib diisi.")
    if not email:
        errors.append("Email wajib diisi.")
    elif not _EMAIL_RE.match(email):
        errors.append("Format email tidak valid.")
    elif db_session.scalar(select(User.id).where(and_(User.email == email, User.id != target_user.id))) is not None:
        errors.append("Email sudah digunakan user lain.")

    if username and db_session.scalar(
        select(User.id).where(and_(User.username == username, User.id != target_user.id))
    ) is not None:
        errors.append("Username sudah digunakan user lain.")

    if password and len(password) < 6:
        errors.append("Kata sandi minimal 6 karakter.")
    if role not in User.ROLES:
        errors.append("Role tidak valid.")

    if errors:
        save_old_input(
            {
                "name": name,
                "username": username or "",
                "kode_petugas": kode_petugas or "",
                "email": email,
                "role": role,
                "is_pml_operator": "1" if is_pml_operator else "",
                "is_active": "1" if is_active else "",
            }
        )
        flash_errors(errors)
        return render_template("tilik/admin/users/edit.html", user=target_user, roles=User.ROLES), 422

    target_user.name = name
    target_user.username = username
    target_user.kode_petugas = kode_petugas
    target_user.email = email
    target_user.role = role
    target_user.is_pml_operator = is_pml_operator
    target_user.is_active = is_active
    if password:
        target_user.password = hash_password(password)
    target_user.updated_at = now_wib()
    db_session.commit()

    flash("Data petugas berhasil diperbarui.", "status")
    return redirect(url_for("tilik.admin_users_index"))


@admin_bp.route("/admin/users/<int:user_id>/toggle-status", methods=["POST", "PATCH"])
@role_required(User.ROLE_ADMIN)
def admin_users_toggle_status(user_id: int):
    actor = get_auth_user()
    target_user = get_or_404(User, user_id, "User tidak ditemukan.")
    if actor.id == target_user.id:
        flash_errors(["Anda tidak dapat menonaktifkan akun yang sedang digunakan."])
        return redirect(url_for("tilik.admin_users_index"))

    target_user.is_active = not bool(target_user.is_active)
    target_user.updated_at = now_wib()
    db_session.commit()

    flash("User berhasil diaktifkan." if target_user.is_active else "User berhasil dinonaktifkan.", "status")
    return redirect(url_for("tilik.admin_users_index"))


@admin_bp.route("/admin/users/<int:user_id>/audit", methods=["POST", "PATCH"])
@role_required(User.ROLE_ADMIN)
def admin_users_audit(user_id: int):
    actor = get_auth_user()
    target_user = get_or_404(User, user_id, "User tidak ditemukan.")
    now = now_wib()
    target_user.audited_at = now
    target_user.updated_at = now

    log_activity(
        user_id=actor.id,
        action="user.audited",
        subject_type="App\\Models\\User",
        subject_id=target_user.id,
        description=f"Audit bulanan akun {target_user.name} ({target_user.email}) disahkan oleh {actor.name}",
        ip_address=request.remote_addr,
    )
    db_session.commit()

    flash(f"Audit bulanan akun {target_user.name} dicatat.", "status")
    return redirect(url_for("tilik.admin_users_index"))


@admin_bp.route("/admin/nks", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_nks_index():
    search = (request.args.get("search") or "").strip()
    stmt = (
        select(Nks)
        .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
        .order_by(Nks.kode_nks.asc())
    )
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))

    nks_list = paginate_select(stmt, per_page=15, endpoint="tilik.admin_nks_index")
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

    return render_template("tilik/admin/nks/index.html", nks_list=nks_list, filters={"search": search})


@admin_bp.route("/admin/nks/create", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_nks_create():
    if request.method == "GET":
        return render_template("tilik/admin/nks/create.html")

    kode_nks = (request.form.get("kode_nks") or "").strip()
    kecamatan = (request.form.get("kecamatan") or "").strip()
    ppl_kode = (request.form.get("ppl_kode") or "").strip() or None
    status_val = (request.form.get("status") or "").strip()

    errors: list[str] = []
    if not kode_nks:
        errors.append("Kode NKS wajib diisi.")
    elif db_session.scalar(select(Nks.id).where(Nks.kode_nks == kode_nks)) is not None:
        errors.append("Kode NKS sudah terdaftar.")
    if not kecamatan:
        errors.append("Nama kecamatan wajib diisi.")
    if status_val not in {"aktif", "nonaktif"}:
        errors.append("Status NKS wajib dipilih.")

    if errors:
        save_old_input(
            {"kode_nks": kode_nks, "kecamatan": kecamatan, "ppl_kode": ppl_kode or "", "status": status_val}
        )
        flash_errors(errors)
        return render_template("tilik/admin/nks/create.html"), 422

    now = now_wib()
    db_session.add(
        Nks(
            kode_nks=kode_nks,
            kecamatan=kecamatan,
            ppl_kode=ppl_kode,
            status=status_val,
            created_at=now,
            updated_at=now,
        )
    )
    db_session.commit()
    flash("Data NKS berhasil ditambahkan.", "status")
    return redirect(url_for("tilik.admin_nks_index"))


@admin_bp.route("/admin/nks/<int:nks_id>/edit", methods=["GET", "POST", "PUT"])
@role_required(User.ROLE_ADMIN)
def admin_nks_edit(nks_id: int):
    nks = get_or_404(Nks, nks_id, "Data NKS tidak ditemukan.")
    if request.method == "GET":
        return render_template("tilik/admin/nks/edit.html", nks=nks)

    kode_nks = (request.form.get("kode_nks") or "").strip()
    kecamatan = (request.form.get("kecamatan") or "").strip()
    ppl_kode = (request.form.get("ppl_kode") or "").strip() or None
    status_val = (request.form.get("status") or "").strip()

    errors: list[str] = []
    if not kode_nks:
        errors.append("Kode NKS wajib diisi.")
    elif db_session.scalar(select(Nks.id).where(and_(Nks.kode_nks == kode_nks, Nks.id != nks.id))) is not None:
        errors.append("Kode NKS sudah digunakan.")
    if not kecamatan:
        errors.append("Nama kecamatan wajib diisi.")
    if status_val not in {"aktif", "nonaktif"}:
        errors.append("Status NKS wajib dipilih.")

    if errors:
        save_old_input(
            {"kode_nks": kode_nks, "kecamatan": kecamatan, "ppl_kode": ppl_kode or "", "status": status_val}
        )
        flash_errors(errors)
        return render_template("tilik/admin/nks/edit.html", nks=nks), 422

    nks.kode_nks = kode_nks
    nks.kecamatan = kecamatan
    nks.ppl_kode = ppl_kode
    nks.status = status_val
    nks.updated_at = now_wib()
    db_session.commit()

    flash("Data NKS berhasil diperbarui.", "status")
    return redirect(url_for("tilik.admin_nks_index"))


@admin_bp.route("/admin/nks/<int:nks_id>/delete", methods=["POST", "DELETE"])
@role_required(User.ROLE_ADMIN)
def admin_nks_destroy(nks_id: int):
    nks = get_or_404(Nks, nks_id, "Data NKS tidak ditemukan.")
    batch_proof_paths = [
        p
        for p in db_session.scalars(
            select(DocumentBatch.proof_pdf_path).where(
                and_(DocumentBatch.nks_id == nks.id, DocumentBatch.proof_pdf_path.is_not(None))
            )
        ).all()
        if p
    ]
    db_session.delete(nks)
    db_session.commit()
    for rel_path in batch_proof_paths:
        PdfReportService.delete_private_file(rel_path)
    flash("Data NKS berhasil dihapus.", "status")
    return redirect(url_for("tilik.admin_nks_index"))


@admin_bp.route("/admin/sampel", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_sampel_index():
    nks_id = (request.args.get("nks_id") or "").strip()
    bulan = (request.args.get("bulan") or "").strip()
    search = (request.args.get("search") or "").strip()
    show_replaced = request.args.get("show_replaced") in {"1", "true", "on", "yes"}

    stmt = (
        select(Sampel)
        .options(
            selectinload(Sampel.nks),
            selectinload(Sampel.pemegang),
            selectinload(Sampel.replaced_by),
        )
        .order_by(Sampel.nks_id.asc(), Sampel.bulan.asc(), Sampel.no_urut_sampel.asc())
    )
    if not show_replaced:
        stmt = stmt.where(Sampel.is_active.is_(True))
    if nks_id:
        try:
            stmt = stmt.where(Sampel.nks_id == int(nks_id))
        except ValueError:
            stmt = stmt.where(Sampel.id == -1)
    if bulan:
        stmt = stmt.where(Sampel.bulan == bulan)
    if search:
        pattern = f"%{search}%"
        nks_subq = select(Nks.id).where(Nks.kode_nks.ilike(pattern))
        stmt = stmt.where(or_(Sampel.no_urut_sampel.ilike(pattern), Sampel.nks_id.in_(nks_subq)))

    sampels = paginate_select(stmt, per_page=20, endpoint="tilik.admin_sampel_index")
    nks_list = list(db_session.scalars(select(Nks).order_by(Nks.kode_nks.asc())).all())

    return render_template(
        "tilik/admin/sampel/index.html",
        sampels=sampels,
        nks_list=nks_list,
        bulans=["BL-1", "BL-2", "BL-3"],
        filters={
            "nks_id": nks_id,
            "bulan": bulan,
            "search": search,
            "show_replaced": show_replaced,
        },
    )


@admin_bp.route("/admin/sampel/create", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_sampel_create():
    nks_list = list(
        db_session.scalars(select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())).all()
    )
    if request.method == "GET":
        return render_template(
            "tilik/admin/sampel/create.html",
            nks_list=nks_list,
            bulans=Sampel.BULAN_LIST,
            jenis_list=Sampel.JENIS_LIST,
            posisi_list=Sampel.POSISI_LIST,
        )

    nks_id_raw = (request.form.get("nks_id") or "").strip()
    no_urut = (request.form.get("no_urut_sampel") or "").strip()
    bulan = (request.form.get("bulan") or "").strip()
    jenis = (request.form.get("jenis") or "").strip()
    posisi = (request.form.get("posisi") or "").strip()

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

    if not no_urut:
        errors.append("Nomor urut sampel wajib diisi.")
    elif nks_id and bulan:
        dup = db_session.scalar(
            select(Sampel.id).where(
                and_(Sampel.nks_id == nks_id, Sampel.bulan == bulan, Sampel.no_urut_sampel == no_urut)
            )
        )
        if dup is not None:
            errors.append("Nomor urut sampel sudah ada pada NKS dan bulan tersebut.")

    if not bulan:
        errors.append("Bulan wajib dipilih.")
    if jenis not in Sampel.JENIS_LIST:
        errors.append("Jenis sampel wajib dipilih.")
    if posisi not in Sampel.POSISI_LIST:
        errors.append("Posisi awal dokumen wajib dipilih.")

    if errors or not nks_id:
        save_old_input(
            {
                "nks_id": nks_id_raw,
                "no_urut_sampel": no_urut,
                "bulan": bulan,
                "jenis": jenis,
                "posisi": posisi,
            }
        )
        flash_errors(errors)
        return render_template(
            "tilik/admin/sampel/create.html",
            nks_list=nks_list,
            bulans=Sampel.BULAN_LIST,
            jenis_list=Sampel.JENIS_LIST,
            posisi_list=Sampel.POSISI_LIST,
        ), 422

    now = now_wib()
    db_session.add(
        Sampel(
            nks_id=nks_id,
            no_urut_sampel=no_urut,
            jenis=jenis,
            bulan=bulan,
            is_active=True,
            posisi=posisi,
            pemegang_label="Responden" if posisi == Sampel.POSISI_RESPONDEN else None,
            last_position_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    db_session.commit()
    flash("Sampel baru berhasil ditambahkan.", "status")
    return redirect(url_for("tilik.admin_sampel_index"))


@admin_bp.route("/admin/sampel/<int:sampel_id>/fpps", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_sampel_fpps(sampel_id: int):
    actor = get_auth_user()
    sampel = db_session.scalar(
        select(Sampel).options(selectinload(Sampel.nks)).where(Sampel.id == sampel_id)
    )
    if not sampel:
        abort(404, "Sampel tidak ditemukan.")

    if request.method == "GET":
        if not sampel.is_active:
            abort(404, "Sampel ini sudah pernah diganti melalui FPPS.")
        return render_template("tilik/admin/sampel/fpps.html", sampel=sampel)

    if not sampel.is_active:
        flash_errors(["Sampel ini sudah diganti sebelumnya."])
        return redirect(url_for("tilik.admin_sampel_index"))

    no_urut_raw = (request.form.get("no_urut_baru") or "").strip()
    new_no_urut = no_urut_raw.zfill(3) if no_urut_raw else ""
    fpps_reason = (request.form.get("fpps_reason") or "").strip()

    errors: list[str] = []
    if not no_urut_raw:
        errors.append("Nomor urut sampel pengganti wajib diisi.")
    else:
        dup = db_session.scalar(
            select(Sampel.id).where(
                and_(
                    Sampel.nks_id == sampel.nks_id,
                    Sampel.bulan == sampel.bulan,
                    Sampel.no_urut_sampel.in_([no_urut_raw, new_no_urut]),
                )
            )
        )
        if dup is not None:
            errors.append("Nomor urut sampel pengganti sudah digunakan pada NKS dan bulan ini.")

    if not fpps_reason:
        errors.append("Alasan penggantian FPPS wajib diisi.")
    elif len(fpps_reason) < 5:
        errors.append("Alasan penggantian minimal 5 karakter.")
    elif len(fpps_reason) > 200:
        errors.append("Alasan penggantian maksimal 200 karakter.")

    if errors:
        save_old_input({"no_urut_baru": no_urut_raw, "fpps_reason": fpps_reason})
        flash_errors(errors)
        return render_template("tilik/admin/sampel/fpps.html", sampel=sampel), 422

    try:
        new_sampel = FppsService.replace_sampel(
            admin=actor,
            old_sampel=sampel,
            new_no_urut=new_no_urut,
            reason=fpps_reason,
            ip_address=request.remote_addr,
        )
    except (ValueError, IntegrityError) as exc:
        db_session.rollback()
        msg = (
            str(exc)
            if isinstance(exc, ValueError)
            else "Terjadi bentrok data saat penggantian FPPS. Silakan muat ulang dan periksa kembali."
        )
        save_old_input({"no_urut_baru": no_urut_raw, "fpps_reason": fpps_reason})
        flash_errors([msg])
        return render_template("tilik/admin/sampel/fpps.html", sampel=sampel), 422

    flash(
        f"FPPS berhasil: Sampel {sampel.no_urut_sampel} diganti menjadi {new_sampel.no_urut_sampel} (Pengganti).",
        "status",
    )
    return redirect(url_for("tilik.sampel_show", sampel_id=new_sampel.id))


@admin_bp.route("/admin/sampel/<int:sampel_id>/delete", methods=["POST", "DELETE"])
@role_required(User.ROLE_ADMIN)
def admin_sampel_destroy(sampel_id: int):
    sampel = get_or_404(Sampel, sampel_id, "Sampel tidak ditemukan.")
    db_session.delete(sampel)
    db_session.commit()
    flash("Sampel berhasil dihapus.", "status")
    return redirect(url_for("tilik.admin_sampel_index"))


@admin_bp.route("/admin/assignments", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_assignments_index():
    if request.method == "POST":
        nks_id_raw = (request.form.get("nks_id") or "").strip()
        user_id_raw = (request.form.get("user_id") or "").strip()
        assign_role = (request.form.get("assignment_role") or "").strip()

        errors: list[str] = []
        nks_obj: Nks | None = None
        target_user: User | None = None

        try:
            nks_obj = db_session.get(Nks, int(nks_id_raw))
        except ValueError:
            nks_obj = None
        if not nks_obj:
            errors.append("NKS tidak ditemukan.")

        try:
            target_user = db_session.get(User, int(user_id_raw))
        except ValueError:
            target_user = None
        if not target_user:
            errors.append("Petugas tidak ditemukan.")

        if assign_role not in NksAssignment.ROLES:
            errors.append("Peran penugasan tidak valid.")

        if target_user and assign_role in NksAssignment.ROLES:
            if assign_role == NksAssignment.ROLE_OPERATOR and not target_user.has_role(User.ROLE_OPERATOR):
                errors.append(
                    "Penugasan Operator hanya dapat diberikan kepada akun dengan role Operator."
                )
            elif (
                assign_role in {NksAssignment.ROLE_PML, NksAssignment.ROLE_PML_OPERATOR}
                and not target_user.has_role(User.ROLE_PML)
            ):
                errors.append(
                    "Penugasan PML atau PML-Operator hanya dapat diberikan kepada akun dengan role PML."
                )
            elif assign_role == NksAssignment.ROLE_PPL and not target_user.has_role(User.ROLE_PPL):
                errors.append("Penugasan PPL hanya dapat diberikan kepada akun dengan role PPL.")

            if nks_obj and assign_role in {NksAssignment.ROLE_OPERATOR, NksAssignment.ROLE_PML_OPERATOR}:
                db_session.scalar(select(Nks.id).where(Nks.id == nks_obj.id).with_for_update())
                existing_entry = db_session.scalar(
                    select(NksAssignment.id).where(
                        and_(
                            NksAssignment.nks_id == nks_obj.id,
                            NksAssignment.is_active.is_(True),
                            NksAssignment.assignment_role.in_(
                                [NksAssignment.ROLE_OPERATOR, NksAssignment.ROLE_PML_OPERATOR]
                            ),
                            NksAssignment.user_id != target_user.id,
                        )
                    )
                )
                if existing_entry is not None:
                    errors.append(
                        "NKS ini sudah memiliki satu penanggung jawab entri aktif. Nonaktifkan penugasan entri sebelumnya terlebih dahulu."
                    )

        if errors or not nks_obj or not target_user:
            db_session.rollback()
            save_old_input(
                {"nks_id": nks_id_raw, "user_id": user_id_raw, "assignment_role": assign_role}
            )
            flash_errors(errors)
            return redirect(url_for("tilik.admin_assignments_index"))

        now = now_wib()
        db_session.scalar(select(Nks.id).where(Nks.id == nks_obj.id).with_for_update())
        existing = db_session.scalar(
            select(NksAssignment).where(
                and_(
                    NksAssignment.nks_id == nks_obj.id,
                    NksAssignment.user_id == target_user.id,
                    NksAssignment.assignment_role == assign_role,
                )
            )
        )
        if existing:
            existing.assigned_at = now
            existing.is_active = True
            existing.updated_at = now
        else:
            db_session.add(
                NksAssignment(
                    nks_id=nks_obj.id,
                    user_id=target_user.id,
                    assignment_role=assign_role,
                    assigned_at=now,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            )
        try:
            db_session.commit()
        except IntegrityError:
            db_session.rollback()
            flash_errors(["Penugasan NKS bentrok dengan perubahan lain yang bersamaan. Silakan coba lagi."])
            return redirect(url_for("tilik.admin_assignments_index"))
        flash("Penugasan NKS berhasil disimpan.", "status")
        return redirect(url_for("tilik.admin_assignments_index"))

    nks_filter = (request.args.get("nks_id") or "").strip()
    role_filter = (request.args.get("assignment_role") or "").strip()

    stmt = (
        select(NksAssignment)
        .options(selectinload(NksAssignment.nks), selectinload(NksAssignment.user))
        .order_by(NksAssignment.is_active.desc(), NksAssignment.nks_id.asc())
    )
    if nks_filter:
        try:
            stmt = stmt.where(NksAssignment.nks_id == int(nks_filter))
        except ValueError:
            stmt = stmt.where(NksAssignment.id == -1)
    if role_filter:
        stmt = stmt.where(NksAssignment.assignment_role == role_filter)

    assignments = paginate_select(stmt, per_page=20, endpoint="tilik.admin_assignments_index")
    nks_list = list(
        db_session.scalars(select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())).all()
    )
    users = list(
        db_session.scalars(
            select(User)
            .where(
                and_(
                    User.role.in_([User.ROLE_PML, User.ROLE_OPERATOR, User.ROLE_PPL]),
                    User.is_active.is_(True),
                )
            )
            .order_by(User.role.asc(), User.name.asc())
        ).all()
    )

    return render_template(
        "tilik/admin/assignments/index.html",
        assignments=assignments,
        nks_list=nks_list,
        users=users,
        assignment_roles=NksAssignment.ROLES,
        filters={"nks_id": nks_filter, "assignment_role": role_filter},
    )


@admin_bp.route("/admin/assignments/<int:assignment_id>/deactivate", methods=["POST", "PATCH"])
@role_required(User.ROLE_ADMIN)
def admin_assignments_deactivate(assignment_id: int):
    assignment = get_or_404(NksAssignment, assignment_id, "Penugasan NKS tidak ditemukan.")
    assignment.is_active = False
    assignment.updated_at = now_wib()
    preserve_mysql_on_update_timestamps(assignment, "assigned_at")
    db_session.commit()
    flash("Penugasan NKS berhasil dinonaktifkan.", "status")
    return redirect(url_for("tilik.admin_assignments_index"))


@admin_bp.route("/admin/webentry", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def admin_webentry_index():
    actor = get_auth_user()
    if request.method == "POST":
        csv_file = request.files.get("csv_file")
        ok, err_msg = validate_uploaded_csv(csv_file)
        if not ok:
            flash_errors([err_msg or "File CSV tidak valid."])
            return redirect(url_for("tilik.admin_webentry_index"))

        raw_bytes = csv_file.read()  # type: ignore[union-attr]
        try:
            result = WebentryImportService.import_csv_bytes(
                admin=actor,
                raw_bytes=raw_bytes,
                ip_address=request.remote_addr,
            )
        except ValueError as exc:
            db_session.rollback()
            flash_errors([str(exc)])
            return redirect(url_for("tilik.admin_webentry_index"))

        flash(
            f"Sinkronisasi Webentry selesai: {result['updated']} sampel diperbarui, {result['skipped']} baris dilewati.",
            "status",
        )
        for row_err in result["errors"]:
            flash(row_err, "import_error")
        return redirect(url_for("tilik.admin_webentry_index"))

    synced_total = int(
        db_session.scalar(
            select(func.count(Sampel.id)).where(
                and_(Sampel.is_active.is_(True), Sampel.webentry_synced_at.is_not(None))
            )
        )
        or 0
    )
    clean_total = int(
        db_session.scalar(
            select(func.count(Sampel.id)).where(
                and_(Sampel.is_active.is_(True), Sampel.webentry_status == "clean")
            )
        )
        or 0
    )
    error_total = int(
        db_session.scalar(
            select(func.count(Sampel.id)).where(
                and_(Sampel.is_active.is_(True), Sampel.webentry_status == "error")
            )
        )
        or 0
    )
    unconfirmed_warnings = int(
        db_session.scalar(
            select(func.count(Sampel.id)).where(
                and_(
                    Sampel.is_active.is_(True),
                    Sampel.warning_count > 0,
                    Sampel.warning_confirmed_at.is_(None),
                )
            )
        )
        or 0
    )
    last_sync = db_session.scalar(select(func.max(Sampel.webentry_synced_at)))

    return render_template(
        "tilik/admin/webentry/index.html",
        synced_total=synced_total,
        clean_total=clean_total,
        error_total=error_total,
        unconfirmed_warnings=unconfirmed_warnings,
        last_sync=last_sync,
    )


@admin_bp.route("/admin/webentry/template", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_webentry_template():
    csv_text = (
        "kode_nks,bulan,no_urut_sampel,status_webentry,warning_count,error_since\n"
        "10001,BL-1,001,clean,0,\n"
        "10001,BL-1,002,error,1,2026-11-26\n"
    )
    resp = make_response(csv_text)
    resp.headers["Content-Type"] = "text/csv; charset=UTF-8"
    resp.headers["Content-Disposition"] = 'attachment; filename="template_impor_webentry_spkrt.csv"'
    return resp


@admin_bp.route("/admin/activity-logs", methods=["GET"])
@role_required(User.ROLE_ADMIN)
def admin_audit_index():
    action = (request.args.get("action") or "").strip()
    search = (request.args.get("search") or "").strip()

    stmt = (
        select(ActivityLog)
        .options(selectinload(ActivityLog.user))
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
    )
    if action:
        stmt = stmt.where(ActivityLog.action.ilike(f"%{action}%"))
    if search:
        stmt = stmt.where(ActivityLog.description.ilike(f"%{search}%"))

    logs = paginate_select(stmt, per_page=25, endpoint="tilik.admin_audit_index")
    return render_template(
        "tilik/admin/audit/index.html",
        logs=logs,
        filters={"action": action, "search": search},
    )
