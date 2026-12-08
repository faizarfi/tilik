from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any

from flask_login import UserMixin
from sqlalchemy import Boolean, CHAR, Date, DateTime, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.mysql import BIGINT, LONGBLOB, LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.orm.attributes import flag_modified

from .config import is_pre_january_field_only, now_wib
from .extensions import Base


def preserve_mysql_on_update_timestamps(target: Any, *fields: str) -> None:
    """Keep MySQL ON UPDATE CURRENT_TIMESTAMP columns from changing during unrelated updates."""
    for field in fields:
        if getattr(target, field, None) is not None:
            flag_modified(target, field)


class User(UserMixin, Base):
    __tablename__ = "users"

    ROLE_ADMIN = "admin"
    ROLE_SUPERVISOR = "supervisor"
    ROLE_PJ_SPKRT = "pj_spkrt"
    ROLE_PML = "pml"
    ROLE_OPERATOR = "operator"
    ROLE_PPL = "ppl"

    ROLES = {
        ROLE_ADMIN: "Admin",
        ROLE_SUPERVISOR: "Supervisor",
        ROLE_PJ_SPKRT: "PJ SPKRT",
        ROLE_PML: "PML",
        ROLE_OPERATOR: "Operator",
        ROLE_PPL: "PPL",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str | None] = mapped_column(String(50), unique=True, nullable=True)
    kode_petugas: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(30), nullable=False, default=ROLE_OPERATOR)
    is_pml_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    audited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remember_token: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    nks_assignments: Mapped[list[NksAssignment]] = relationship(
        "NksAssignment", back_populates="user", cascade="all, delete-orphan"
    )
    active_nks_assignments: Mapped[list[NksAssignment]] = relationship(
        "NksAssignment",
        primaryjoin="and_(User.id == NksAssignment.user_id, NksAssignment.is_active == True)",
        viewonly=True,
        order_by="NksAssignment.nks_id",
    )

    @property
    def is_authenticated(self) -> bool:  # type: ignore[override]
        return bool(self.is_active)

    def has_role(self, roles: str | list[str] | tuple[str, ...] | set[str]) -> bool:
        if isinstance(roles, str):
            return self.role == roles
        return self.role in roles

    def is_global_viewer(self) -> bool:
        return self.role in {self.ROLE_ADMIN, self.ROLE_SUPERVISOR, self.ROLE_PJ_SPKRT}

    def assigned_nks_ids(self) -> list[int]:
        return [a.nks_id for a in self.active_nks_assignments]

    def role_label(self) -> str:
        if self.role == self.ROLE_PML and self.is_pml_operator:
            return "PML-Operator"
        return self.ROLES.get(self.role, self.role.upper())

    def dashboard_endpoint(self) -> str:
        if is_pre_january_field_only() and self.role in {self.ROLE_PML, self.ROLE_PPL}:
            return "tilik.kegiatan_index"
        return {
            self.ROLE_ADMIN: "tilik.admin_dashboard",
            self.ROLE_SUPERVISOR: "tilik.supervisor_dashboard",
            self.ROLE_PJ_SPKRT: "tilik.pj_dashboard",
            self.ROLE_PML: "tilik.pml_dashboard",
            self.ROLE_OPERATOR: "tilik.operator_dashboard",
            self.ROLE_PPL: "tilik.laporan_posisi",
        }.get(self.role, "tilik.dashboard")


class Nks(Base):
    __tablename__ = "nks"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    kode_nks: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    kecamatan: Mapped[str] = mapped_column(String(100), nullable=False)
    ppl_kode: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="aktif")
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    sampels: Mapped[list[Sampel]] = relationship("Sampel", back_populates="nks", cascade="all, delete-orphan")
    assignments: Mapped[list[NksAssignment]] = relationship(
        "NksAssignment", back_populates="nks", cascade="all, delete-orphan"
    )
    active_assignments: Mapped[list[NksAssignment]] = relationship(
        "NksAssignment",
        primaryjoin="and_(Nks.id == NksAssignment.nks_id, NksAssignment.is_active == True)",
        viewonly=True,
    )
    document_batches: Mapped[list[DocumentBatch]] = relationship(
        "DocumentBatch", back_populates="nks", cascade="all, delete-orphan"
    )

    def entry_assignment(self) -> NksAssignment | None:
        for a in self.active_assignments:
            if a.assignment_role in {NksAssignment.ROLE_OPERATOR, NksAssignment.ROLE_PML_OPERATOR}:
                return a
        return None

    def supervising_pml_assignment(self) -> NksAssignment | None:
        for a in self.active_assignments:
            if a.assignment_role in {NksAssignment.ROLE_PML, NksAssignment.ROLE_PML_OPERATOR}:
                return a
        return None

    def ppl_assignment(self) -> NksAssignment | None:
        for a in self.active_assignments:
            if a.assignment_role == NksAssignment.ROLE_PPL:
                return a
        return None


