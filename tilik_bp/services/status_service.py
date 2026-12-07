from __future__ import annotations

from flask import url_for
from sqlalchemy import and_, select
from sqlalchemy.orm import selectinload

from ..config import now_wib
from ..extensions import db_session
from ..models import LogStatus, Nks, NksAssignment, Sampel, User
from ..security import TilikAuthorizationError, log_activity, send_system_alert


class StatusTrackingService:
    @classmethod
    def report_position(
        cls,
        *,
        actor: User,
        sampel: Sampel,
        posisi_baru: str,
        dilaporkan_oleh: str,
        keterangan: str | None = None,
        ip_address: str | None = None,
    ) -> LogStatus:
        cls._authorize_position_change(actor, sampel, posisi_baru)

        locked_sampel = db_session.scalar(
            select(Sampel)
            .options(selectinload(Sampel.nks).selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
            .where(Sampel.id == sampel.id)
            .with_for_update()
        )
        if not locked_sampel:
            raise ValueError("Sampel tidak ditemukan.")
        if not locked_sampel.is_active:
            raise ValueError("Sampel sudah tidak aktif (diganti lewat FPPS) dan tidak dapat diubah posisinya.")

        posisi_lama = locked_sampel.posisi
        now = now_wib()

        pemegang_user_id, pemegang_label = cls._resolve_holder(locked_sampel, posisi_baru, dilaporkan_oleh)

        locked_sampel.posisi = posisi_baru
        locked_sampel.pemegang_user_id = pemegang_user_id
        locked_sampel.pemegang_label = pemegang_label
        locked_sampel.last_position_at = now
        locked_sampel.updated_at = now

        log = LogStatus(
            sampel_id=locked_sampel.id,
            posisi_lama=posisi_lama,
            posisi_baru=posisi_baru,
            dilaporkan_oleh=dilaporkan_oleh,
            user_id=actor.id,
            keterangan=keterangan,
            changed_at=now,
            created_at=now,
        )
        db_session.add(log)

        kode_nks = locked_sampel.nks.kode_nks if locked_sampel.nks else "-"
        log_activity(
            user_id=actor.id,
            action="sampel.position_updated",
            subject_type="App\\Models\\Sampel",
            subject_id=locked_sampel.id,
            description=(
                f"NKS {kode_nks} sampel {locked_sampel.no_urut_sampel} ({locked_sampel.bulan}): "
                f"{posisi_lama} -> {posisi_baru} oleh {dilaporkan_oleh}"
            ),
            ip_address=ip_address,
        )

        if posisi_baru == Sampel.POSISI_PML and posisi_lama != Sampel.POSISI_PML:
            pml_assign = locked_sampel.nks.supervising_pml_assignment() if locked_sampel.nks else None
            pml_user = pml_assign.user if pml_assign else None
            if pml_user and pml_user.id != actor.id:
                send_system_alert(
                    [pml_user],
                    "Dokumen Dilaporkan ke PML",
                    (
                        f"{dilaporkan_oleh} melaporkan sampel {locked_sampel.no_urut_sampel} "
                        f"(NKS {kode_nks} - {locked_sampel.bulan}) telah diserahkan ke PML."
                    ),
                    url_for("tilik.sampel_show", sampel_id=locked_sampel.id),
                    "info",
                )

        return log

    @staticmethod
    def _authorize_position_change(actor: User, sampel: Sampel, posisi_baru: str) -> None:
        if actor.has_role(User.ROLE_ADMIN):
            return

        assignment = db_session.scalar(
            select(NksAssignment).where(
                and_(
                    NksAssignment.nks_id == sampel.nks_id,
                    NksAssignment.user_id == actor.id,
                    NksAssignment.is_active.is_(True),
                )
            )
        )

        if not assignment and not actor.has_role(User.ROLE_PPL):
            raise TilikAuthorizationError("Anda tidak memiliki penugasan pada NKS ini.")

        if actor.has_role(User.ROLE_OPERATOR):
            if not assignment or assignment.assignment_role != NksAssignment.ROLE_OPERATOR:
                raise TilikAuthorizationError("Operator hanya dapat memperbarui NKS yang menjadi tanggung jawabnya.")
            return

        if actor.has_role(User.ROLE_PML):
            # Supervising PML cannot alter documents in or moving into processing stage on operator NKS.
            if assignment and assignment.assignment_role == NksAssignment.ROLE_PML:
                if sampel.posisi == Sampel.POSISI_PENGOLAHAN or posisi_baru == Sampel.POSISI_PENGOLAHAN:
                    raise TilikAuthorizationError("PML pengawas tidak boleh mengubah dokumen pengolahan milik operator.")
            return

        if actor.has_role(User.ROLE_PPL):
            has_nks_access = bool(assignment) or bool(
                actor.kode_petugas and sampel.nks and sampel.nks.ppl_kode == actor.kode_petugas
            )
            if not has_nks_access:
                raise TilikAuthorizationError("Anda tidak memiliki penugasan pada NKS ini.")
            if posisi_baru == Sampel.POSISI_PENGOLAHAN or sampel.posisi == Sampel.POSISI_PENGOLAHAN:
                raise TilikAuthorizationError("PPL hanya dapat melaporkan posisi lapangan.")
            return

        raise TilikAuthorizationError("Peran Anda tidak diizinkan mengubah posisi dokumen.")

    @classmethod
    def _resolve_holder(
        cls, sampel: Sampel, posisi_baru: str, dilaporkan_oleh: str
    ) -> tuple[int | None, str]:
        nks = db_session.scalar(
            select(Nks)
            .options(selectinload(Nks.active_assignments).selectinload(NksAssignment.user))
            .where(Nks.id == sampel.nks_id)
        )

        if posisi_baru == Sampel.POSISI_RESPONDEN:
            return None, "Responden"
        if posisi_baru == Sampel.POSISI_PPL:
            return cls._resolve_ppl_holder(nks, dilaporkan_oleh)
        if posisi_baru == Sampel.POSISI_PML:
            pml_assign = nks.supervising_pml_assignment() if nks else None
            return cls._resolve_user_holder(pml_assign.user if pml_assign else None, dilaporkan_oleh)
        if posisi_baru == Sampel.POSISI_PENGOLAHAN:
            entry_assign = nks.entry_assignment() if nks else None
            return cls._resolve_user_holder(entry_assign.user if entry_assign else None, dilaporkan_oleh)
        return None, dilaporkan_oleh

    @staticmethod
    def _resolve_ppl_holder(nks: Nks | None, dilaporkan_oleh: str) -> tuple[int | None, str]:
        ppl_assign = nks.ppl_assignment() if nks else None
        assigned_ppl = ppl_assign.user if ppl_assign else None

        if not assigned_ppl and nks and nks.ppl_kode:
            assigned_ppl = db_session.scalar(
                select(User).where(
                    and_(
                        User.role == User.ROLE_PPL,
                        User.kode_petugas == nks.ppl_kode,
                        User.is_active.is_(True),
                    )
                )
            )

        if assigned_ppl:
            return assigned_ppl.id, assigned_ppl.kode_petugas or assigned_ppl.name
        return None, (nks.ppl_kode if nks and nks.ppl_kode else dilaporkan_oleh)

    @staticmethod
    def _resolve_user_holder(user: User | None, fallback_label: str) -> tuple[int | None, str]:
        if not user:
            return None, fallback_label
        return user.id, user.kode_petugas or user.name
