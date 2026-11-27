"""Shared pieces of the web app: database per request, logged-in user, bar/day selection, permissions, caching,
and helpers that turn DataFrames into HTML tables and Chart.js charts."""
import datetime as dt, functools, html, json, logging, math, os, threading, time, uuid
from collections import OrderedDict
import pandas as pd
from flask import g, session, request, redirect, url_for, flash, abort
from markupsafe import Markup
from klg_daily.cli import DATA, REPORTS, masters_for, masters_path
from klg_daily.settings import WORK, background_threads
from klg_daily.store import Store
from klg_daily import db

DB = db.default_url()                 # DATABASE_URL (MariaDB / MySQL), or the SQLite file data/stock.db
log = logging.getLogger("stock")


# ------------------------------------------------------------------ database and user
def store():
    if "store" not in g:
        os.makedirs(REPORTS, exist_ok=True)
        g.store = Store(DB)
        me = current_user()
        if me:
            g.store.user = me["username"]
            g.store.restaurant = me.get("restaurant") or ""
    return g.store


def close_store(_=None):
    s = g.pop("store", None)
    if s is not None:
        s.con.close()


def current_user():
    """The logged-in user, re-read from the database on every request (role or restaurant changes apply at once)."""
    if "me" in g:
        return g.me
    u = session.get("user")
    g.me = None
    if u:
        s = g.get("store") or Store(DB)
        if "store" not in g:
            g.store = s
        r = s.users.get(u)
        if r and r["active"]:
            g.me = dict(username=r["username"], full_name=r["full_name"] or "", role=r["role"], restaurant=r["restaurant"] or "",
                        must_change=bool(r["must_change"]), first_name=r["first_name"] or "", second_name=r["second_name"] or "",
                        payroll_no=r["payroll_no"] or "", email=r["email"] or "")
            ri = s.roles.info(g.me)          # what the role may do (in the user's unit), head office or unit, all outlets
            g.me.update(role_label=ri["label"], perms=set(ri["perms"]), head_office=ri["head_office"], all_outlets=ri["all_outlets"])
            s.user = g.me["username"]; s.restaurant = g.me["restaurant"]
        else:
            session.pop("user", None)
    return g.me


NO_BAR_OK = {"forced_password", "logout", "my_password", "users", "bars", "audit", "select", "users_action", "bars_action", "roles",
             "profile_unit", "logo_unit"}


def here():
    """This page's address including the sub-folder the app is installed in (for 'come back here' links)."""
    return request.script_root + request.full_path.rstrip("?")


def safe_next(nxt, default="home"):
    """Redirect target from a form or the address: only a path on this site (never another site)."""
    nxt = nxt or ""
    if nxt.startswith("/") and not nxt.startswith("//") and not nxt.startswith("/\\"):
        return nxt
    return url_for(default)


def login_required(fn):
    @functools.wraps(fn)
    def wrap(*a, **k):
        me = current_user()
        if not me:
            return redirect(url_for("login", next=here()))
        if me["must_change"] and request.endpoint not in ("forced_password", "logout", "static"):
            return redirect(url_for("forced_password"))
        if selection() is None and request.endpoint not in NO_BAR_OK:
            from flask import render_template
            return render_template("message.html", title="No bars", text="You have no bars assigned yet – ask your admin to assign you to a bar.")
        return fn(*a, **k)
    return wrap


def can(action):
    """Does the logged-in user's role allow `action` (roles.PERMS: view, note, upload, clear, masters, shifts, audit,
    users, unit, roles, units)? 'admin' (older code) = users."""
    me = current_user()
    return bool(me) and ("users" if action == "admin" else action) in me.get("perms", set())


def need(action):
    """Permission check inside a view: 403 when the role does not allow it."""
    if not can(action):
        abort(403)


def is_admin():
    """Older code: may manage users."""
    return can("users")


def is_main_admin():
    """Head office (TCS): sees and manages every unit."""
    me = current_user()
    return bool(me and me.get("head_office"))


def sees_all_outlets():
    """Head office, or a unit role with 'all outlets'."""
    me = current_user()
    return bool(me and (me.get("head_office") or me.get("all_outlets")))


