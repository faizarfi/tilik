from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from ..config import is_webentry_env_enabled, now_wib
from ..extensions import Pagination, db_session, paginate_select
from ..models import DocumentBatch, Nks, NksAssignment, ProblemResume, Sampel, User, preserve_mysql_on_update_timestamps
from ..security import log_activity, nks_accessible_clause, problem_resume_accessible_clause
from .dashboard_service import DashboardService


@dataclass
class KecamatanSummaryRow:
    kecamatan: str
    nks_count: int
    total_dokumen: int
    di_pengolahan: int
    stalled_count: int
    has_webentry_data: bool
    clean_count: int | None
    error_count: int | None
    clean_percent: float | None
    unconfirmed_warnings: int


class WebentryService:
    @staticmethod
    def is_integrated(app_config: dict | None = None) -> bool:
        if is_webentry_env_enabled(app_config):
            return True
        exists = db_session.scalar(select(Sampel.id).where(Sampel.webentry_synced_at.is_not(None)).limit(1))
        return exists is not None

    @staticmethod
    def get_weekly_quality_summary(viewer: User) -> dict[str, Any]:
        sampel_stmt = DashboardService.build_sampel_stmt(viewer, {})
        sampel_subq = sampel_stmt.order_by(None).subquery()

        total_active = int(db_session.scalar(select(func.count()).select_from(sampel_subq)) or 0)
        synced_count = int(
            db_session.scalar(
                select(func.count()).select_from(sampel_subq).where(sampel_subq.c.webentry_synced_at.is_not(None))
            )
            or 0
        )
        clean_count = int(
            db_session.scalar(
                select(func.count()).select_from(sampel_subq).where(sampel_subq.c.webentry_status == "clean")
            )
            or 0
        )
        error_count = int(
            db_session.scalar(
                select(func.count()).select_from(sampel_subq).where(sampel_subq.c.webentry_status == "error")
            )
            or 0
        )
        unconfirmed_warnings = int(
            db_session.scalar(
                select(func.count())
                .select_from(sampel_subq)
                .where(and_(sampel_subq.c.warning_count > 0, sampel_subq.c.warning_confirmed_at.is_(None)))
            )
            or 0
        )

        clean_percent = round((clean_count / total_active) * 100, 1) if (total_active > 0 and synced_count > 0) else None

        resume_clause = problem_resume_accessible_clause(viewer)
        pml_total = int(
            db_session.scalar(
                select(func.count(ProblemResume.id)).where(
                    and_(resume_clause, ProblemResume.pml_confirmed_at.is_not(None))
                )
            )
            or 0
        )
        pml_within_one_day = int(
            db_session.scalar(
                select(func.count(ProblemResume.id)).where(
                    and_(
                        resume_clause,
                        ProblemResume.pml_confirmed_at.is_not(None),
                        ProblemResume.within_one_workday.is_(True),
                    )
                )
            )
            or 0
        )
        pml_sla_percent = round((pml_within_one_day / pml_total) * 100, 1) if pml_total > 0 else None

        open_resumes = int(
            db_session.scalar(
                select(func.count(ProblemResume.id)).where(
                    and_(resume_clause, ProblemResume.status != ProblemResume.STATUS_SELESAI)
                )
            )
            or 0
        )

        batch_complete_conds = [
            DocumentBatch.status.in_([DocumentBatch.STATUS_LENGKAP, DocumentBatch.STATUS_SELESAI])
        ]
        batch_returned_conds = [DocumentBatch.status == DocumentBatch.STATUS_DIKEMBALIKAN]
        if not viewer.is_global_viewer():
            accessible_nks_subq = select(Nks.id).where(nks_accessible_clause(viewer))
            batch_complete_conds.append(DocumentBatch.nks_id.in_(accessible_nks_subq))
            batch_returned_conds.append(DocumentBatch.nks_id.in_(accessible_nks_subq))

        batch_complete = int(
            db_session.scalar(select(func.count(DocumentBatch.id)).where(and_(*batch_complete_conds))) or 0
        )
        batch_returned = int(
            db_session.scalar(select(func.count(DocumentBatch.id)).where(and_(*batch_returned_conds))) or 0
        )

        return {
            "has_webentry_data": synced_count > 0,
            "total_active": total_active,
            "synced_count": synced_count,
            "clean_count": clean_count,
            "error_count": error_count,
            "clean_percent": clean_percent,
            "unconfirmed_warnings": unconfirmed_warnings,
            "pml_confirmed_total": pml_total,
            "pml_sla_percent": pml_sla_percent,
            "open_resumes": open_resumes,
            "batch_complete": batch_complete,
            "batch_returned": batch_returned,
        }

    @staticmethod
    def get_operator_monitoring(
        viewer: User,
        per_page: int = 15,
        filters: dict[str, Any] | None = None,
        endpoint: str = "tilik.monitoring_index",
        page_param: str = "page",
    ) -> Pagination:
        filters = filters or {}
        stmt = (
            select(NksAssignment)
            .options(selectinload(NksAssignment.nks), selectinload(NksAssignment.user))
            .where(
                and_(
                    NksAssignment.is_active.is_(True),
                    NksAssignment.assignment_role.in_(
                        [NksAssignment.ROLE_OPERATOR, NksAssignment.ROLE_PML_OPERATOR]
                    ),
                )
            )
            .order_by(NksAssignment.nks_id.asc())
        )

        if not viewer.is_global_viewer():
            stmt = stmt.where(NksAssignment.user_id == viewer.id)

        if filters.get("nks_id"):
            try:
                stmt = stmt.where(NksAssignment.nks_id == int(filters["nks_id"]))
            except (TypeError, ValueError):
                stmt = stmt.where(NksAssignment.id == -1)

        if filters.get("kecamatan"):
            kec_subq = select(Nks.id).where(Nks.kecamatan == filters["kecamatan"])
            stmt = stmt.where(NksAssignment.nks_id.in_(kec_subq))

        search = (filters.get("search") or "").strip()
        if search:
            pattern = f"%{search}%"
            nks_subq = select(Nks.id).where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))
            user_subq = select(User.id).where(or_(User.name.ilike(pattern), User.kode_petugas.ilike(pattern)))
            stmt = stmt.where(or_(NksAssignment.nks_id.in_(nks_subq), NksAssignment.user_id.in_(user_subq)))

        pagination = paginate_select(stmt, per_page=per_page, page_param=page_param, endpoint=endpoint)
        nks_ids = [a.nks_id for a in pagination.items]

        sampels_by_nks: dict[int, list[Sampel]] = {}
        if nks_ids:
            s_stmt = select(Sampel).where(and_(Sampel.is_active.is_(True), Sampel.nks_id.in_(nks_ids)))
            if filters.get("bulan"):
                s_stmt = s_stmt.where(Sampel.bulan == filters["bulan"])
            for s in db_session.scalars(s_stmt).all():
                sampels_by_nks.setdefault(s.nks_id, []).append(s)

        now = now_wib()
        for assign in pagination.items:
            docs = sampels_by_nks.get(assign.nks_id, [])
            in_pengolahan = [d for d in docs if d.posisi == Sampel.POSISI_PENGOLAHAN]
            has_webentry = any(d.webentry_status is not None for d in docs)
            clean_count = sum(1 for d in docs if d.webentry_status == "clean") if has_webentry else None
            error_docs = [d for d in docs if d.webentry_status == "error"]
            error_count = len(error_docs) if has_webentry else None
            clean_percent = round((clean_count / len(docs)) * 100, 1) if (has_webentry and docs) else None
            warning_unconfirmed = sum(
                1 for d in docs if (d.warning_count or 0) > 0 and d.warning_confirmed_at is None
            )

            oldest_error_days = None
            if has_webentry and error_docs:
                dates = [d.webentry_error_since for d in error_docs if d.webentry_error_since is not None]
                if dates:
                    oldest = min(dates)
                    oldest_error_days = max(0, int(math.floor((now - oldest).total_seconds() / 86400)))

            assign.total_dokumen = len(docs)
            assign.dokumen_diproses = len(in_pengolahan)
            assign.has_webentry_data = has_webentry
            assign.clean_count = clean_count
            assign.clean_percent = clean_percent
            assign.error_count = error_count
            assign.warning_unconfirmed = warning_unconfirmed
            assign.umur_error_hari = oldest_error_days

        return pagination

    @staticmethod
    def get_ppl_monitoring(
        viewer: User,
        per_page: int = 15,
        filters: dict[str, Any] | None = None,
        endpoint: str = "tilik.monitoring_index",
        page_param: str = "page",
    ) -> Pagination:
        filters = filters or {}
        stmt = select(Nks).order_by(Nks.kode_nks.asc())
        if not viewer.is_global_viewer():
            stmt = stmt.where(nks_accessible_clause(viewer))

        if filters.get("nks_id"):
            try:
                stmt = stmt.where(Nks.id == int(filters["nks_id"]))
            except (TypeError, ValueError):
                stmt = stmt.where(Nks.id == -1)

        if filters.get("kecamatan"):
            stmt = stmt.where(Nks.kecamatan == filters["kecamatan"])

        search = (filters.get("search") or "").strip()
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(
                or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern), Nks.ppl_kode.ilike(pattern))
            )

        pagination = paginate_select(stmt, per_page=per_page, page_param=page_param, endpoint=endpoint)
        nks_ids = [n.id for n in pagination.items]

        sampels_by_nks: dict[int, list[Sampel]] = {}
        if nks_ids:
            s_stmt = select(Sampel).where(and_(Sampel.is_active.is_(True), Sampel.nks_id.in_(nks_ids)))
            if filters.get("bulan"):
                s_stmt = s_stmt.where(Sampel.bulan == filters["bulan"])
            for s in db_session.scalars(s_stmt).all():
                sampels_by_nks.setdefault(s.nks_id, []).append(s)

        for nks in pagination.items:
            docs = sampels_by_nks.get(nks.id, [])
            diambil = sum(
                1 for d in docs if d.posisi in {Sampel.POSISI_PPL, Sampel.POSISI_PML, Sampel.POSISI_PENGOLAHAN}
            )
            diserahkan = sum(1 for d in docs if d.posisi in {Sampel.POSISI_PML, Sampel.POSISI_PENGOLAHAN})
            di_ppl = sum(1 for d in docs if d.posisi == Sampel.POSISI_PPL)
            tertahan = sum(1 for d in docs if d.posisi == Sampel.POSISI_PPL and d.is_stalled())

            has_webentry = any(d.webentry_status is not None for d in docs)
            error_count = sum(1 for d in docs if d.webentry_status == "error") if has_webentry else None
            error_per_100 = round((error_count / len(docs)) * 100, 1) if (has_webentry and docs) else None

            nks.total_dokumen = len(docs)
            nks.ruta_diambil = diambil
            nks.ruta_diserahkan = diserahkan
            nks.sedang_di_ppl = di_ppl
            nks.tertahan_di_ppl = tertahan
            nks.error_per_100 = error_per_100

        return pagination

    @staticmethod
    def get_pml_monitoring(
        viewer: User,
        per_page: int = 15,
        filters: dict[str, Any] | None = None,
        endpoint: str = "tilik.monitoring_index",
        page_param: str = "page",
    ) -> Pagination:
        filters = filters or {}
        stmt = (
            select(User)
            .options(selectinload(User.active_nks_assignments).selectinload(NksAssignment.nks))
            .where(and_(User.role == User.ROLE_PML, User.is_active.is_(True)))
            .order_by(User.kode_petugas.asc())
        )

        if not viewer.is_global_viewer():
            stmt = stmt.where(User.id == viewer.id)

        if filters.get("nks_id"):
            try:
                nid = int(filters["nks_id"])
                u_subq = select(NksAssignment.user_id).where(
                    and_(NksAssignment.is_active.is_(True), NksAssignment.nks_id == nid)
                )
                stmt = stmt.where(User.id.in_(u_subq))
            except (TypeError, ValueError):
                stmt = stmt.where(User.id == -1)

        if filters.get("kecamatan"):
            nks_subq = select(Nks.id).where(Nks.kecamatan == filters["kecamatan"])
            u_subq = select(NksAssignment.user_id).where(
                and_(NksAssignment.is_active.is_(True), NksAssignment.nks_id.in_(nks_subq))
            )
            stmt = stmt.where(User.id.in_(u_subq))

        search = (filters.get("search") or "").strip()
        if search:
            pattern = f"%{search}%"
            nks_subq = select(Nks.id).where(or_(Nks.kode_nks.ilike(pattern), Nks.kecamatan.ilike(pattern)))
            u_subq = select(NksAssignment.user_id).where(
                and_(NksAssignment.is_active.is_(True), NksAssignment.nks_id.in_(nks_subq))
            )
            stmt = stmt.where(
                or_(User.name.ilike(pattern), User.kode_petugas.ilike(pattern), User.id.in_(u_subq))
            )

        pagination = paginate_select(stmt, per_page=per_page, page_param=page_param, endpoint=endpoint)
        all_nks_ids = list({a.nks_id for u in pagination.items for a in u.active_nks_assignments})
        pml_ids = [u.id for u in pagination.items]

        sampels_by_nks: dict[int, list[Sampel]] = {}
        if all_nks_ids:
            s_stmt = select(Sampel).where(and_(Sampel.is_active.is_(True), Sampel.nks_id.in_(all_nks_ids)))
            if filters.get("bulan"):
                s_stmt = s_stmt.where(Sampel.bulan == filters["bulan"])
            for s in db_session.scalars(s_stmt).all():
                sampels_by_nks.setdefault(s.nks_id, []).append(s)

        pml_resumes: dict[int, list[ProblemResume]] = {}
        if pml_ids:
            r_stmt = select(ProblemResume).where(
                and_(
                    ProblemResume.pml_confirmed_by.in_(pml_ids),
                    ProblemResume.pml_confirmed_at.is_not(None),
                )
            )
            for r in db_session.scalars(r_stmt).all():
                if r.pml_confirmed_by is not None:
                    pml_resumes.setdefault(r.pml_confirmed_by, []).append(r)

        for pml in pagination.items:
            nks_ids = [a.nks_id for a in pml.active_nks_assignments]
            docs = [d for nid in nks_ids for d in sampels_by_nks.get(nid, [])]

            diperiksa = sum(1 for d in docs if d.posisi == Sampel.POSISI_PENGOLAHAN)
            menunggu = [d for d in docs if d.posisi == Sampel.POSISI_PML]
            max_wait_days = max((d.days_at_current_position() for d in menunggu), default=0)

            confirmed = pml_resumes.get(pml.id, [])
            within_one_day = sum(1 for r in confirmed if r.within_one_workday)
            sla_percent = round((within_one_day / len(confirmed)) * 100, 1) if confirmed else None

            pml.nks_count = len(nks_ids)
            pml.ruta_diperiksa = diperiksa
            pml.ruta_menunggu = len(menunggu)
            pml.lama_menunggu_max = max_wait_days
            pml.konfirmasi_total = len(confirmed)
            pml.konfirmasi_sla_percent = sla_percent

        return pagination

    @staticmethod
    def get_kecamatan_summary(viewer: User, filters: dict[str, Any] | None = None) -> list[KecamatanSummaryRow]:
        filters = filters or {}
        stmt = select(Nks).where(Nks.status == "aktif")
        if not viewer.is_global_viewer():
            stmt = stmt.where(nks_accessible_clause(viewer))

        if filters.get("nks_id"):
            try:
                stmt = stmt.where(Nks.id == int(filters["nks_id"]))
            except (TypeError, ValueError):
                stmt = stmt.where(Nks.id == -1)

        if filters.get("kecamatan"):
            stmt = stmt.where(Nks.kecamatan == filters["kecamatan"])

        search = (filters.get("search") or "").strip()
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(
                or_(Nks.kecamatan.ilike(pattern), Nks.kode_nks.ilike(pattern), Nks.ppl_kode.ilike(pattern))
            )

        nks_list = list(db_session.scalars(stmt).all())
        nks_ids = [n.id for n in nks_list]

        sampels_by_nks: dict[int, list[Sampel]] = {}
        if nks_ids:
            s_stmt = select(Sampel).where(and_(Sampel.is_active.is_(True), Sampel.nks_id.in_(nks_ids)))
            if filters.get("bulan"):
                s_stmt = s_stmt.where(Sampel.bulan == filters["bulan"])
            for s in db_session.scalars(s_stmt).all():
                sampels_by_nks.setdefault(s.nks_id, []).append(s)

        by_kec: dict[str, list[Nks]] = {}
        for n in nks_list:
            by_kec.setdefault(n.kecamatan, []).append(n)

        rows: list[KecamatanSummaryRow] = []
        for kecamatan in sorted(by_kec.keys()):
            kec_nks = by_kec[kecamatan]
            docs = [d for n in kec_nks for d in sampels_by_nks.get(n.id, [])]
            total_docs = len(docs)
            has_webentry = any(d.webentry_synced_at is not None for d in docs)
            clean_count = sum(1 for d in docs if d.webentry_status == "clean") if has_webentry else None
            error_count = sum(1 for d in docs if d.webentry_status == "error") if has_webentry else None
            clean_percent = round((clean_count / total_docs) * 100, 1) if (has_webentry and total_docs > 0) else None
            unconfirmed_warnings = sum(
                1 for d in docs if (d.warning_count or 0) > 0 and d.warning_confirmed_at is None
            )

            rows.append(
                KecamatanSummaryRow(
                    kecamatan=kecamatan,
                    nks_count=len(kec_nks),
                    total_dokumen=total_docs,
                    di_pengolahan=sum(1 for d in docs if d.posisi == Sampel.POSISI_PENGOLAHAN),
                    stalled_count=sum(1 for d in docs if d.is_stalled()),
                    has_webentry_data=has_webentry,
                    clean_count=clean_count,
                    error_count=error_count,
                    clean_percent=clean_percent,
                    unconfirmed_warnings=unconfirmed_warnings,
                )
            )
        return rows