class NksAssignment(Base):
    __tablename__ = "nks_assignments"

    ROLE_PML = "pml"
    ROLE_OPERATOR = "operator"
    ROLE_PML_OPERATOR = "pml_operator"
    ROLE_PPL = "ppl"

    ROLES = {
        ROLE_PML_OPERATOR: "PML-Operator (Pengawasan + Entri)",
        ROLE_OPERATOR: "Operator (Penanggung Jawab Entri)",
        ROLE_PML: "PML Pengawas Lapangan",
        ROLE_PPL: "PPL Lapangan",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    nks_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    assignment_role: Mapped[str] = mapped_column(String(30), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    nks: Mapped[Nks] = relationship("Nks", back_populates="assignments")
    user: Mapped[User] = relationship("User", back_populates="nks_assignments")

    def is_entry_owner(self) -> bool:
        return self.assignment_role in {self.ROLE_OPERATOR, self.ROLE_PML_OPERATOR}

    def role_label(self) -> str:
        return self.ROLES.get(self.assignment_role, self.assignment_role)


class Sampel(Base):
    __tablename__ = "sampels"

    POSISI_RESPONDEN = "responden"
    POSISI_PPL = "ppl"
    POSISI_PML = "pml"
    POSISI_PENGOLAHAN = "pengolahan"

    POSISI_LIST = {
        POSISI_RESPONDEN: "Di Responden",
        POSISI_PPL: "Di PPL",
        POSISI_PML: "Di PML",
        POSISI_PENGOLAHAN: "Di Pengolahan",
    }

    JENIS_UTAMA = "utama"
    JENIS_PENGGANTI = "pengganti"

    JENIS_LIST = {
        JENIS_UTAMA: "Utama",
        JENIS_PENGGANTI: "Pengganti",
    }

    BULAN_LIST = [
        "BL-1",
        "BL-2",
        "BL-3",
        "Januari",
        "Februari",
        "Maret",
        "April",
        "Mei",
        "Juni",
        "Juli",
        "Agustus",
        "September",
        "Oktober",
        "November",
        "Desember",
    ]

    POSISI_FLOW = [
        POSISI_RESPONDEN,
        POSISI_PPL,
        POSISI_PML,
        POSISI_PENGOLAHAN,
    ]

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    nks_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="CASCADE"), nullable=False)
    no_urut_sampel: Mapped[str] = mapped_column(String(10), nullable=False)
    jenis: Mapped[str] = mapped_column(String(20), nullable=False, default=JENIS_UTAMA)
    bulan: Mapped[str] = mapped_column(String(30), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    replaced_by_sampel_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("sampels.id", ondelete="SET NULL"), nullable=True
    )
    fpps_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    posisi: Mapped[str] = mapped_column(String(20), nullable=False, default=POSISI_RESPONDEN)
    pemegang_user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    pemegang_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_position_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    webentry_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    warning_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    webentry_error_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    webentry_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    warning_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    warning_confirmed_by: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    warning_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    nks: Mapped[Nks] = relationship("Nks", back_populates="sampels")
    pemegang: Mapped[User | None] = relationship("User", foreign_keys=[pemegang_user_id])
    warning_confirmer: Mapped[User | None] = relationship("User", foreign_keys=[warning_confirmed_by])
    replaced_by: Mapped[Sampel | None] = relationship(
        "Sampel", remote_side=[id], foreign_keys=[replaced_by_sampel_id]
    )
    log_statuses: Mapped[list[LogStatus]] = relationship(
        "LogStatus", back_populates="sampel", cascade="all, delete-orphan", order_by="LogStatus.changed_at.desc()"
    )
    problem_resumes: Mapped[list[ProblemResume]] = relationship(
        "ProblemResume", back_populates="sampel", cascade="all, delete-orphan", order_by="ProblemResume.created_at.desc()"
    )

    def posisi_label(self) -> str:
        return self.POSISI_LIST.get(self.posisi, self.posisi.capitalize())

    def jenis_label(self) -> str:
        return self.JENIS_LIST.get(self.jenis, self.jenis.capitalize())

    def holder_display(self) -> str:
        if self.pemegang:
            return self.pemegang.kode_petugas or self.pemegang.name
        if self.pemegang_label:
            return self.pemegang_label
        if self.posisi == self.POSISI_RESPONDEN:
            return "Responden"
        if self.posisi == self.POSISI_PPL:
            return (self.nks.ppl_kode if self.nks else None) or "PPL"
        return "-"

    def days_at_current_position(self) -> int:
        if not self.last_position_at:
            return 0
        delta = now_wib() - self.last_position_at
        return max(0, int(math.floor(delta.total_seconds() / 86400)))

    def is_stalled(self) -> bool:
        if not self.last_position_at:
            return False
        return self.last_position_at < (now_wib() - timedelta(days=3))

    def next_position(self) -> str | None:
        if self.posisi not in self.POSISI_FLOW:
            return None
        idx = self.POSISI_FLOW.index(self.posisi)
        if idx + 1 >= len(self.POSISI_FLOW):
            return None
        return self.POSISI_FLOW[idx + 1]


