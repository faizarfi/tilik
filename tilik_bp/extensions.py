from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any

from flask import current_app, g, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from flask_login import LoginManager, current_user as fl_current_user, login_user as fl_login_user, logout_user as fl_logout_user
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, scoped_session, sessionmaker
from werkzeug.local import LocalProxy

from .config import build_mysql_uri, resolve_storage_dir


class Base(DeclarativeBase):
    pass


class _StatelessAssetSessionInterface(SecureCookieSessionInterface):
    def save_session(self, app, sess, response):
        if request.endpoint == "tilik.static" and response.status_code < 400:
            response.vary.discard("Cookie")
            return
        super().save_session(app, sess, response)


csrf = CSRFProtect()


def _get_db_session() -> Session:
    if "tilik_db_session" in current_app.extensions:
        return current_app.extensions["tilik_db_session"]()
    raise RuntimeError("TILIK database session is not initialized on current Flask app.")


db_session: Session = LocalProxy(_get_db_session)  # type: ignore[assignment]


def init_tilik_extensions(app) -> None:
    """Initialize SQLAlchemy session, CSRF protection, and Flask-Login safely alongside any host app."""
    if app.extensions.get("tilik_initialized"):
        return

    if not app.config.get("SECRET_KEY"):
        env_secret = (os.environ.get("SECRET_KEY") or os.environ.get("TILIK_SECRET_KEY") or "").strip()
        if env_secret:
            app.config["SECRET_KEY"] = env_secret
        elif app.debug or app.testing:
            app.config["SECRET_KEY"] = "dev-local-tilik-spkrt-2027-secret-key"
        else:
            raise RuntimeError(
                "SECRET_KEY atau TILIK_SECRET_KEY wajib dikonfigurasi sebelum menjalankan aplikasi di produksi."
            )

    app.config["SESSION_COOKIE_HTTPONLY"] = True
    if not app.config.get("SESSION_COOKIE_SAMESITE"):
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    secure_env = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower()
    if secure_env in {"1", "true", "yes"}:
        app.config["SESSION_COOKIE_SECURE"] = True
    elif secure_env in {"0", "false", "no"}:
        app.config["SESSION_COOKIE_SECURE"] = False
    elif not app.config.get("SESSION_COOKIE_SECURE"):
        app_url = os.environ.get("APP_URL", "").strip().lower()
        app.config["SESSION_COOKIE_SECURE"] = app_url.startswith("https://")

    if not app.config.get("MAX_CONTENT_LENGTH"):
        app.config["MAX_CONTENT_LENGTH"] = 35 * 1024 * 1024
    app.config.setdefault("TILIK_STORAGE_DIR", str(resolve_storage_dir(app.config)))

    db_uri = (
        app.config.get("TILIK_DATABASE_URI")
        or os.environ.get("TILIK_DATABASE_URI")
        or os.environ.get("DATABASE_URL")
        or app.config.get("SQLALCHEMY_DATABASE_URI")
        or build_mysql_uri()
    )

    engine_kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "future": True,
    }
    if db_uri.startswith("mysql"):
        engine_kwargs["pool_recycle"] = 280
        if os.environ.get("VERCEL"):
            engine_kwargs["pool_size"] = 2
            engine_kwargs["max_overflow"] = 3

        url_obj = make_url(db_uri)
        q = dict(url_obj.query)
        raw_ca = q.get("ssl_ca")
        if isinstance(raw_ca, (list, tuple)):
            raw_ca = raw_ca[0] if raw_ca else None
        needs_ssl = (
            bool(raw_ca)
            or (url_obj.host or "").endswith("tidbcloud.com")
            or os.environ.get("DB_SSL", "").strip().lower() in {"1", "true", "yes"}
        )
        if needs_ssl:
            ca_path: str | None = raw_ca if (raw_ca and os.path.exists(raw_ca)) else None
            if not ca_path:
                for candidate in (
                    "/etc/ssl/certs/ca-certificates.crt",
                    "/etc/pki/tls/certs/ca-bundle.crt",
                ):
                    if os.path.exists(candidate):
                        ca_path = candidate
                        break
            if not ca_path:
                try:
                    # pyrefly: ignore[missing-import]
                    import certifi

                    ca_path = certifi.where()
                except ImportError:
                    ca_path = None
            if ca_path:
                q["ssl_ca"] = ca_path
                db_uri = url_obj.set(query=q).render_as_string(hide_password=False)

    engine = create_engine(db_uri, **engine_kwargs)

    if db_uri.startswith("mysql"):
        @event.listens_for(engine, "connect")
        def _set_mysql_session_settings(dbapi_conn, _conn_record):
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("SET time_zone = '+07:00'")
                cursor.execute("SET NAMES utf8mb4")
            finally:
                cursor.close()

    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    scoped = scoped_session(session_factory)
    app.extensions["tilik_db_engine"] = engine
    app.extensions["tilik_db_session"] = scoped

    @app.teardown_appcontext
    def _cleanup_tilik_session(_exc=None):
        scoped.remove()

    if "csrf" not in app.extensions:
        csrf.init_app(app)

    if not hasattr(app, "login_manager"):
        lm = LoginManager()
        lm.login_view = "tilik.login"
        lm.login_message = "Silakan masuk menggunakan akun petugas Anda."
        lm.login_message_category = "warning"
        lm.init_app(app)

        @lm.user_loader
        def _load_tilik_user(user_id: str):
            from .models import User

            try:
                uid = int(user_id)
            except (TypeError, ValueError):
                return None
            user = scoped().get(User, uid)
            if user and user.is_active:
                return user
            return None

        app.extensions["tilik_owns_login_manager"] = True
    else:
        app.extensions["tilik_owns_login_manager"] = False

    if type(app.session_interface) is SecureCookieSessionInterface:
        app.session_interface = _StatelessAssetSessionInterface()

    app.extensions["tilik_initialized"] = True


