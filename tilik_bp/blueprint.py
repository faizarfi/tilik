from __future__ import annotations

from flask import Blueprint

tilik_bp = Blueprint(
    "tilik",
    __package__ or "tilik_bp",
    url_prefix="/tilik",
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)
