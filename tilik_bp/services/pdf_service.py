from __future__ import annotations

import base64
import io
import mimetypes
import re
import secrets
from pathlib import Path
from typing import Any

from flask import current_app, render_template
from PIL import Image, ImageOps
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import FileStorage
from xhtml2pdf import pisa

from ..config import PACKAGE_DIR, now_wib, resolve_storage_dir
from ..extensions import db_session
from ..models import FieldReport, IncidentReport, PrivateFile, User

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
_PRIVATE_TABLE_READY_ENGINES: set[int] = set()


class PdfReportService:
    @staticmethod
    def _normalize_rel_path(rel_path: str | None) -> str | None:
        if not rel_path:
            return None
        cleaned = rel_path.replace("\\", "/").lstrip("/").strip()
        if not cleaned or len(cleaned) > 255:
            return None
        parts = [p for p in cleaned.split("/") if p]
        if not parts or any(p in {".", ".."} for p in parts):
            return None
        return "/".join(parts)

    @staticmethod
    def _ensure_private_file_table() -> bool:
        engine = current_app.extensions.get("tilik_db_engine")
        if engine is None:
            return False
        eid = id(engine)
        if eid in _PRIVATE_TABLE_READY_ENGINES:
            return True
        try:
            PrivateFile.__table__.create(bind=engine, checkfirst=True)
            _PRIVATE_TABLE_READY_ENGINES.add(eid)
            return True
        except SQLAlchemyError:
            return False

    @staticmethod
    def storage_root() -> Path:
        root = resolve_storage_dir(current_app.config)
        root.mkdir(parents=True, exist_ok=True)
        return root

    @classmethod
    def resolve_private_file(cls, rel_path: str | None) -> Path | None:
        norm = cls._normalize_rel_path(rel_path)
        if not norm:
            return None
        root = cls.storage_root()
        candidate = (root / norm).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    @classmethod
    def save_private_bytes(cls, rel_path: str, data: bytes, mime_type: str) -> None:
        norm = cls._normalize_rel_path(rel_path)
        if not norm:
            raise ValueError("Path penyimpanan lampiran tidak valid.")

        if cls._ensure_private_file_table():
            db_session.merge(
                PrivateFile(
                    path=norm,
                    mime_type=mime_type,
                    content=data,
                    size_bytes=len(data),
                    created_at=now_wib(),
                )
            )
            db_session.flush()

        try:
            dest = cls.storage_root() / norm
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        except OSError:
            pass

    @classmethod
    def read_private_bytes(cls, rel_path: str | None) -> tuple[bytes, str] | None:
        norm = cls._normalize_rel_path(rel_path)
        if not norm:
            return None

        if cls._ensure_private_file_table():
            try:
                row = db_session.get(PrivateFile, norm)
                if row and row.content:
                    return bytes(row.content), row.mime_type or "application/octet-stream"
            except SQLAlchemyError:
                pass

        target = cls.resolve_private_file(norm)
        if not target:
            return None
        data = target.read_bytes()
        if not data:
            return None
        mime, _ = mimetypes.guess_type(str(target))
        if not mime:
            ext = target.suffix.lower()
            mime = (
                "application/pdf"
                if ext == ".pdf"
                else ("image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg"))
            )
        return data, mime

    @classmethod
    def delete_private_file(cls, rel_path: str | None) -> None:
        norm = cls._normalize_rel_path(rel_path)
        if not norm:
            return

        if cls._ensure_private_file_table():
            engine = current_app.extensions.get("tilik_db_engine")
            if engine is not None:
                try:
                    with engine.begin() as conn:
                        conn.execute(PrivateFile.__table__.delete().where(PrivateFile.path == norm))
                except SQLAlchemyError:
                    pass
            try:
                cached = db_session.identity_map.get((PrivateFile, (norm,), None))
                if cached is not None:
                    db_session.expunge(cached)
            except Exception:
                pass

        target = cls.resolve_private_file(norm)
        if target and target.is_file():
            target.unlink(missing_ok=True)

    @staticmethod
    def _encode_jpeg_bounded(
        img: Image.Image,
        *,
        max_dim: int = 1280,
        max_bytes: int = 100 * 1024,
    ) -> bytes:
        base_dims = [dim for dim in (max_dim, 1024, 800, 640, 480, 360) if dim <= max_dim]
        if not base_dims:
            base_dims = [max_dim]

        best_fallback: bytes | None = None
        for dim in base_dims:
            work = img.copy()
            if max(work.size) > dim:
                work.thumbnail((dim, dim), Image.Resampling.LANCZOS)

            buf_hi = io.BytesIO()
            work.save(buf_hi, format="JPEG", quality=92, optimize=True)
            hi_bytes = buf_hi.getvalue()
            if len(hi_bytes) <= max_bytes:
                return hi_bytes

            lo_q, hi_q = 28, 91
            best_under: bytes | None = None
            while lo_q <= hi_q:
                mid_q = (lo_q + hi_q) // 2
                buf = io.BytesIO()
                work.save(buf, format="JPEG", quality=mid_q, optimize=True)
                candidate = buf.getvalue()
                if len(candidate) <= max_bytes:
                    best_under = candidate
                    lo_q = mid_q + 1
                else:
                    hi_q = mid_q - 1

            if best_under is not None:
                return best_under

            buf_low = io.BytesIO()
            work.save(buf_low, format="JPEG", quality=24, optimize=True)
            best_fallback = buf_low.getvalue()
            if len(best_fallback) <= max_bytes:
                return best_fallback

        return best_fallback or hi_bytes

    @classmethod
    def sanitize_raster_bytes(
        cls,
        raw: bytes,
        target_format: str = "jpeg",
        max_dim: int = 1400,
        max_kb: int | None = None,
    ) -> tuple[bytes, str, str]:
        """Re-encode image through Pillow to cap dimensions/size and strip camera EXIF metadata."""
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img)

        width, height = img.size
        if width > max_dim or height > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        if target_format == "png":
            if img.mode not in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "png", "image/png"

        if img.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            background.paste(img, mask=img.split()[-1] if "A" in img.getbands() else None)
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        if max_kb is not None and max_kb > 0:
            jpeg_bytes = cls._encode_jpeg_bounded(
                img,
                max_dim=max_dim,
                max_bytes=max_kb * 1024,
            )
            return jpeg_bytes, "jpg", "image/jpeg"

        img.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue(), "jpg", "image/jpeg"

    @classmethod
    def store_sanitized_photo(
        cls,
        photo: FileStorage,
        directory: str,
        old_path: str | None = None,
    ) -> str:
        raw = photo.read()
        photo.stream.seek(0)
        if not raw:
            raise ValueError("File foto kosong atau gagal dibaca.")

        clean_bytes, ext, out_mime = cls.sanitize_raster_bytes(
            raw, target_format="jpeg", max_dim=1280, max_kb=100
        )
        rel_dir = directory.strip("/")
        filename = f"{now_wib().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(5)}.{ext}"
        rel_path = f"{rel_dir}/{filename}"

        cls.save_private_bytes(rel_path, clean_bytes, out_mime)

        if old_path:
            cls.delete_private_file(old_path)

        return rel_path

    @classmethod
    def store_sanitized_signature(
        cls,
        source: FileStorage | str | None,
        directory: str,
        old_path: str | None = None,
    ) -> str | None:
        raw: bytes | None = None
        if isinstance(source, FileStorage):
            raw = source.read()
            source.stream.seek(0)
        elif isinstance(source, str) and source.startswith("data:image/"):
            match = re.match(r"^data:image/(?:png|jpeg|jpg|webp);base64,(.+)$", source, re.DOTALL)
            if match:
                try:
                    raw = base64.b64decode(match.group(1), validate=True)
                except ValueError:
                    raw = None

        if not raw:
            return None

        clean_bytes, ext, out_mime = cls.sanitize_raster_bytes(raw, target_format="png", max_dim=900)
        rel_dir = directory.strip("/")
        filename = f"{now_wib().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(5)}.{ext}"
        rel_path = f"{rel_dir}/{filename}"

        cls.save_private_bytes(rel_path, clean_bytes, out_mime)

        if old_path:
            cls.delete_private_file(old_path)

        return rel_path

    @staticmethod
    def fit_image_box(raw_bytes: bytes, max_w: int, max_h: int) -> tuple[int, int]:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
        if w <= 0 or h <= 0:
            return max_w, max_h
        scale = min(max_w / w, max_h / h, 1.0)
        return max(1, int(round(w * scale))), max(1, int(round(h * scale)))

    @classmethod
    def private_image_as_data_uri(cls, rel_path: str | None) -> str | None:
        loaded = cls.read_private_bytes(rel_path)
        if not loaded:
            return None
        data, mime = loaded
        return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"

    @classmethod
    def private_image_pdf_meta(
        cls, rel_path: str | None, *, max_w: int, max_h: int
    ) -> dict[str, Any] | None:
        loaded = cls.read_private_bytes(rel_path)
        if not loaded:
            return None
        data, mime = loaded
        if mime == "image/webp" or (rel_path and rel_path.lower().endswith(".webp")):
            data, _, mime = cls.sanitize_raster_bytes(data, target_format="png", max_dim=1200)
        elif mime not in {"image/png", "image/jpeg"}:
            mime = "image/png" if (rel_path and rel_path.lower().endswith(".png")) else "image/jpeg"
        w, h = cls.fit_image_box(data, max_w, max_h)
        return {
            "uri": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
            "w": w,
            "h": h,
        }

    @staticmethod
    def logo_data_uri() -> str | None:
        logo_path = PACKAGE_DIR / "static" / "images" / "tilik-logo-mark.png"
        if not logo_path.is_file():
            return None
        data = logo_path.read_bytes()
        return f"data:image/png;base64,{base64.b64encode(data).decode('ascii')}"

    @staticmethod
    def bps_logo_data_uri() -> str | None:
        logo_path = PACKAGE_DIR / "static" / "images" / "bps-logo.png"
        if not logo_path.is_file():
            return None
        data = logo_path.read_bytes()
        return f"data:image/png;base64,{base64.b64encode(data).decode('ascii')}"

    @staticmethod
    def render_html_to_pdf_bytes(html: str) -> bytes:
        pdf_out = io.BytesIO()
        status = pisa.CreatePDF(io.BytesIO(html.encode("utf-8")), dest=pdf_out, encoding="utf-8")
        if status.err:
            raise RuntimeError("Gagal merender dokumen PDF.")
        return pdf_out.getvalue()

    @classmethod
    def convert_photo_to_pdf(
        cls,
        *,
        photo: FileStorage,
        meta: dict[str, str],
        directory: str,
        old_path: str | None = None,
    ) -> str:
        raw = photo.read()
        photo.stream.seek(0)
        if not raw:
            raise ValueError("File foto bukti gagal dibaca.")

        clean_bytes, _, out_mime = cls.sanitize_raster_bytes(
            raw, target_format="jpeg", max_dim=1280, max_kb=100
        )
        image_data_uri = f"data:{out_mime};base64,{base64.b64encode(clean_bytes).decode('ascii')}"
        img_w, img_h = cls.fit_image_box(clean_bytes, 460, 500)

        html = render_template(
            "tilik/pdf/photo_proof.html",
            logo_data_uri=cls.logo_data_uri(),
            bps_logo_data_uri=cls.bps_logo_data_uri(),
            image_data_uri=image_data_uri,
            image_w=img_w,
            image_h=img_h,
            meta=meta,
            generated_at=now_wib(),
        )
        pdf_bytes = cls.render_html_to_pdf_bytes(html)

        rel_dir = directory.strip("/")
        filename = f"{now_wib().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(5)}.pdf"
        rel_path = f"{rel_dir}/{filename}"

        cls.save_private_bytes(rel_path, pdf_bytes, "application/pdf")

        if old_path:
            cls.delete_private_file(old_path)

        return rel_path

    @classmethod
    def render_monitoring_pdf(cls, viewer: User, data: dict[str, Any]) -> tuple[bytes, str]:
        now = now_wib()
        html = render_template(
            "tilik/pdf/monitoring.html",
            logo_data_uri=cls.logo_data_uri(),
            bps_logo_data_uri=cls.bps_logo_data_uri(),
            viewer=viewer,
            generated_at=now,
            **data,
        )
        filename = f"laporan-monitoring-spkrt-{now.strftime('%Y%m%d-%H%M')}.pdf"
        return cls.render_html_to_pdf_bytes(html), filename

    @classmethod
    def render_batch_pdf(
        cls, viewer: User, bulan: str, kecamatan: str | None, batches: list[Any]
    ) -> tuple[bytes, str]:
        now = now_wib()
        html = render_template(
            "tilik/pdf/batch.html",
            logo_data_uri=cls.logo_data_uri(),
            bps_logo_data_uri=cls.bps_logo_data_uri(),
            viewer=viewer,
            bulan=bulan,
            kecamatan=kecamatan,
            batches=batches,
            generated_at=now,
        )
        filename = f"rekap-batch-{bulan}-{now.strftime('%Y%m%d-%H%M')}.pdf"
        return cls.render_html_to_pdf_bytes(html), filename

    @classmethod
    def render_history_pdf(
        cls, viewer: User, logs: list[Any], filters: dict[str, Any]
    ) -> tuple[bytes, str]:
        now = now_wib()
        html = render_template(
            "tilik/pdf/history.html",
            logo_data_uri=cls.logo_data_uri(),
            bps_logo_data_uri=cls.bps_logo_data_uri(),
            viewer=viewer,
            logs=logs,
            filters=filters,
            generated_at=now,
        )
        filename = f"riwayat-posisi-spkrt-{now.strftime('%Y%m%d-%H%M')}.pdf"
        return cls.render_html_to_pdf_bytes(html), filename

    @classmethod
    def render_incident_pdf(cls, incident: IncidentReport) -> tuple[bytes, str]:
        now = now_wib()
        html = render_template(
            "tilik/pdf/incident.html",
            logo_data_uri=cls.logo_data_uri(),
            bps_logo_data_uri=cls.bps_logo_data_uri(),
            incident=incident,
            generated_at=now,
        )
        filename = f"laporan-insiden-{incident.id}-{now.strftime('%Y%m%d')}.pdf"
        return cls.render_html_to_pdf_bytes(html), filename

    @classmethod
    def render_field_report_pdf(cls, report: FieldReport) -> tuple[bytes, str]:
        now = now_wib()
        items = report.kegiatan_items_list
        item_count = max(1, len(items))
        text_chars = sum(
            len(str(r.get("tempat", ""))) + len(str(r.get("detail", ""))) + len(str(r.get("keterangan", "")))
            for r in items
        ) + len(report.permasalahan_lainnya or "") + len(report.tujuan or "")

        presets = [
            {
                "name": "xl",
                "photo_max_w": 344,
                "photo_max_h": 226,
                "photo_cell_h": 234,
                "font_size": "8.9pt",
                "cell_font_size": "8.7pt",
                "line_height": "1.46",
                "td_pad_v": "5.5px",
                "sheet_mb": "11px",
                "sec_font": "9.1pt",
                "sig_h": "60px",
                "check_mb": "4px",
                "foot_mt": "8px",
            },
            {
                "name": "lg",
                "photo_max_w": 342,
                "photo_max_h": 208,
                "photo_cell_h": 216,
                "font_size": "8.8pt",
                "cell_font_size": "8.6pt",
                "line_height": "1.44",
                "td_pad_v": "5px",
                "sheet_mb": "10px",
                "sec_font": "9pt",
                "sig_h": "56px",
                "check_mb": "3.5px",
                "foot_mt": "7px",
            },
            {
                "name": "md",
                "photo_max_w": 330,
                "photo_max_h": 182,
                "photo_cell_h": 190,
                "font_size": "8.6pt",
                "cell_font_size": "8.3pt",
                "line_height": "1.40",
                "td_pad_v": "4.5px",
                "sheet_mb": "8px",
                "sec_font": "8.7pt",
                "sig_h": "50px",
                "check_mb": "3px",
                "foot_mt": "6px",
            },
            {
                "name": "compact",
                "photo_max_w": 300,
                "photo_max_h": 152,
                "photo_cell_h": 160,
                "font_size": "8.4pt",
                "cell_font_size": "8.1pt",
                "line_height": "1.36",
                "td_pad_v": "4px",
                "sheet_mb": "6px",
                "sec_font": "8.5pt",
                "sig_h": "46px",
                "check_mb": "2px",
                "foot_mt": "5px",
            },
        ]

        if item_count <= 2 and text_chars < 550:
            candidate_presets = presets
        elif item_count <= 4 and text_chars < 850:
            candidate_presets = presets[1:]
        else:
            candidate_presets = presets[2:]

        logo_uri = cls.logo_data_uri()
        bps_uri = cls.bps_logo_data_uri()
        sig_pdf = cls.private_image_pdf_meta(report.signature_path, max_w=175, max_h=54)

        pdf_bytes = b""
        for idx, preset in enumerate(candidate_presets):
            foto1_pdf = cls.private_image_pdf_meta(
                report.foto_1_path, max_w=preset["photo_max_w"], max_h=preset["photo_max_h"]
            )
            foto2_pdf = cls.private_image_pdf_meta(
                report.foto_2_path, max_w=preset["photo_max_w"], max_h=preset["photo_max_h"]
            )
            html = render_template(
                "tilik/pdf/field_report.html",
                logo_data_uri=logo_uri,
                bps_logo_data_uri=bps_uri,
                report=report,
                signature_pdf=sig_pdf,
                foto1_pdf=foto1_pdf,
                foto2_pdf=foto2_pdf,
                layout=preset,
                permasalahan_options=FieldReport.PERMASALAHAN_OPTIONS,
                generated_at=now,
            )
            pdf_bytes = cls.render_html_to_pdf_bytes(html)
            page_count = len(re.findall(br"/Type\s*/Page\b(?!s)", pdf_bytes))
            if page_count <= 1 or idx == len(candidate_presets) - 1:
                break

        date_part = report.tanggal_kunjungan.strftime("%Y%m%d") if report.tanggal_kunjungan else now.strftime("%Y%m%d")
        filename = f"laporan-pendataan-spkrt-{report.id}-{date_part}.pdf"
        return pdf_bytes, filename