# ------------------------------------------------------------------ restaurant / bar / day selection
def selection():
    """The restaurant, bar and trading day this user is looking at (kept in the session, changed from the top bar)."""
    if "sel" in g:
        return g.sel
    me = current_user()
    s = store()
    bars = s.org.allowed_bars(me) if me else pd.DataFrame()
    if bars.empty:
        g.sel = None
        return None
    rests = bars[["restaurant", "restaurant_name"]].drop_duplicates()
    rcode = session.get("rest")
    if rcode not in set(rests.restaurant):
        rcode = rests.restaurant.iloc[0]
    rb = bars[bars.restaurant == rcode]
    bar = session.get("bar")
    if bar not in set(rb.bar_key):
        bar = rb.bar_key.iloc[0]
    try:
        day = dt.date.fromisoformat(session.get("day", ""))
    except ValueError:
        day = dt.date.today() - dt.timedelta(days=1)
    row = rb.set_index("bar_key").loc[bar]
    g.sel = dict(rcode=rcode, rname=rests.set_index("restaurant").loc[rcode, "restaurant_name"], rests=rests, bars=rb,
                 bar=bar, bar_name=row["name"], bar_label=f"{row['name']} ({rcode})", kind=row.get("kind", "Standard") or "Standard",
                 day=day, all_bars=bars)
    session["rest"], session["bar"], session["day"] = rcode, bar, day.isoformat()
    return g.sel


def masters():
    return masters_for(selection()["rcode"])


# ------------------------------------------------------------------ cache (results are recomputed after any upload or edit)
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


def data_stamp():
    s = store()
    st = s.con.execute("SELECT (SELECT MAX(loaded_at) FROM uploads), (SELECT COUNT(*) FROM counts), (SELECT MAX(loaded_at) FROM counts), "
                       "(SELECT COUNT(*) FROM pos_mtd), (SELECT COUNT(*) FROM mc_lines), (SELECT MAX(ts) FROM audit WHERE action LIKE 'CLEAR%' "
                       "OR action LIKE 'MASTERS%' OR action LIKE 'BAR %' OR action LIKE 'MC DOCUMENT%')").fetchone()
    sel = selection()
    p = masters_path(sel["rcode"]) if sel else ""
    mt = os.stat(p).st_mtime_ns if p and os.path.exists(p) else 0
    return tuple(st) + (mt,)


def cached(name, key, fn, size=60):
    k = (name,) + tuple(key) + data_stamp()
    with _CACHE_LOCK:
        if k in _CACHE:
            _CACHE.move_to_end(k)
            return _CACHE[k]
    v = fn()
    with _CACHE_LOCK:
        _CACHE[k] = v
        while len(_CACHE) > size:
            _CACHE.popitem(last=False)
    return v


def compute(bar=None, day=None):
    from klg_daily import engine
    sel = selection()
    bar, day = bar or sel["bar"], day or sel["day"]
    return cached("compute", (bar, str(day)), lambda: engine.compute(store(), masters(), bar, day))


# ------------------------------------------------------------------ AI reading of a scan, one step per request
# Shared hosting may stop the app process between requests and cuts off long requests, so the reading is not a
# background thread: the progress page asks for one step at a time (prepare page n, read page n) and each step's
# result is saved in data/work/jobs/<id>.json before the next one starts. Several app processes can answer the steps.
def run_in_background(fn, *args):
    """A thread when STOCK_BACKGROUND_THREADS=1 (PC, VPS); otherwise inside this request (shared hosting)."""
    if background_threads():
        threading.Thread(target=fn, args=args, daemon=True).start()
    else:
        fn(*args)


def _job_path(jid):
    d = os.path.join(WORK, "jobs")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{jid}.json")


def job_write(jid, **kw):
    """Job progress lives in data/work/jobs/<id>.json: on a server several app processes run, and each step may be
    answered by a different one."""
    j = job_read(jid) or {}
    j.update(kw)
    tmp = _job_path(jid) + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(j, f)
    os.replace(tmp, _job_path(jid))
    return j


def new_job(**kw):
    jid = uuid.uuid4().hex[:12]
    job_write(jid, status="running", error="", started=time.time(), beat=time.time(), **kw)
    try:
        os.chmod(_job_path(jid), 0o600)             # may hold a typed-in API key until the reading is finished
    except OSError:
        pass
    return jid


class job_lock:
    """Only one step of a job at a time (two open tabs, or a retry while the previous step still runs).
    A lock older than `stale` seconds is from a step whose process was stopped: it is taken over."""
    def __init__(self, jid, stale=300):
        self.p, self.stale, self.got = _job_path(jid) + ".lock", stale, False

    def __enter__(self):
        for _ in range(2):
            try:
                os.close(os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)); self.got = True; break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.p) > self.stale:
                        os.remove(self.p); continue
                except OSError:
                    continue
                break
        return self.got

    def __exit__(self, *exc):
        if self.got:
            try:
                os.remove(self.p)
            except OSError:
                pass