class LogStatus(Base):
    __tablename__ = "log_status"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    sampel_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("sampels.id", ondelete="CASCADE"), nullable=False)
    posisi_lama: Mapped[str] = mapped_column(String(20), nullable=False)
    posisi_baru: Mapped[str] = mapped_column(String(20), nullable=False)
    dilaporkan_oleh: Mapped[str] = mapped_column(String(120), nullable=False)
    user_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    keterangan: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    sampel: Mapped[Sampel] = relationship("Sampel", back_populates="log_statuses")
    user: Mapped[User | None] = relationship("User", foreign_keys=[user_id])

    def posisi_lama_label(self) -> str:
        return Sampel.POSISI_LIST.get(self.posisi_lama, self.posisi_lama.capitalize())

    def posisi_baru_label(self) -> str:
        return Sampel.POSISI_LIST.get(self.posisi_baru, self.posisi_baru.capitalize())


class DocumentBatch(Base):
    __tablename__ = "document_batches"

    STATUS_BELUM_LENGKAP = "belum_lengkap"
    STATUS_LENGKAP = "lengkap"
    STATUS_DIKEMBALIKAN = "dikembalikan"
    STATUS_SELESAI = "selesai"

    STATUS_LIST = {
        STATUS_BELUM_LENGKAP: "Belum Lengkap",
        STATUS_LENGKAP: "Lengkap (10 Dokumen)",
        STATUS_DIKEMBALIKAN: "Dikembalikan",
        STATUS_SELESAI: "Selesai Diolah",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    nks_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="CASCADE"), nullable=False)
    bulan: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_BELUM_LENGKAP)
    catatan: Mapped[str | None] = mapped_column(Text, nullable=True)
    proof_pdf_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proof_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checked_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    nks: Mapped[Nks] = relationship("Nks", back_populates="document_batches")
    checker: Mapped[User | None] = relationship("User", foreign_keys=[checked_by])

    def status_label(self) -> str:
        return self.STATUS_LIST.get(self.status, self.status.capitalize())


