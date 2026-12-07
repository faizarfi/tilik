from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from ..config import now_wib
from ..extensions import db_session
from ..models import Nks, Sampel, User
from ..security import nks_accessible_clause


class DashboardService:
    @staticmethod
    def resolve_per_page(value: Any, default: int = 15) -> int:
        try:
            per_page = int(value)
        except (TypeError, ValueError):
            return default
        return per_page if per_page in {15, 20, 25, 50, 100} else default

    @staticmethod
    def build_sampel_stmt(user: User, filters: dict[str, Any] | None = None):
        filters = filters or {}
        accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(user))

        stmt = (
            select(Sampel)
            .options(selectinload(Sampel.nks), selectinload(Sampel.pemegang))
            .where(Sampel.is_active.is_(True))
        )

        if not user.is_global_viewer():
            stmt = stmt.where(Sampel.nks_id.in_(accessible_nks_subq))

        if filters.get("nks_id"):
            try:
                stmt = stmt.where(Sampel.nks_id == int(filters["nks_id"]))
            except (TypeError, ValueError):
                stmt = stmt.where(Sampel.id == -1)

        if filters.get("kecamatan"):
            kec_subq = select(Nks.id).where(Nks.kecamatan == filters["kecamatan"])
            stmt = stmt.where(Sampel.nks_id.in_(kec_subq))

        if filters.get("bulan"):
            stmt = stmt.where(Sampel.bulan == filters["bulan"])

        if filters.get("posisi"):
            stmt = stmt.where(Sampel.posisi == filters["posisi"])

        jenis = filters.get("jenis")
        if jenis and jenis in Sampel.JENIS_LIST:
            stmt = stmt.where(Sampel.jenis == jenis)

        status_diam = filters.get("status_diam")
        threshold = now_wib() - timedelta(days=3)
        if status_diam == "tertahan":
            stmt = stmt.where(Sampel.last_position_at < threshold)
        elif status_diam == "normal":
            stmt = stmt.where(or_(Sampel.last_position_at.is_(None), Sampel.last_position_at >= threshold))

        pemegang = (filters.get("pemegang") or "").strip()
        if pemegang:
            holder_users_subq = select(User.id).where(
                or_(User.kode_petugas == pemegang, User.name == pemegang)
            )
            stmt = stmt.where(
                or_(
                    Sampel.pemegang_label == pemegang,
                    Sampel.pemegang_user_id.in_(holder_users_subq),
                )
            )

        search = (filters.get("search") or "").strip()
        if search:
            pattern = f"%{search}%"
            user_match_subq = select(User.id).where(
                or_(User.name.ilike(pattern), User.kode_petugas.ilike(pattern))
            )
            nks_match_subq = select(Nks.id).where(
                or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern))
            )
            stmt = stmt.where(
                or_(
                    Sampel.no_urut_sampel.ilike(pattern),
                    Sampel.pemegang_label.ilike(pattern),
                    Sampel.pemegang_user_id.in_(user_match_subq),
                    Sampel.nks_id.in_(nks_match_subq),
                )
            )

        return stmt

    @staticmethod
    def apply_sampel_sort(stmt, sort: str | None = "lama", direction: str | None = "asc"):
        desc_dir = (direction or "asc").lower() == "desc"

        def _dir(col):
            return col.desc() if desc_dir else col.asc()

        if sort == "nks":
            nks_code_subq = select(Nks.kode_nks).where(Nks.id == Sampel.nks_id).scalar_subquery()
            return stmt.order_by(
                _dir(nks_code_subq),
                _dir(Sampel.bulan),
                _dir(Sampel.no_urut_sampel),
            )
        if sort == "no_urut":
            return stmt.order_by(_dir(Sampel.no_urut_sampel), Sampel.nks_id.asc())
        if sort == "jenis":
            return stmt.order_by(_dir(Sampel.jenis), Sampel.last_position_at.asc())
        if sort == "posisi":
            return stmt.order_by(_dir(Sampel.posisi), Sampel.last_position_at.asc())
        if sort == "pemegang":
            return stmt.order_by(_dir(Sampel.pemegang_label), Sampel.last_position_at.asc())
        return stmt.order_by(_dir(Sampel.last_position_at))

    @classmethod
    def get_position_summary(cls, user: User, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        stats_filters = dict(filters or {})
        for key in ("posisi", "status_diam", "jenis", "pemegang", "sort", "dir", "per_page"):
            stats_filters.pop(key, None)

        base_stmt = cls.build_sampel_stmt(user, stats_filters)
        base_subq = base_stmt.order_by(None).subquery()

        grouped_rows = db_session.execute(
            select(base_subq.c.posisi, func.count().label("total")).group_by(base_subq.c.posisi)
        ).all()
        grouped = {row.posisi: int(row.total) for row in grouped_rows}

        responden = grouped.get(Sampel.POSISI_RESPONDEN, 0)
        ppl = grouped.get(Sampel.POSISI_PPL, 0)
        pml = grouped.get(Sampel.POSISI_PML, 0)
        pengolahan = grouped.get(Sampel.POSISI_PENGOLAHAN, 0)
        total = responden + ppl + pml + pengolahan

        threshold = now_wib() - timedelta(days=3)
        stalled_count = int(
            db_session.scalar(
                select(func.count())
                .select_from(base_subq)
                .where(base_subq.c.last_position_at < threshold)
            )
            or 0
        )

        def pct(count: int) -> float:
            return round((count / total) * 100, 1) if total > 0 else 0.0

        kec_rows = db_session.execute(
            select(Nks.kecamatan, base_subq.c.posisi, func.count().label("total"))
            .join(Nks, base_subq.c.nks_id == Nks.id)
            .group_by(Nks.kecamatan, base_subq.c.posisi)
            .order_by(Nks.kecamatan.asc())
        ).all()

        kecamatan_chart: dict[str, dict[str, Any]] = {}
        for row in kec_rows:
            kec = row.kecamatan
            if kec not in kecamatan_chart:
                kecamatan_chart[kec] = {
                    "kecamatan": kec,
                    "responden": 0,
                    "ppl": 0,
                    "pml": 0,
                    "pengolahan": 0,
                }
            if row.posisi in kecamatan_chart[kec]:
                kecamatan_chart[kec][row.posisi] = int(row.total)

        return {
            "total": total,
            "stalled_count": stalled_count,
            "positions": {
                Sampel.POSISI_RESPONDEN: {
                    "label": "DI RESPONDEN",
                    "count": responden,
                    "percent": pct(responden),
                },
                Sampel.POSISI_PPL: {
                    "label": "DI PPL",
                    "count": ppl,
                    "percent": pct(ppl),
                },
                Sampel.POSISI_PML: {
                    "label": "DI PML",
                    "count": pml,
                    "percent": pct(pml),
                },
                Sampel.POSISI_PENGOLAHAN: {
                    "label": "DI PENGOLAHAN",
                    "count": pengolahan,
                    "percent": pct(pengolahan),
                },
            },
            "kecamatan_chart": list(kecamatan_chart.values()),
        }

    @staticmethod
    def get_filter_options(user: User) -> dict[str, Any]:
        nks_stmt = select(Nks).where(Nks.status == "aktif").order_by(Nks.kode_nks.asc())
        if not user.is_global_viewer():
            nks_stmt = nks_stmt.where(nks_accessible_clause(user))
        nks_list = list(db_session.scalars(nks_stmt).all())

        kecamatans = sorted({n.kecamatan for n in nks_list})

        accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(user))
        bulan_stmt = select(Sampel.bulan).distinct().order_by(Sampel.bulan.asc())
        if not user.is_global_viewer():
            bulan_stmt = bulan_stmt.where(Sampel.nks_id.in_(accessible_nks_subq))
        bulans = list(db_session.scalars(bulan_stmt).all())
        if not bulans:
            bulans = ["BL-1", "BL-2", "BL-3"]

        holder_stmt = (
            select(Sampel.pemegang_label)
            .where(
                and_(
                    Sampel.is_active.is_(True),
                    Sampel.pemegang_label.is_not(None),
                    Sampel.pemegang_label != "",
                )
            )
            .distinct()
            .order_by(Sampel.pemegang_label.asc())
        )
        if not user.is_global_viewer():
            holder_stmt = holder_stmt.where(Sampel.nks_id.in_(accessible_nks_subq))
        pemegangs = list(db_session.scalars(holder_stmt).all())

        return {
            "nks": nks_list,
            "kecamatans": kecamatans,
            "bulans": bulans,
            "pemegangs": pemegangs,
        }