def job_read(jid):
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{12}", str(jid)):
        return None
    try:
        with open(_job_path(jid)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ HTML helpers
def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and not (isinstance(v, float) and math.isnan(v))


def fmt_value(v, f=None):
    if v is None or (isinstance(v, float) and math.isnan(v)) or (hasattr(pd, "isna") and not isinstance(v, (list, dict)) and pd.isna(v) is True):
        return ""
    if isinstance(v, (pd.Timestamp, dt.datetime)):
        return v.strftime("%Y-%m-%d %H:%M") if (getattr(v, "hour", 0) or getattr(v, "minute", 0)) else v.strftime("%Y-%m-%d")
    if isinstance(v, dt.date):
        return v.isoformat()
    if f == "kes" and _is_num(v):
        return f"{v:+,.0f}"
    if f == "kes0" and _is_num(v):
        return f"{v:,.0f}"
    if f == "pct" and _is_num(v):
        return f"{v:+.1f}%"
    if f == "int" and _is_num(v):
        return f"{v:,.0f}"
    if f == "1" and _is_num(v):
        return f"{v:+,.1f}"
    if _is_num(v):
        if float(v).is_integer():
            return f"{int(v):,}" if abs(v) >= 10000 else f"{int(v)}"
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v)


def table(df, fmt=None, id=None, height=None, filter=False, wide=(), cls="", index=False, rename=None, signed=(), empty="Nothing to show.", mid=(), total=False):
    """DataFrame -> sortable HTML table. fmt: {column: 'kes'|'kes0'|'pct'|'int'|'1'}; signed: columns coloured red/green."""
    if df is None or len(df) == 0:
        return Markup(f'<p class="muted">{html.escape(empty)}</p>')
    d = df.reset_index() if index else df
    if rename:
        d = d.rename(columns=rename)
    fmt = fmt or {}
    tid = id or "t" + uuid.uuid4().hex[:8]
    out = []
    if filter:
        out.append(f'<input class="tfilter" data-table="{tid}" placeholder="Filter rows…">')
    style = f' style="max-height:{height}px"' if height else ""
    out.append(f'<div class="twrap"{style}><table id="{tid}" class="data sortable {cls}"><thead><tr>')
    for c in d.columns:
        out.append(f'<th class="{"wide" if c in wide else "mid" if c in mid else ""}">{html.escape(str(c))}</th>')
    out.append("</tr></thead><tbody>")
    cols = list(d.columns)
    nrows = len(d)
    for ri, row in enumerate(d.itertuples(index=False)):
        out.append('<tr class="total">' if total and ri == nrows - 1 else "<tr>")
        for c, v in zip(cols, row):
            f = fmt.get(c)
            if f is None and str(c).strip().lower() in CODE_COLS and _is_num(v):
                f = "code"
            txt = str(int(v)) if f == "code" else fmt_value(v, f)
            num = _is_num(v)
            klass = ["num"] if num else []
            if num and (c in signed or f in ("kes", "1", "pct")):
                if v < -1e-9:
                    klass.append("neg")
                elif v > 1e-9:
                    klass.append("pos")
            if c in wide:
                klass.append("wide")
            elif c in mid:
                klass.append("mid")
            sv = f' data-v="{v}"' if num else ""
            out.append(f'<td class="{" ".join(klass)}"{sv}>{html.escape(txt)}</td>')
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return Markup("".join(out))


CODE_COLS = {"code", "mc article no", "mc_code", "mc article no.", "mc no", "report as", "mc_article_no"}

PALETTE = ["#1F6F8B", "#E07A3F", "#3C9D5D", "#B23A48", "#7A5DA8", "#C9A227", "#4A90C2", "#8C6D46"]


def chart(kind, labels, series, title="", horizontal=False, stacked=False, height=280, money=False):
    """series: {name: [values]} -> <canvas> drawn by static/app.js with Chart.js."""
    ds = []
    for i, (name, vals) in enumerate(series.items()):
        col = PALETTE[i % len(PALETTE)]
        ds.append(dict(label=str(name), data=[None if (v is None or (isinstance(v, float) and math.isnan(v))) else round(float(v), 2) for v in vals],
                       backgroundColor=col, borderColor=col, borderWidth=2 if kind == "line" else 0, tension=0.2, spanGaps=True, pointRadius=2))
    cfg = dict(type=kind, labels=[str(x) for x in labels], datasets=ds, title=title, horizontal=horizontal, stacked=stacked, money=money)
    return Markup(f'<div class="chart" style="height:{height}px"><canvas data-chart="{html.escape(json.dumps(cfg))}"></canvas></div>')


def ok(msg):
    flash(msg, "success")


def warn(msg):
    flash(msg, "warning")


def err(msg):
    flash(msg, "error")


def info(msg):
    flash(msg, "info")


def back(default="summary"):
    return redirect(request.form.get("next") or request.referrer or url_for(default))


def save_upload(fs, folder=None):
    """Saves an uploaded file (werkzeug FileStorage) to a private temp folder; returns the path."""
    from werkzeug.utils import secure_filename
    folder = folder or os.path.join(WORK, "uploads")
    os.makedirs(folder, exist_ok=True)
    name = secure_filename(fs.filename or "upload") or "upload"
    p = os.path.join(folder, f"{uuid.uuid4().hex[:8]}_{name}")
    fs.save(p)
    return p
