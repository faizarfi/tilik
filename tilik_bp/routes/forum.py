from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from ..blueprint import tilik_bp as forum_bp
from ..extensions import db_session, get_auth_user, paginate_select
from ..models import Answer, Nks, Question, QuestionStatusHistory, User
from ..security import (
    PrivacyValidationService,
    can_view_nks,
    log_activity,
    nks_accessible_clause,
    role_required,
    tilik_login_required,
)
from ..services.forum_service import ForumService
from ._helpers import flash_errors, get_or_404, save_old_input


@forum_bp.route("/forum", methods=["GET"])
@tilik_login_required
def forum_index():
    status_filter = (request.args.get("status") or "all").strip() or "all"
    tema_filter = (request.args.get("tema") or "").strip()
    nks_filter = (request.args.get("nks_id") or "").strip()
    search = (request.args.get("search") or "").strip()

    counts_rows = db_session.execute(
        select(Question.status, func.count(Question.id)).group_by(Question.status)
    ).all()
    counts_by_status = {str(r[0]): int(r[1]) for r in counts_rows}
    total_all = sum(counts_by_status.values())

    stmt = (
        select(Question)
        .options(
            selectinload(Question.user),
            selectinload(Question.nks),
            selectinload(Question.answers).selectinload(Answer.user),
            selectinload(Question.answers).selectinload(Answer.validator),
        )
        .order_by(Question.created_at.desc(), Question.id.desc())
    )

    if status_filter != "all" and status_filter in Question.STATUSES:
        stmt = stmt.where(Question.status == status_filter)
    if tema_filter:
        stmt = stmt.where(Question.tema == tema_filter)
    if nks_filter:
        try:
            stmt = stmt.where(Question.nks_id == int(nks_filter))
        except ValueError:
            stmt = stmt.where(Question.id == -1)
    if search:
        pattern = f"%{search}%"
        nks_subq = select(Nks.id).where(Nks.kode_nks.ilike(pattern))
        stmt = stmt.where(
            or_(
                Question.judul.ilike(pattern),
                Question.tema.ilike(pattern),
                Question.uraian_kasus.ilike(pattern),
                Question.nks_id.in_(nks_subq),
            )
        )

    questions = paginate_select(stmt, per_page=12, endpoint="tilik.forum_index")
    nks_list = list(db_session.scalars(select(Nks).order_by(Nks.kode_nks.asc())).all())

    status_counts = {
        "all": total_all,
        Question.STATUS_MENUNGGU_JAWABAN: counts_by_status.get(Question.STATUS_MENUNGGU_JAWABAN, 0),
        Question.STATUS_MENUNGGU_VALIDASI: counts_by_status.get(Question.STATUS_MENUNGGU_VALIDASI, 0),
        Question.STATUS_TERVALIDASI: counts_by_status.get(Question.STATUS_TERVALIDASI, 0),
        Question.STATUS_PERLU_REVISI: counts_by_status.get(Question.STATUS_PERLU_REVISI, 0),
        Question.STATUS_DITERUSKAN: counts_by_status.get(Question.STATUS_DITERUSKAN, 0),
    }

    return render_template(
        "tilik/forum/index.html",
        questions=questions,
        status_counts=status_counts,
        status_filter=status_filter,
        tema_filter=tema_filter,
        nks_filter=nks_filter,
        search=search,
        temas=Question.TEMAS,
        nks_list=nks_list,
    )