class ProblemResume(Base):
    __tablename__ = "problem_resumes"

    KATEGORI_SALAH_ENTRI = "salah_entri"
    KATEGORI_ISIAN_JANGGAL = "isian_lapangan_janggal"
    KATEGORI_KODE_MASTER = "kode_master_rule"
    KATEGORI_WARNING = "warning"

    KATEGORI_LIST = {
        KATEGORI_SALAH_ENTRI: "1. Salah Entri",
        KATEGORI_ISIAN_JANGGAL: "2. Isian Lapangan Janggal",
        KATEGORI_KODE_MASTER: "3. Kode, Master, Rule",
        KATEGORI_WARNING: "4. Warning",
    }

    STATUS_TERBUKA = "terbuka"
    STATUS_MENUNGGU_PML = "menunggu_konfirmasi_pml"
    STATUS_DIKONFIRMASI_PML = "dikonfirmasi_pml"
    STATUS_MENUNGGU_ADMIN = "menunggu_konfirmasi_admin"
    STATUS_SELESAI = "selesai"

    STATUS_LIST = {
        STATUS_TERBUKA: "Terbuka",
        STATUS_MENUNGGU_PML: "Menunggu Konfirmasi PML",
        STATUS_DIKONFIRMASI_PML: "Dikonfirmasi PML",
        STATUS_MENUNGGU_ADMIN: "Menunggu Konfirmasi Admin",
        STATUS_SELESAI: "Selesai",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    sampel_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("sampels.id", ondelete="CASCADE"), nullable=False)
    nks_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="CASCADE"), nullable=False)
    reported_by: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kategori: Mapped[str] = mapped_column(String(40), nullable=False)
    uraian_masalah: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_TERBUKA)
    pml_confirmed_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    pml_confirmation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    pml_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    within_one_workday: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    sampel: Mapped[Sampel] = relationship("Sampel", back_populates="problem_resumes")
    nks: Mapped[Nks] = relationship("Nks")
    reporter: Mapped[User] = relationship("User", foreign_keys=[reported_by])
    pml_confirmer: Mapped[User | None] = relationship("User", foreign_keys=[pml_confirmed_by])
    resolver: Mapped[User | None] = relationship("User", foreign_keys=[resolved_by])

    def kategori_label(self) -> str:
        return self.KATEGORI_LIST.get(self.kategori, self.kategori.capitalize())

    def status_label(self) -> str:
        return self.STATUS_LIST.get(self.status, self.status.capitalize())


class IncidentReport(Base):
    __tablename__ = "incident_reports"

    JENIS_LIST = {
        "dokumen_tercecer": "Dokumen Tercecer / Tertahan",
        "perangkat_hilang": "Kehilangan Perangkat / Laptop",
        "akses_akun": "Dugaan Akses Akun Tidak Sah",
        "kebocoran_data": "Risiko Kebocoran Data Pribadi",
        "lainnya": "Insiden Operasional Lainnya",
    }

    STATUS_DILAPORKAN = "dilaporkan"
    STATUS_DITANGANI = "ditangani"
    STATUS_SELESAI = "selesai"

    STATUS_LIST = {
        STATUS_DILAPORKAN: "Dilaporkan",
        STATUS_DITANGANI: "Sedang Ditangani",
        STATUS_SELESAI: "Selesai",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    reported_by: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    jenis_insiden: Mapped[str] = mapped_column(String(60), nullable=False)
    nks_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="SET NULL"), nullable=True)
    uraian: Mapped[str] = mapped_column(Text, nullable=False)
    proof_pdf_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_DILAPORKAN)
    handled_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    catatan_penanganan: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    reporter: Mapped[User] = relationship("User", foreign_keys=[reported_by])
    nks: Mapped[Nks | None] = relationship("Nks")
    handler: Mapped[User | None] = relationship("User", foreign_keys=[handled_by])

    def jenis_label(self) -> str:
        return self.JENIS_LIST.get(self.jenis_insiden, self.jenis_insiden.capitalize())

    def status_label(self) -> str:
        return self.STATUS_LIST.get(self.status, self.status.capitalize())