class WebentryImportService:
    _FORBIDDEN_COL_RE = re.compile(r"\b(nama|alamat|nik|hp|telp|pendapatan|pengeluaran)\b", re.IGNORECASE)

    _DATE_FORMATS = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d-%m-%Y",
        "%Y/%m/%d",
    )

    @classmethod
    def _parse_error_since(cls, raw: str) -> datetime | None:
        cleaned = raw.strip()
        if not cleaned or cleaned.lower() in {"-", "\u2014", "n/a", "null", "none"}:
            return None
        try:
            return datetime.fromisoformat(cleaned[:19])
        except ValueError:
            pass
        for fmt in cls._DATE_FORMATS:
            try:
                return datetime.strptime(cleaned, fmt)
            except ValueError:
                continue
        raise ValueError(cleaned)

    @classmethod
    def import_csv_bytes(
        cls,
        *,
        admin: User,
        raw_bytes: bytes,
        ip_address: str | None = None,
    ) -> dict[str, Any]:
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
        delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        header = next(reader, None)
        if not header:
            raise ValueError("File CSV kosong atau tidak memiliki header.")

        normalized_header = [col.lstrip("\ufeff").strip().lower() for col in header]
        for col_name in normalized_header:
            if cls._FORBIDDEN_COL_RE.search(col_name):
                raise ValueError(
                    f"Kolom terlarang '{col_name}' terdeteksi. File impor Webentry tidak boleh memuat data pribadi responden."
                )

        required_cols = ["kode_nks", "bulan", "no_urut_sampel", "status_webentry"]
        for req in required_cols:
            if req not in normalized_header:
                raise ValueError(f"Kolom wajib '{req}' tidak ditemukan pada header CSV.")

        idx = {col: pos for pos, col in enumerate(normalized_header)}
        nks_map = {n.kode_nks: n.id for n in db_session.scalars(select(Nks)).all()}

        updated = 0
        skipped = 0
        row_errors: list[str] = []
        now = now_wib()

        for line_num, row in enumerate(reader, start=2):
            if not row or len(row) < 4 or all(not c.strip() for c in row):
                continue

            kode_nks = (row[idx["kode_nks"]] if idx["kode_nks"] < len(row) else "").strip()
            bulan = (row[idx["bulan"]] if idx["bulan"] < len(row) else "").strip()
            no_urut_raw = (row[idx["no_urut_sampel"]] if idx["no_urut_sampel"] < len(row) else "").strip()
            no_urut = no_urut_raw.zfill(3) if no_urut_raw else ""
            status_raw = (row[idx["status_webentry"]] if idx["status_webentry"] < len(row) else "").strip().lower()

            warning_count = 0
            if "warning_count" in idx and idx["warning_count"] < len(row):
                try:
                    warning_count = max(0, int((row[idx["warning_count"]] or "0").strip() or 0))
                except ValueError:
                    warning_count = 0

            error_since_raw = ""
            if "error_since" in idx and idx["error_since"] < len(row):
                error_since_raw = (row[idx["error_since"]] or "").strip()

            if kode_nks not in nks_map:
                skipped += 1
                row_errors.append(f"Baris {line_num}: Kode NKS '{kode_nks}' tidak ditemukan.")
                continue

            if status_raw not in {"clean", "error"}:
                skipped += 1
                row_errors.append(f"Baris {line_num}: status_webentry harus 'clean' atau 'error'.")
                continue

            sampel = db_session.scalar(
                select(Sampel).where(
                    and_(
                        Sampel.is_active.is_(True),
                        Sampel.nks_id == nks_map[kode_nks],
                        Sampel.bulan == bulan,
                        Sampel.no_urut_sampel == no_urut,
                    )
                )
            )
            if not sampel:
                skipped += 1
                row_errors.append(f"Baris {line_num}: Sampel {no_urut} ({kode_nks} - {bulan}) tidak ditemukan.")
                continue

            error_since = None
            if status_raw == "error":
                if error_since_raw:
                    try:
                        parsed_since = cls._parse_error_since(error_since_raw)
                    except ValueError:
                        skipped += 1
                        row_errors.append(
                            f"Baris {line_num}: Format tanggal error_since '{error_since_raw}' tidak valid (gunakan YYYY-MM-DD atau DD/MM/YYYY)."
                        )
                        continue
                    error_since = parsed_since or sampel.webentry_error_since or now
                else:
                    error_since = sampel.webentry_error_since or now

            sampel.webentry_status = status_raw
            sampel.warning_count = warning_count
            sampel.webentry_error_since = error_since
            sampel.webentry_synced_at = now
            sampel.updated_at = now
            preserve_mysql_on_update_timestamps(sampel, "last_position_at")
            updated += 1

        log_activity(
            user_id=admin.id,
            action="webentry.csv_imported",
            subject_type="App\\Models\\Sampel",
            subject_id=None,
            description=f"Impor CSV Webentry: {updated} sampel diperbarui, {skipped} baris dilewati.",
            ip_address=ip_address,
        )

        db_session.commit()

        return {
            "updated": updated,
            "skipped": skipped,
            "errors": row_errors[:10],
        }
