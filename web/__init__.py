"""Bar stock control – web app (Flask).
On a PC:            python run_web.py   (or double-click run_web.bat)
On shared hosting:  passenger_wsgi.py (cPanel "Setup Python App") – see HOSTING.md
Any other WSGI server (gunicorn, waitress, mod_wsgi):  wsgi:app"""
import logging, os, secrets
from flask import Flask, render_template, request, jsonify, url_for
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(HERE, ".env"))          # before klg_daily.settings is imported anywhere

from klg_daily.settings import DATA, app_path, flag, number   # noqa: E402

log = logging.getLogger("stock")


def _secret_key():
    """FLASK_SECRET_KEY from .env, or a random key kept in data/secret_key (so logins survive a restart)."""
    k = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if k:
        return k
    p = os.path.join(DATA, "secret_key")
    if os.path.exists(p):
        return open(p).read().strip()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    k = secrets.token_hex(32)
    with open(p, "w") as f:
        f.write(k)
    return k


class PrefixMiddleware:
    """STOCK_URL_PREFIX=/stock: the app answers under https://example.co.ke/stock/… even when the server in front of it
    does not pass the sub-folder on (Passenger does that by itself when the Application URL has a sub-folder)."""
    def __init__(self, app, prefix):
        self.app, self.prefix = app, "/" + prefix.strip("/")

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if environ.get("SCRIPT_NAME", "").rstrip("/") != self.prefix and path.startswith(self.prefix):
            environ["SCRIPT_NAME"] = self.prefix
            environ["PATH_INFO"] = path[len(self.prefix):] or "/"
        return self.app(environ, start_response)


def _logging():
    """Errors go to stderr (Passenger writes them to the app's stderr.log) and, with STOCK_LOG_FILE, to that file too."""
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    h = logging.StreamHandler(); h.setFormatter(fmt); log.addHandler(h)
    lf = os.environ.get("STOCK_LOG_FILE", "").strip()
    if lf:
        lf = app_path(lf)
        from logging.handlers import RotatingFileHandler
        os.makedirs(os.path.dirname(os.path.abspath(lf)), exist_ok=True)
        fh = RotatingFileHandler(lf, maxBytes=2_000_000, backupCount=3, encoding="utf-8"); fh.setFormatter(fmt); log.addHandler(fh)


