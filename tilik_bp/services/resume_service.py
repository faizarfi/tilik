from __future__ import annotations

from datetime import datetime, timedelta

from flask import url_for
from sqlalchemy import and_, select

from ..config import now_wib
from ..extensions import db_session
from ..models import NksAssignment, ProblemResume, Sampel, User, preserve_mysql_on_update_timestamps
from ..security import TilikAuthorizationError, log_activity, send_system_alert


class ResumeProblemService:
    @classmethod
    def create_resume(
        cls,
        *,
        actor: User,
        sampel: Sampel,
        kategori: str,
        uraian_masalah: str,
        ip_address: str | None = None,
    ) -> ProblemResume:
        cls._authorize_nks_member(actor, sampel.nks_id)

        now = now_wib()
        if kategori == ProblemResume.KATEGORI_ISIAN_JANGGAL:
            initial_status = ProblemResume.STATUS_MENUNGGU_PML
        elif kategori in {ProblemResume.KATEGORI_WARNING, ProblemResume.KATEGORI_KODE_MASTER}:
            initial_status = ProblemResume.STATUS_MENUNGGU_ADMIN
        else:
            initial_status = ProblemResume.STATUS_TERBUKA

        resume = ProblemResume(
            sampel_id=sampel.id,
            nks_id=sampel.nks_id,
            reported_by=actor.id,
            kategori=kategori,
            uraian_masalah=uraian_masalah,
            status=initial_status,
            created_at=now,
            updated_at=now,
        )
        db_session.add(resume)
        db_session.flush()

        kode_nks = sampel.nks.kode_nks if sampel.nks else "-"
        log_activity(
            user_id=actor.id,
            action="resume.created",
            subject_type="App\\Models\\ProblemResume",
            subject_id=resume.id,
            description=(
                f"Resume masalah baru pada NKS {kode_nks} sampel {sampel.no_urut_sampel} "
                f"({sampel.bulan}) kategori {resume.kategori_label()}"
            ),
            ip_address=ip_address,
        )

        if initial_status == ProblemResume.STATUS_MENUNGGU_PML and sampel.nks:
            pml_assign = sampel.nks.supervising_pml_assignment()
            pml_user = pml_assign.user if pml_assign else None
            if pml_user and pml_user.id != actor.id:
                send_system_alert(
                    [pml_user],
                    "Konfirmasi Lapangan PML Diperlukan",
                    (
                        f"Resume masalah pada NKS {kode_nks} sampel {sampel.no_urut_sampel} "
                        "menunggu konfirmasi PML (target <= 1 hari kerja)."
                    ),
                    url_for("tilik.resume_index"),
                    "warning",
                )
        elif initial_status == ProblemResume.STATUS_MENUNGGU_ADMIN:
            admins = list(
                db_session.scalars(
                    select(User).where(and_(User.role == User.ROLE_ADMIN, User.is_active.is_(True)))
                ).all()
            )
            if admins:
                send_system_alert(
                    admins,
                    "Konfirmasi Admin Diperlukan",
                    (
                        f"Resume {resume.kategori_label()} pada NKS {kode_nks} sampel "
                        f"{sampel.no_urut_sampel} menunggu tindak lanjut Admin."
                    ),
                    url_for("tilik.resume_index"),
                    "info",
                )

        db_session.commit()
        return resume

    @classmethod
    def confirm_by_pml(
        cls,
        *,
        actor: User,
        resume: ProblemResume,
        note: str,
        ip_address: str | None = None,
    ) -> ProblemResume:
        if not actor.has_role([User.ROLE_PML, User.ROLE_ADMIN]):
            raise TilikAuthorizationError(
                "Hanya PML penanggung jawab atau Admin yang dapat memberi konfirmasi lapangan."
            )

        if actor.has_role(User.ROLE_PML):
            has_assignment = db_session.scalar(
                select(NksAssignment.id).where(
                    and_(
                        NksAssignment.nks_id == resume.nks_id,
                        NksAssignment.user_id == actor.id,
                        NksAssignment.is_active.is_(True),
                        NksAssignment.assignment_role.in_(
                            [NksAssignment.ROLE_PML, NksAssignment.ROLE_PML_OPERATOR]
                        ),
                    )
                )
            )
            if not has_assignment:
                raise TilikAuthorizationError("Anda tidak ditugaskan sebagai PML pada NKS ini.")

        now = now_wib()
        within_one_workday = cls._count_workdays(resume.created_at or now, now) <= 1

        resume.status = ProblemResume.STATUS_DIKONFIRMASI_PML
        resume.pml_confirmed_by = actor.id
        resume.pml_confirmation_note = note
        resume.pml_confirmed_at = now
        resume.within_one_workday = within_one_workday
        resume.updated_at = now

        sla_text = "Ya" if within_one_workday else "Lewat"
        log_activity(
            user_id=actor.id,
            action="resume.pml_confirmed",
            subject_type="App\\Models\\ProblemResume",
            subject_id=resume.id,
            description=f"Konfirmasi lapangan PML pada resume #{resume.id} (SLA <= 1 hari kerja: {sla_text})",
            ip_address=ip_address,
        )

        if resume.reporter and resume.reporter.id != actor.id:
            kode_nks = resume.nks.kode_nks if resume.nks else "-"
            no_urut = resume.sampel.no_urut_sampel if resume.sampel else "-"
            send_system_alert(
                [resume.reporter],
                "Konfirmasi Lapangan PML Selesai",
                f"PML telah memberikan konfirmasi lapangan pada NKS {kode_nks} sampel {no_urut}.",
                url_for("tilik.resume_index"),
                "success",
            )

        db_session.commit()
        return resume

    @classmethod
    def resolve_resume(
        cls,
        *,
        actor: User,
        resume: ProblemResume,
        note: str,
        ip_address: str | None = None,
    ) -> ProblemResume:
        if resume.kategori == ProblemResume.KATEGORI_WARNING and not actor.has_role(User.ROLE_ADMIN):
            raise TilikAuthorizationError(
                "Warning hanya boleh dikonfirmasi oleh Admin setelah dokumen diperiksa."
            )

        if not actor.has_role(User.ROLE_ADMIN):
            is_entry_owner = db_session.scalar(
                select(NksAssignment.id).where(
                    and_(
                        NksAssignment.nks_id == resume.nks_id,
                        NksAssignment.user_id == actor.id,
                        NksAssignment.is_active.is_(True),
                        NksAssignment.assignment_role.in_(
                            [NksAssignment.ROLE_OPERATOR, NksAssignment.ROLE_PML_OPERATOR]
                        ),
                    )
                )
            )
            if not is_entry_owner:
                raise TilikAuthorizationError(
                    "Hanya pengentri NKS terkait atau Admin yang dapat menyelesaikan resume masalah ini."
                )

        now = now_wib()
        resume.status = ProblemResume.STATUS_SELESAI
        resume.resolved_by = actor.id
        resume.resolution_note = note
        resume.resolved_at = now
        resume.updated_at = now

        if resume.kategori == ProblemResume.KATEGORI_WARNING and resume.sampel:
            resume.sampel.warning_confirmed_at = now
            resume.sampel.warning_confirmed_by = actor.id
            resume.sampel.warning_note = note
            resume.sampel.updated_at = now
            preserve_mysql_on_update_timestamps(resume.sampel, "last_position_at")

        log_activity(
            user_id=actor.id,
            action="resume.resolved",
            subject_type="App\\Models\\ProblemResume",
            subject_id=resume.id,
            description=f"Resume #{resume.id} ({resume.kategori_label()}) diselesaikan dengan catatan sumber.",
            ip_address=ip_address,
        )

        db_session.commit()
        return resume

    @staticmethod
    def _authorize_nks_member(actor: User, nks_id: int) -> None:
        if actor.is_global_viewer():
            return
        assigned = db_session.scalar(
            select(NksAssignment.id).where(
                and_(
                    NksAssignment.nks_id == nks_id,
                    NksAssignment.user_id == actor.id,
                    NksAssignment.is_active.is_(True),
                )
            )
        )
        if not assigned:
            raise TilikAuthorizationError("Anda tidak memiliki penugasan pada NKS ini.")

    @staticmethod
    def _count_workdays(start: datetime, end: datetime) -> int:
        if end <= start:
            return 0
        cursor = start.date()
        end_day = end.date()
        workdays = 0
        while cursor < end_day:
            cursor += timedelta(days=1)
            if cursor.weekday() < 5:
                workdays += 1
        return workdays