class FieldReport(Base):
    __tablename__ = "field_reports"

    DEFAULT_ANGGARAN = "2903.BMA.007.0510A.524113"
    DEFAULT_DASHBOARD_URL = "https://spkrt.web.bps.go.id/"

    PERMASALAHAN_OPTIONS = {
        "sulit_mengingat": "Responden sulit untuk mengingat konsumsi yang dibeli",
        "diluar_jam_kerja": "Responden hanya dapat ditemui diwaktu tertentu diluar jam kerja normal",
        "responden_bosan": "Responden merasa bosan",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    nks_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="SET NULL"), nullable=True)
    peran_pelapor: Mapped[str] = mapped_column(String(20), nullable=False, default=User.ROLE_PPL)
    nama_petugas: Mapped[str] = mapped_column(String(120), nullable=False)
    tujuan: Mapped[str] = mapped_column(String(255), nullable=False)
    tanggal_kunjungan: Mapped[datetime] = mapped_column(Date, nullable=False)
    anggaran_membiayai: Mapped[str] = mapped_column(String(60), nullable=False, default=DEFAULT_ANGGARAN)
    anggaran_diperiksa: Mapped[str] = mapped_column(String(60), nullable=False, default=DEFAULT_ANGGARAN)
    kecamatan: Mapped[str] = mapped_column(String(100), nullable=False)
    kegiatan_items: Mapped[str] = mapped_column(LONGTEXT, nullable=False)
    dashboard_url: Mapped[str] = mapped_column(String(255), nullable=False, default=DEFAULT_DASHBOARD_URL)
    permasalahan_checklist: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)
    permasalahan_lainnya: Mapped[str | None] = mapped_column(Text, nullable=True)
    nama_pejabat: Mapped[str | None] = mapped_column(String(120), nullable=True)
    jabatan_pejabat: Mapped[str | None] = mapped_column(String(160), nullable=True)
    signature_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    foto_1_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    foto_2_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship("User")
    nks: Mapped[Nks | None] = relationship("Nks")

    @property
    def kegiatan_items_list(self) -> list[dict[str, str]]:
        if not self.kegiatan_items:
            return []
        try:
            data = json.loads(self.kegiatan_items)
            return data if isinstance(data, list) else []
        except (ValueError, TypeError):
            return []

    @kegiatan_items_list.setter
    def kegiatan_items_list(self, value: list[dict[str, str]]) -> None:
        self.kegiatan_items = json.dumps(value or [], ensure_ascii=False)

    @property
    def permasalahan_checklist_list(self) -> list[str]:
        if not self.permasalahan_checklist:
            return []
        try:
            data = json.loads(self.permasalahan_checklist)
            return [str(x) for x in data] if isinstance(data, list) else []
        except (ValueError, TypeError):
            return []

    @permasalahan_checklist_list.setter
    def permasalahan_checklist_list(self, value: list[str]) -> None:
        self.permasalahan_checklist = json.dumps(value or [], ensure_ascii=False)

    def peran_label(self) -> str:
        return {
            User.ROLE_PPL: "PPL",
            User.ROLE_PML: "PML",
            User.ROLE_ADMIN: "Admin",
        }.get(self.peran_pelapor, self.peran_pelapor.upper())

    def can_be_viewed_by(self, user: User) -> bool:
        if user.is_global_viewer() or self.user_id == user.id:
            return True
        return (
            user.has_role(User.ROLE_PML)
            and self.nks_id is not None
            and self.nks_id in user.assigned_nks_ids()
        )

    def can_be_edited_by(self, user: User) -> bool:
        return user.has_role(User.ROLE_ADMIN) or self.user_id == user.id

    def can_be_deleted_by(self, user: User) -> bool:
        if user.has_role(User.ROLE_ADMIN):
            return True
        return user.has_role([User.ROLE_PPL, User.ROLE_PML]) and self.user_id == user.id