def create_app():
    _logging()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    max_mb = number("STOCK_MAX_UPLOAD_MB", 80)
    app.config.update(SECRET_KEY=_secret_key(), MAX_CONTENT_LENGTH=max_mb * 1024 * 1024, MAX_UPLOAD_MB=max_mb,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_NAME=os.environ.get("STOCK_SESSION_COOKIE", "").strip() or "session",
                      PERMANENT_SESSION_LIFETIME=number("STOCK_SESSION_HOURS", 12) * 60 * 60,
                      SEND_FILE_MAX_AGE_DEFAULT=60 * 60 * 24,          # static files; app.css?v=… changes with each update
                      MAX_FORM_PARTS=20000)                            # the recipe import review posts many fields
    if flag("STOCK_HTTPS"):
        app.config.update(SESSION_COOKIE_SECURE=True, PREFERRED_URL_SCHEME="https")
    if flag("STOCK_BEHIND_PROXY"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
    if os.environ.get("STOCK_URL_PREFIX", "").strip("/ "):
        app.wsgi_app = PrefixMiddleware(app.wsgi_app, os.environ["STOCK_URL_PREFIX"])
    from . import core, views_auth, views_upload, views_reports, views_admin, views_items, views_scans, views_shifts
    app.teardown_appcontext(core.close_store)
    for mod in (views_auth, views_upload, views_reports, views_admin, views_items, views_scans, views_shifts):
        mod.register(app)
    views_reports.register_issues(app)
    views_items.register_import(app)

    from klg_daily.scans import cloud_ready
    from klg_daily import mailer

    static_v = str(int(max(os.path.getmtime(os.path.join(app.static_folder, f)) for f in os.listdir(app.static_folder))))

    @app.context_processor
    def common():
        if request.endpoint in (None, "static", "healthz"):
            return {}
        me = core.current_user()
        sel = core.selection() if me else None
        pages = []
        if me:
            if core.can("upload"):
                pages.append(("upload", "Upload"))
            pages += [("scans", "Count scans"), ("unit", "Unit summary"), ("summary", "Summary"), ("dayvar", "Day variance"),
                      ("article", "Article history"), ("notes", "Notes"), ("trend", "Trend"), ("issues", "Issues"), ("checks", "Data checks"), ("shifts", "Shifts"),
                      ("items", "Items & recipes")]
            pages.append(("profile_unit", "Unit profile"))
            if core.can("audit"):
                pages.append(("audit", "Audit log"))
            if core.can("users"):
                pages.append(("users", "Users"))
            if core.can("roles"):
                pages.append(("roles", "Roles"))
            if core.can("unit") or core.can("units"):
                pages.append(("bars", "Units & outlets"))
        rr = 0
        if me and core.can("users"):
            rq = core.store().users.open_requests()
            rr = len(rq) if me.get("head_office") else int(((rq.restaurant == me["restaurant"]) & (rq.username != me["username"])).sum())
        from klg_daily.org import BAR_KINDS
        import datetime as _dt
        logo = None
        if sel:
            pr = core.store().org.profile(sel["rcode"]) or {}
            logo = url_for("logo_unit", code=sel["rcode"], v=pr.get("profile_changed") or "") if pr.get("logo") else None
        return dict(me=me, sel=sel, can=core.can, pages=pages, cloud_ready=cloud_ready(), unit_logo_url=logo,
                    tbl=core.table, chart=core.chart, fmtv=core.fmt_value, timedelta=_dt.timedelta, bar_kinds=BAR_KINDS, reset_requests=rr,
                    here=core.here(), static_v=static_v, mail_ready=mailer.configured())

    @app.before_request
    def same_site_posts_only():
        """Forms may only be sent from the app's own pages (blocks cross-site form posts)."""
        from flask import abort
        from urllib.parse import urlparse
        if request.method == "POST":
            src = request.headers.get("Origin") or request.headers.get("Referer")
            if src and src != "null" and urlparse(src).netloc and urlparse(src).netloc != request.host:
                abort(403)

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")          # scan pages are shown in frames of the app itself
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")         # reset links never leak to other sites
        return resp

    @app.route("/healthz")
    def healthz():
        """For the host's uptime monitor: is the app running and can it reach the database? (no login, no details)"""
        from klg_daily.store import Store
        try:
            s = Store(core.DB); s.con.execute("SELECT 1").fetchone(); s.con.close()
            return jsonify(status="ok")
        except Exception as e:
            log.error("health check: database not reachable: %s", e)
            return jsonify(status="error", error="database not reachable"), 503

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("message.html", title="Not allowed", text="Your role does not allow this. Ask an administrator."), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("message.html", title="Not found", text="This page does not exist (or no longer exists)."), 404

    @app.errorhandler(413)
    def too_big(e):
        return render_template("message.html", title="File too large", text=f"The file is larger than {max_mb} MB."), 413

    from klg_daily.cli import MastersMissing

    @app.errorhandler(MastersMissing)
    def masters_missing(e):
        log.error("%s", e)
        return render_template("message.html", title="Master data file missing", text=str(e)), 500

    @app.errorhandler(500)
    def server_error(e):
        log.error("error on %s %s", request.method, request.path, exc_info=getattr(e, "original_exception", None) or e)
        try:
            return render_template("message.html", title="Something went wrong",
                                   text="The app could not finish this request. Try again; if it keeps happening, tell the administrator "
                                        "(the details are in the app's error log)."), 500
        except Exception:                       # e.g. the database itself is down: plain text, no template
            return "The app could not finish this request (see the error log).", 500

    return app
