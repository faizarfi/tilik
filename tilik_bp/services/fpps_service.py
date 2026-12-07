from __future__ import annotations

from sqlalchemy import and_, select
from sqlalchemy.orm import selectinload

from ..config import now_wib
from ..extensions import db_session
from ..models import Sampel, User, preserve_mysql_on_update_timestamps
from ..security import log_activity


class FppsService:
    @staticmethod
    def replace_sampel(
        *,
        admin: User,
        old_sampel: Sampel,
        new_no_urut: str,
        reason: str,
        ip_address: str | None = None,
    ) -> Sampel:
        now = now_wib()
        locked_old = db_session.scalar(
            select(Sampel)
            .options(selectinload(Sampel.nks))
            .where(Sampel.id == old_sampel.id)
            .with_for_update()
        )
        if not locked_old:
            raise ValueError("Sampel tidak ditemukan.")
        if not locked_old.is_active:
            raise ValueError("Sampel ini sudah diganti sebelumnya melalui FPPS.")

        dup_id = db_session.scalar(
            select(Sampel.id).where(
                and_(
                    Sampel.nks_id == locked_old.nks_id,
                    Sampel.bulan == locked_old.bulan,
                    Sampel.no_urut_sampel == new_no_urut,
                )
            )
        )
        if dup_id is not None:
            raise ValueError("Nomor urut sampel pengganti sudah digunakan pada NKS dan bulan ini.")

        new_sampel = Sampel(
            nks_id=locked_old.nks_id,
            no_urut_sampel=new_no_urut,
            jenis=Sampel.JENIS_PENGGANTI,
            bulan=locked_old.bulan,
            is_active=True,
            posisi=Sampel.POSISI_RESPONDEN,
            pemegang_user_id=None,
            pemegang_label="Responden",
            last_position_at=now,
            created_at=now,
            updated_at=now,
        )
        db_session.add(new_sampel)
        db_session.flush()

        locked_old.is_active = False
        locked_old.replaced_by_sampel_id = new_sampel.id
        locked_old.fpps_reason = reason
        locked_old.updated_at = now
        preserve_mysql_on_update_timestamps(locked_old, "last_position_at")

        kode_nks = locked_old.nks.kode_nks if locked_old.nks else "-"
        log_activity(
            user_id=admin.id,
            action="sampel.fpps_replaced",
            subject_type="App\\Models\\Sampel",
            subject_id=new_sampel.id,
            description=(
                f"FPPS NKS {kode_nks} ({locked_old.bulan}): Sampel {locked_old.no_urut_sampel} "
                f"diganti menjadi {new_no_urut} (Pengganti). Alasan: {reason}"
            ),
            ip_address=ip_address,
        )

        db_session.commit()
        return new_sampel