class Question(Base):
    __tablename__ = "questions"

    STATUS_MENUNGGU_JAWABAN = "menunggu_jawaban"
    STATUS_MENUNGGU_VALIDASI = "menunggu_validasi"
    STATUS_TERVALIDASI = "tervalidasi"
    STATUS_PERLU_REVISI = "perlu_revisi"
    STATUS_DITERUSKAN = "diteruskan"

    STATUSES = {
        STATUS_MENUNGGU_JAWABAN: "Menunggu Jawaban",
        STATUS_MENUNGGU_VALIDASI: "Menunggu Validasi",
        STATUS_TERVALIDASI: "Tervalidasi",
        STATUS_PERLU_REVISI: "Perlu Revisi",
        STATUS_DITERUSKAN: "Diteruskan",
    }

    TEMAS = [
        "Kode & Master",
        "Isian Dokumen",
        "Alur Dokumen",
        "Lapangan",
        "Kerahasiaan",
        "Aplikasi",
    ]

    JENIS_DOKUMEN = [
        "BL",
        "BL-Utama",
        "BL-Pengganti",
        "LK",
        "S",
        "Lainnya",
    ]

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    nks_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("nks.id", ondelete="SET NULL"), nullable=True)
    judul: Mapped[str] = mapped_column(String(200), nullable=False)
    tema: Mapped[str] = mapped_column(String(60), nullable=False)
    jenis_dokumen: Mapped[str] = mapped_column(String(50), nullable=False)
    uraian_kasus: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_MENUNGGU_JAWABAN)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship("User")
    nks: Mapped[Nks | None] = relationship("Nks")
    answers: Mapped[list[Answer]] = relationship(
        "Answer", back_populates="question", cascade="all, delete-orphan", order_by="Answer.created_at"
    )
    status_histories: Mapped[list[QuestionStatusHistory]] = relationship(
        "QuestionStatusHistory",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="QuestionStatusHistory.changed_at.desc()",
    )
    validations: Mapped[list[ForumValidation]] = relationship(
        "ForumValidation",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="ForumValidation.validated_at.desc()",
    )

    def status_label(self) -> str:
        return self.STATUSES.get(self.status, self.status.capitalize())


class Answer(Base):
    __tablename__ = "answers"

    VALIDATION_BELUM = "belum_divalidasi"
    VALIDATION_TERVALIDASI = "tervalidasi"
    VALIDATION_PERLU_REVISI = "perlu_revisi"
    VALIDATION_DITERUSKAN = "diteruskan"

    VALIDATION_LABELS = {
        VALIDATION_BELUM: "BELUM DIVALIDASI (BELUM JADI PEGANGAN)",
        VALIDATION_TERVALIDASI: "TERVALIDASI (PEGANGAN LAPANGAN)",
        VALIDATION_PERLU_REVISI: "PERLU REVISI",
        VALIDATION_DITERUSKAN: "DITERUSKAN KE PROVINSI",
    }

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    isi_jawaban: Mapped[str] = mapped_column(Text, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(30), nullable=False, default=VALIDATION_BELUM)
    validated_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    catatan_validasi: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    question: Mapped[Question] = relationship("Question", back_populates="answers")
    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    validator: Mapped[User | None] = relationship("User", foreign_keys=[validated_by])

    def validation_label(self) -> str:
        return self.VALIDATION_LABELS.get(self.validation_status, self.validation_status.upper())


class QuestionStatusHistory(Base):
    __tablename__ = "question_status_histories"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False)
    status_lama: Mapped[str | None] = mapped_column(String(30), nullable=True)
    status_baru: Mapped[str] = mapped_column(String(30), nullable=False)
    changed_by: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    catatan: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    question: Mapped[Question] = relationship("Question", back_populates="status_histories")
    changer: Mapped[User] = relationship("User", foreign_keys=[changed_by])


class ForumValidation(Base):
    __tablename__ = "forum_validations"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False)
    answer_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("answers.id", ondelete="CASCADE"), nullable=False)
    validator_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    keputusan: Mapped[str] = mapped_column(String(30), nullable=False)
    catatan: Mapped[str | None] = mapped_column(Text, nullable=True)
    validated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_wib)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    question: Mapped[Question] = relationship("Question", back_populates="validations")
    answer: Mapped[Answer] = relationship("Answer")
    validator: Mapped[User] = relationship("User")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    type: Mapped[str] = mapped_column(String(255), nullable=False)
    notifiable_type: Mapped[str] = mapped_column(String(255), nullable=False)
    notifiable_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False)
    data: Mapped[str] = mapped_column(Text, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def parsed_data(self) -> dict[str, Any]:
        if not self.data:
            return {}
        try:
            obj = json.loads(self.data)
            return obj if isinstance(obj, dict) else {}
        except (ValueError, TypeError):
            return {}


class ActivityLog(Base):
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    subject_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    subject_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User | None] = relationship("User")


class PrivateFile(Base):
    __tablename__ = "tilik_private_files"

    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    content: Mapped[bytes] = mapped_column(LONGBLOB, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, default=0)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AppSetting(Base):
    __tablename__ = "tilik_settings"

    KEY_DEFAULT_ANGGARAN = "default_mata_anggaran"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