@forum_bp.route("/forum/create", methods=["GET", "POST"])
@tilik_login_required
def forum_create():
    user = get_auth_user()
    nks_stmt = select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())
    if not user.is_global_viewer():
        nks_stmt = nks_stmt.where(nks_accessible_clause(user))
    nks_list = list(db_session.scalars(nks_stmt).all())

    if request.method == "POST":
        judul = (request.form.get("judul") or "").strip()
        tema = (request.form.get("tema") or "").strip()
        jenis_dokumen = (request.form.get("jenis_dokumen") or "").strip()
        nks_id_raw = (request.form.get("nks_id") or "").strip()
        uraian_kasus = (request.form.get("uraian_kasus") or "").strip()

        errors: list[str] = []
        if not judul:
            errors.append("Judul pertanyaan wajib diisi.")
        elif len(judul) > 200:
            errors.append("Judul maksimal 200 karakter.")

        if tema not in Question.TEMAS:
            errors.append("Tema pertanyaan tidak valid.")
        if jenis_dokumen not in Question.JENIS_DOKUMEN:
            errors.append("Jenis dokumen tidak valid.")

        nks_id: int | None = None
        if nks_id_raw:
            try:
                nks_id = int(nks_id_raw)
                nks_obj = db_session.get(Nks, nks_id)
                if not nks_obj:
                    errors.append("Kode NKS tidak valid.")
                elif not can_view_nks(user, nks_obj):
                    errors.append("Anda tidak memiliki akses pada NKS yang dipilih.")
            except ValueError:
                errors.append("Kode NKS tidak valid.")

        if not uraian_kasus:
            errors.append("Uraian kasus wajib diisi.")
        elif len(uraian_kasus) < 10:
            errors.append("Uraian kasus minimal 10 karakter.")
        elif len(uraian_kasus) > 3000:
            errors.append("Uraian kasus maksimal 3000 karakter.")

        if PrivacyValidationService.find_violating_fields(
            {"judul": judul, "uraian_kasus": uraian_kasus}
        ):
            errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

        if errors:
            save_old_input(
                {
                    "judul": judul,
                    "tema": tema,
                    "jenis_dokumen": jenis_dokumen,
                    "nks_id": nks_id_raw,
                    "uraian_kasus": uraian_kasus,
                }
            )
            flash_errors(errors)
            return render_template(
                "tilik/forum/create.html",
                temas=Question.TEMAS,
                jenis_dokumen=Question.JENIS_DOKUMEN,
                nks_list=nks_list,
            ), 422

        question = ForumService.create_question(
            user=user,
            judul=judul,
            tema=tema,
            jenis_dokumen=jenis_dokumen,
            nks_id=nks_id,
            uraian_kasus=uraian_kasus,
            ip_address=request.remote_addr,
        )
        flash("Pertanyaan berhasil dikirim ke forum lapangan.", "status")
        return redirect(url_for("tilik.forum_show", question_id=question.id))

    return render_template(
        "tilik/forum/create.html",
        temas=Question.TEMAS,
        jenis_dokumen=Question.JENIS_DOKUMEN,
        nks_list=nks_list,
    )


@forum_bp.route("/forum/pegangan-lapangan", methods=["GET"])
@tilik_login_required
def forum_pegangan():
    tema_filter = (request.args.get("tema") or "").strip()
    search = (request.args.get("search") or "").strip()

    stmt = (
        select(Question)
        .options(
            selectinload(Question.nks),
            selectinload(Question.user),
            selectinload(Question.answers).selectinload(Answer.validator),
        )
        .where(Question.status == Question.STATUS_TERVALIDASI)
        .order_by(Question.updated_at.desc())
    )
    if tema_filter:
        stmt = stmt.where(Question.tema == tema_filter)
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                Question.judul.ilike(pattern),
                Question.tema.ilike(pattern),
                Question.uraian_kasus.ilike(pattern),
            )
        )

    questions = paginate_select(stmt, per_page=12, endpoint="tilik.forum_pegangan")
    return render_template(
        "tilik/forum/pegangan.html",
        questions=questions,
        temas=Question.TEMAS,
        tema_filter=tema_filter,
        search=search,
    )


@forum_bp.route("/forum/validasi", methods=["GET"])
@role_required(User.ROLE_PJ_SPKRT)
def forum_validation_index():
    stmt = (
        select(Question)
        .options(
            selectinload(Question.user),
            selectinload(Question.nks),
            selectinload(Question.answers).selectinload(Answer.user),
        )
        .where(Question.status == Question.STATUS_MENUNGGU_VALIDASI)
        .order_by(Question.created_at.desc())
    )
    questions = paginate_select(stmt, per_page=12, endpoint="tilik.forum_validation_index")
    return render_template("tilik/forum/validation.html", questions=questions)


@forum_bp.route("/forum/<int:question_id>", methods=["GET"])
@tilik_login_required
def forum_show(question_id: int):
    question = db_session.scalar(
        select(Question)
        .options(
            selectinload(Question.user),
            selectinload(Question.nks),
            selectinload(Question.answers).selectinload(Answer.user),
            selectinload(Question.answers).selectinload(Answer.validator),
            selectinload(Question.status_histories).selectinload(QuestionStatusHistory.changer),
        )
        .where(Question.id == question_id)
    )
    if not question:
        abort(404, "Topik forum tidak ditemukan.")

    return render_template("tilik/forum/show.html", question=question)


