from __future__ import annotations

from flask import url_for
from sqlalchemy import and_, select

from ..config import now_wib
from ..extensions import db_session
from ..models import Answer, ForumValidation, Question, QuestionStatusHistory, User
from ..security import log_activity, send_system_alert


class ForumService:
    @staticmethod
    def create_question(
        *,
        user: User,
        judul: str,
        tema: str,
        jenis_dokumen: str,
        nks_id: int | None,
        uraian_kasus: str,
        ip_address: str | None = None,
    ) -> Question:
        now = now_wib()
        question = Question(
            user_id=user.id,
            nks_id=nks_id,
            judul=judul,
            tema=tema,
            jenis_dokumen=jenis_dokumen,
            uraian_kasus=uraian_kasus,
            status=Question.STATUS_MENUNGGU_JAWABAN,
            created_at=now,
            updated_at=now,
        )
        db_session.add(question)
        db_session.flush()

        db_session.add(
            QuestionStatusHistory(
                question_id=question.id,
                status_lama=None,
                status_baru=Question.STATUS_MENUNGGU_JAWABAN,
                changed_by=user.id,
                catatan="Pertanyaan dibuat di forum lapangan",
                changed_at=now,
                created_at=now,
            )
        )

        log_activity(
            user_id=user.id,
            action="forum.question_created",
            subject_type="App\\Models\\Question",
            subject_id=question.id,
            description=f"Pertanyaan baru: {question.judul}",
            ip_address=ip_address,
        )

        recipients = list(
            db_session.scalars(
                select(User).where(
                    and_(
                        User.role.in_([User.ROLE_ADMIN, User.ROLE_PJ_SPKRT]),
                        User.is_active.is_(True),
                        User.id != user.id,
                    )
                )
            ).all()
        )
        if recipients:
            send_system_alert(
                recipients,
                "Pertanyaan Forum Baru",
                f'Pertanyaan "{question.judul}" menunggu jawaban.',
                url_for("tilik.forum_show", question_id=question.id),
                "info",
            )

        db_session.commit()
        return question

    @staticmethod
    def submit_answer(
        *,
        user: User,
        question: Question,
        isi_jawaban: str,
        ip_address: str | None = None,
    ) -> Answer:
        now = now_wib()
        is_pj = user.has_role(User.ROLE_PJ_SPKRT)
        status_lama = question.status

        answer_status = Answer.VALIDATION_TERVALIDASI if is_pj else Answer.VALIDATION_BELUM
        question_status = Question.STATUS_TERVALIDASI if is_pj else Question.STATUS_MENUNGGU_VALIDASI

        answer = Answer(
            question_id=question.id,
            user_id=user.id,
            isi_jawaban=isi_jawaban,
            validation_status=answer_status,
            validated_by=user.id if is_pj else None,
            validated_at=now if is_pj else None,
            catatan_validasi="Dijawab dan divalidasi langsung oleh PJ SPKRT" if is_pj else None,
            created_at=now,
            updated_at=now,
        )
        db_session.add(answer)
        db_session.flush()

        question.status = question_status
        question.updated_at = now

        db_session.add(
            QuestionStatusHistory(
                question_id=question.id,
                status_lama=status_lama,
                status_baru=question_status,
                changed_by=user.id,
                catatan=(
                    "Dijawab langsung oleh PJ SPKRT (otomatis Tervalidasi)"
                    if is_pj
                    else "Jawaban dikirim, menunggu validasi PJ SPKRT"
                ),
                changed_at=now,
                created_at=now,
            )
        )

        if is_pj:
            db_session.add(
                ForumValidation(
                    question_id=question.id,
                    answer_id=answer.id,
                    validator_id=user.id,
                    keputusan=Question.STATUS_TERVALIDASI,
                    catatan="Jawaban langsung oleh PJ SPKRT",
                    validated_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            pj_users = list(
                db_session.scalars(
                    select(User).where(and_(User.role == User.ROLE_PJ_SPKRT, User.is_active.is_(True)))
                ).all()
            )
            if pj_users:
                send_system_alert(
                    pj_users,
                    "Jawaban Menunggu Validasi",
                    f'Jawaban baru pada "{question.judul}" perlu divalidasi.',
                    url_for("tilik.forum_show", question_id=question.id),
                    "warning",
                )

        log_activity(
            user_id=user.id,
            action="forum.answer_submitted",
            subject_type="App\\Models\\Answer",
            subject_id=answer.id,
            description=f"Jawaban dikirim pada pertanyaan #{question.id}",
            ip_address=ip_address,
        )

        db_session.commit()
        return answer

    @staticmethod
    def validate_answer(
        *,
        pj_user: User,
        question: Question,
        answer: Answer,
        keputusan: str,
        catatan: str | None = None,
        ip_address: str | None = None,
    ) -> ForumValidation:
        now = now_wib()
        status_lama = question.status

        answer_status_map = {
            Question.STATUS_TERVALIDASI: Answer.VALIDATION_TERVALIDASI,
            Question.STATUS_PERLU_REVISI: Answer.VALIDATION_PERLU_REVISI,
            Question.STATUS_DITERUSKAN: Answer.VALIDATION_DITERUSKAN,
        }
        if keputusan not in answer_status_map:
            raise ValueError("Keputusan validasi tidak valid.")

        answer_status = answer_status_map[keputusan]
        answer.validation_status = answer_status
        answer.validated_by = pj_user.id
        answer.validated_at = now
        answer.catatan_validasi = catatan or None
        answer.updated_at = now

        question.status = keputusan
        question.updated_at = now

        validation = ForumValidation(
            question_id=question.id,
            answer_id=answer.id,
            validator_id=pj_user.id,
            keputusan=keputusan,
            catatan=catatan or None,
            validated_at=now,
            created_at=now,
            updated_at=now,
        )
        db_session.add(validation)
        db_session.flush()

        status_label = Question.STATUSES.get(keputusan, keputusan)
        db_session.add(
            QuestionStatusHistory(
                question_id=question.id,
                status_lama=status_lama,
                status_baru=keputusan,
                changed_by=pj_user.id,
                catatan=catatan or f"Keputusan PJ SPKRT: {status_label}",
                changed_at=now,
                created_at=now,
            )
        )

        log_activity(
            user_id=pj_user.id,
            action=f"forum.validated_{keputusan}",
            subject_type="App\\Models\\ForumValidation",
            subject_id=validation.id,
            description=f"Pertanyaan #{question.id} divalidasi menjadi {status_label}",
            ip_address=ip_address,
        )

        targets = [u for u in (question.user, answer.user) if u and u.id != pj_user.id]
        if targets:
            category = (
                "success"
                if keputusan == Question.STATUS_TERVALIDASI
                else ("revision" if keputusan == Question.STATUS_PERLU_REVISI else "info")
            )
            send_system_alert(
                targets,
                f"Status Forum: {status_label}",
                f'Pertanyaan "{question.judul}" berstatus {status_label}.',
                url_for("tilik.forum_show", question_id=question.id),
                category,
            )

        db_session.commit()
        return validation
