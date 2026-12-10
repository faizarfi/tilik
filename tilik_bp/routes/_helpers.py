from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

from flask import Response, abort, flash, g, make_response, request, send_file, session
from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage

from ..services.pdf_service import ALLOWED_IMAGE_EXTENSIONS


def flash_errors(errors: list[str]) -> None:
    for err in errors:
        flash(err, "error")


def save_old_input(data: dict[str, Any] | None = None) -> None:
    if data is not None:
        session["_tilik_old"] = data
        return
    form_dict: dict[str, Any] = {}
    for key in request.form:
        vals = request.form.getlist(key)
        if key.endswith("[]"):
            form_dict[key[:-2]] = vals
        elif len(vals) > 1:
            form_dict[key] = vals
        else:
            form_dict[key] = vals[0]
    session["_tilik_old"] = form_dict


def get_old_input() -> dict[str, Any]:
    if hasattr(g, "_tilik_old_cache"):
        return g._tilik_old_cache
    old = session.pop("_tilik_old", {})
    if not isinstance(old, dict):
        old = {}
    g._tilik_old_cache = old
    return old


def validate_uploaded_image(
    file: FileStorage | None,
    *,
    field_label: str,
    max_mb: int = 15,
) -> tuple[bool, str | None]:
    if not file or not file.filename:
        return True, None
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return False, f"{field_label} harus berupa file gambar/foto (JPG, PNG, atau WebP)."

    raw = file.read()
    file.stream.seek(0)
    if not raw:
        return False, f"{field_label} kosong atau tidak dapat dibaca."
    if len(raw) > max_mb * 1024 * 1024:
        return False, f"Ukuran {field_label} maksimal {max_mb} MB."

    try:
        img = Image.open(io.BytesIO(raw))
        img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return False, f"{field_label} bukan file gambar yang valid."

    return True, None


def validate_uploaded_csv(file: FileStorage | None) -> tuple[bool, str | None]:
    if not file or not file.filename:
        return False, "File CSV ekspor Webentry wajib dipilih."
    ext = Path(file.filename).suffix.lower()
    if ext not in {".csv", ".txt"}:
        return False, "File harus berformat .csv atau .txt."
    raw = file.read()
    file.stream.seek(0)
    if not raw:
        return False, "File CSV tidak boleh kosong."
    if len(raw) > 2 * 1024 * 1024:
        return False, "Ukuran file maksimal 2 MB."
    return True, None


def media_version_token(rel_path: str | None) -> str | None:
    if not rel_path:
        return None
    stem = Path(rel_path).stem.strip()
    return stem or None


def private_bytes_response(
    data: bytes,
    mime: str | None,
    *,
    rel_path: str | None = None,
    download_name: str | None = None,
    as_attachment: bool = False,
) -> Response:
    resp = send_file(
        io.BytesIO(data),
        mimetype=mime or "application/octet-stream",
        as_attachment=as_attachment,
        download_name=download_name,
        conditional=False,
    )
    digest_seed = f"{rel_path or ''}:{len(data)}:".encode("utf-8") + data[:2048]
    resp.set_etag(hashlib.sha256(digest_seed).hexdigest()[:16])
    max_age = 86400 if (request.args.get("v") or "").strip() else 300
    resp.headers["Cache-Control"] = f"private, max-age={max_age}"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp.make_conditional(request)


def pdf_download_response(pdf_bytes: bytes, filename: str, inline: bool = False) -> Response:
    disposition = "inline" if inline else "attachment"
    resp = make_response(pdf_bytes)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def get_or_404(model_cls, obj_id: int, message: str = "Data tidak ditemukan."):
    from ..extensions import db_session

    obj = db_session.get(model_cls, obj_id)
    if obj is None:
        abort(404, message)
    return obj