@forum_bp.route("/forum/<int:question_id>/delete", methods=["POST", "DELETE"])
@role_required(User.ROLE_ADMIN)
def forum_destroy(question_id: int):
    user = get_auth_user()
    question = get_or_404(Question, question_id, "Topik forum tidak ditemukan.")
    judul = question.judul
    db_session.delete(question)
    log_activity(
        user_id=user.id,
        action="forum.moderated_deleted",
        subject_type="App\\Models\\Question",
        subject_id=question_id,
        description=f"Topik forum #{question_id} ({judul}) dihapus oleh Admin.",
        ip_address=request.remote_addr,
    )
    db_session.commit()
    flash("Topik forum berhasil dihapus oleh Admin.", "status")
    return redirect(url_for("tilik.forum_index"))


@forum_bp.route("/forum/<int:question_id>/answer", methods=["POST"])
@tilik_login_required
def forum_answer_store(question_id: int):
    user = get_auth_user()
    question = get_or_404(Question, question_id, "Topik forum tidak ditemukan.")
    isi_jawaban = (request.form.get("isi_jawaban") or "").strip()

    errors: list[str] = []
    if not isi_jawaban:
        errors.append("Jawaban wajib diisi.")
    elif len(isi_jawaban) < 5:
        errors.append("Jawaban minimal 5 karakter.")
    elif len(isi_jawaban) > 3000:
        errors.append("Jawaban maksimal 3000 karakter.")

    if PrivacyValidationService.contains_personal_data(isi_jawaban):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    if errors:
        save_old_input({"isi_jawaban": isi_jawaban})
        flash_errors(errors)
        return redirect(url_for("tilik.forum_show", question_id=question.id))

    answer = ForumService.submit_answer(
        user=user,
        question=question,
        isi_jawaban=isi_jawaban,
        ip_address=request.remote_addr,
    )
    message = (
        "Jawaban PJ SPKRT berhasil dikirim dan langsung Tervalidasi sebagai Pegangan Lapangan."
        if answer.validation_status == Answer.VALIDATION_TERVALIDASI
        else "Jawaban berhasil dikirim dengan status Menunggu Validasi PJ SPKRT."
    )
    flash(message, "status")
    return redirect(url_for("tilik.forum_show", question_id=question.id))


def _handle_pj_decision(question_id: int, keputusan: str, success_msg: str):
    user = get_auth_user()
    question = db_session.scalar(
        select(Question).options(selectinload(Question.user)).where(Question.id == question_id)
    )
    if not question:
        abort(404, "Topik forum tidak ditemukan.")

    answer_id_raw = (request.form.get("answer_id") or "").strip()
    catatan = (request.form.get("catatan") or "").strip() or None

    errors: list[str] = []
    answer: Answer | None = None
    try:
        answer_id = int(answer_id_raw)
        answer = db_session.scalar(
            select(Answer)
            .options(selectinload(Answer.user))
            .where(and_(Answer.id == answer_id, Answer.question_id == question.id))
        )
    except ValueError:
        answer = None

    if not answer:
        errors.append("Jawaban yang akan diproses tidak ditemukan.")
    if catatan and len(catatan) > 1000:
        errors.append("Catatan maksimal 1000 karakter.")
    if PrivacyValidationService.contains_personal_data(catatan):
        errors.append(PrivacyValidationService.BLOCKED_MESSAGE)

    if errors or not answer:
        flash_errors(errors)
        return redirect(url_for("tilik.forum_show", question_id=question.id))

    ForumService.validate_answer(
        pj_user=user,
        question=question,
        answer=answer,
        keputusan=keputusan,
        catatan=catatan,
        ip_address=request.remote_addr,
    )
    flash(success_msg, "status")
    return redirect(url_for("tilik.forum_show", question_id=question.id))


@forum_bp.route("/forum/<int:question_id>/validate", methods=["POST"])
@role_required(User.ROLE_PJ_SPKRT)
def forum_validate(question_id: int):
    return _handle_pj_decision(
        question_id,
        Question.STATUS_TERVALIDASI,
        "Jawaban telah divalidasi dan masuk ke Pegangan Lapangan.",
    )


@forum_bp.route("/forum/<int:question_id>/revision", methods=["POST"])
@role_required(User.ROLE_PJ_SPKRT)
def forum_revision(question_id: int):
    return _handle_pj_decision(
        question_id,
        Question.STATUS_PERLU_REVISI,
        "Status pertanyaan diubah menjadi Perlu Revisi.",
    )


@forum_bp.route("/forum/<int:question_id>/forward", methods=["POST"])
@role_required(User.ROLE_PJ_SPKRT)
def forum_forward(question_id: int):
    return _handle_pj_decision(
        question_id,
        Question.STATUS_DITERUSKAN,
        "Pertanyaan dan jawaban diteruskan ke Provinsi.",
    )
