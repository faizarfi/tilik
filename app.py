from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, redirect, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv(Path(__file__).resolve().parent / ".env")

from tilik_bp import tilik_bp


_DEV_SECRET_KEY = "dev-local-tilik-spkrt-2027-secret-key"
_INSECURE_SECRET_KEYS = {
    "",
    _DEV_SECRET_KEY,
    "ganti-dengan-secret-key-acak-minimal-32-karakter",
}


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    is_debug = os.environ.get("FLASK_DEBUG", "false").lower() in {"1", "true", "yes"}
    is_testing = bool(test_config and test_config.get("TESTING"))

    configured_secret = (
        (test_config.get("SECRET_KEY") if test_config else None)
        or os.environ.get("SECRET_KEY", "")
    ).strip()
    if not is_debug and not is_testing and configured_secret in _INSECURE_SECRET_KEYS:
        raise RuntimeError(
            "SECRET_KEY wajib diisi dengan nilai acak yang kuat di .env pada mode produksi."
        )

    app.config["SECRET_KEY"] = configured_secret or _DEV_SECRET_KEY
    app.config["DEBUG"] = is_debug
    if test_config:
        app.config.update(test_config)
    if not app.config["DEBUG"] and not app.config.get("TESTING"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

    app.register_blueprint(tilik_bp, url_prefix="/tilik")

    @app.route("/")
    def root_redirect():
        return redirect(url_for("tilik.index"))

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=app.config["DEBUG"])