def get_auth_user():
    """Return active authenticated User from Flask-Login or isolated blueprint session."""
    if hasattr(g, "_tilik_user_loaded"):
        return g._tilik_user

    from .models import User

    user = None
    owns_lm = current_app.extensions.get("tilik_owns_login_manager", False)
    if owns_lm and getattr(fl_current_user, "is_authenticated", False):
        if isinstance(fl_current_user, User) and fl_current_user.is_active:
            user = fl_current_user
    else:
        uid = session.get("tilik_user_id")
        if uid is not None:
            candidate = db_session.get(User, int(uid))
            if candidate and candidate.is_active:
                user = candidate

    g._tilik_user = user
    g._tilik_user_loaded = True
    return user


def login_tilik_user(user, remember: bool = False) -> None:
    session["tilik_user_id"] = user.id
    session.permanent = bool(remember)
    if current_app.extensions.get("tilik_owns_login_manager", False):
        fl_login_user(user, remember=remember)
    g._tilik_user = user
    g._tilik_user_loaded = True


def logout_tilik_user() -> None:
    session.pop("tilik_user_id", None)
    if current_app.extensions.get("tilik_owns_login_manager", False):
        fl_logout_user()
    g._tilik_user = None
    g._tilik_user_loaded = True


@dataclass
class Pagination:
    items: list[Any]
    page: int
    per_page: int
    total: int
    endpoint: str
    query_params: dict[str, Any]
    page_param: str = "page"
    fragment: str = ""
    view_args: dict[str, Any] = field(default_factory=dict)

    @property
    def pages(self) -> int:
        if self.total <= 0 or self.per_page <= 0:
            return 1
        return max(1, math.ceil(self.total / self.per_page))

    @property
    def has_pages(self) -> bool:
        return self.total > self.per_page

    @property
    def on_first_page(self) -> bool:
        return self.page <= 1

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def prev_num(self) -> int:
        return max(1, self.page - 1)

    @property
    def next_num(self) -> int:
        return min(self.pages, self.page + 1)

    @property
    def first_item(self) -> int | None:
        if self.total == 0:
            return None
        return (self.page - 1) * self.per_page + 1

    @property
    def last_item(self) -> int | None:
        if self.total == 0:
            return None
        return min(self.total, self.page * self.per_page)

    def url_for_page(self, target_page: int) -> str:
        params: dict[str, Any] = dict(self.view_args)
        for k, v in self.query_params.items():
            if v is not None and v != "" and k != self.page_param:
                params[k] = v
        params[self.page_param] = target_page
        url = url_for(self.endpoint, **params)
        if self.fragment:
            return f"{url}#{self.fragment}"
        return url

    def iter_pages(
        self,
        left_edge: int = 1,
        left_current: int = 2,
        right_current: int = 2,
        right_edge: int = 1,
    ):
        last = 0
        for num in range(1, self.pages + 1):
            if (
                num <= left_edge
                or (self.page - left_current <= num <= self.page + right_current)
                or num > self.pages - right_edge
            ):
                if last + 1 != num:
                    yield None
                yield num
                last = num


def paginate_select(
    stmt,
    *,
    page: int | None = None,
    per_page: int = 15,
    page_param: str = "page",
    endpoint: str | None = None,
    query_params: dict[str, Any] | None = None,
    fragment: str = "",
    unique_scalars: bool = False,
) -> Pagination:
    if page is None:
        try:
            page = max(1, int(request.args.get(page_param, 1)))
        except (TypeError, ValueError):
            page = 1
    else:
        page = max(1, int(page))

    count_subq = stmt.order_by(None).subquery()
    total = int(db_session.scalar(select(func.count()).select_from(count_subq)) or 0)
    pages = max(1, math.ceil(total / per_page)) if per_page > 0 else 1
    if page > pages:
        page = pages

    offset = (page - 1) * per_page
    paged_stmt = stmt.limit(per_page).offset(offset)
    if unique_scalars:
        items = list(db_session.scalars(paged_stmt).unique().all())
    else:
        items = list(db_session.scalars(paged_stmt).all())

    if query_params is None:
        query_params = request.args.to_dict(flat=True)
    resolved_endpoint = endpoint or (request.endpoint or "tilik.dashboard")
    resolved_view_args = (
        dict(request.view_args or {})
        if (endpoint is None or endpoint == request.endpoint)
        else {}
    )

    return Pagination(
        items=items,
        page=page,
        per_page=per_page,
        total=total,
        endpoint=resolved_endpoint,
        query_params=query_params,
        page_param=page_param,
        fragment=fragment,
        view_args=resolved_view_args,
    )
