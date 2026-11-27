"""Admin: audit log and history, users and password resets, restaurants and bars."""
import datetime as dt, io, os, secrets
import pandas as pd
from flask import render_template, request, redirect, url_for, session, send_file, abort
from klg_daily.org import BAR_KINDS, PROFILE
from klg_daily.roles import PERMS, SCOPES, HEAD_OFFICE_ONLY
from klg_daily.settings import DATA
from klg_daily import mailer
from .core import store, selection, login_required, need, ok, err, warn, current_user, is_main_admin, can
from .views_auth import email_link


def _visible_requests():
    me = current_user(); s = store()
    rq = s.users.open_requests()
    if is_main_admin():
        return rq
    return rq[(rq.restaurant == me["restaurant"]) & (rq.username != me["username"])] if can("users") else rq.iloc[0:0]


def _user_scope(s, me, main, role, ur, ub, allb):
    """Checks a role / unit / outlets choice on the Users page. Returns (unit or None, outlets to assign)."""
    if role not in s.roles.assignable(me):
        raise ValueError("you may not give this role (it can do more than your own role, or it is a head-office role)")
    ri = s.roles.get(role)
    if ri["scope"] == "head_office":
        return None, []                                     # TCS / head office: every unit, every outlet
    rest = (None if str(ur or "").startswith("(") else ur) if main else me["restaurant"]
    if not rest:
        raise ValueError(f"{ri['label']} is a unit role – choose the unit")
    ub = [k for k in ub if k in set(allb.bar_key)]
    if any(allb.set_index("bar_key").loc[k, "restaurant"] != rest for k in ub):
        raise ValueError("the outlets must belong to the user's unit")
    return rest, ([] if ri["all_outlets"] else ub)


def register(app):

    @app.route("/audit")
    @login_required
    def audit():
        need("audit")
        s = store(); me = current_user(); main = is_main_admin()
        scope = "" if main else " AND (restaurant=? OR username IN (SELECT username FROM users WHERE restaurant=?))"
        sp = [] if main else [me["restaurant"], me["restaurant"]]
        a = request.args
        since = a.get("since") or (dt.date.today() - dt.timedelta(days=30)).isoformat()
        q = "SELECT ts AS time, username AS user, restaurant, action, bar, date, detail, file, lines, replaced, file_sha256 FROM audit WHERE ts >= ?" + scope
        params = [since] + sp
        if main and a.get("rest") and a.get("rest") != "(all)":
            q += " AND restaurant=?"; params.append(a.get("rest"))
        if a.get("user") and a.get("user") != "(all)":
            q += " AND username=?"; params.append(a.get("user"))
        if a.get("bar") == "(none)":
            q += " AND (bar IS NULL OR bar='')"
        elif a.get("bar") and a.get("bar") != "(all)":
            q += " AND bar=?"; params.append(a.get("bar"))
        au = s.q(q + " ORDER BY ts DESC", *params)
        if a.get("csv"):
            return send_file(io.BytesIO(au.to_csv(index=False).encode("utf-8")), as_attachment=True, download_name=f"audit_{dt.date.today()}.csv", mimetype="text/csv")
        users = s.q("SELECT DISTINCT username FROM audit WHERE 1=1" + scope + " ORDER BY 1", *sp).username.dropna().tolist()
        rlist = s.org.restaurants().code.tolist() if main else [me["restaurant"]]
        bars = s.org.bars(None if main else me["restaurant"]).bar_key.tolist()
        hq = "SELECT rowid AS id, ts AS time, username AS user, action, tbl AS data, bar, date, rows FROM history"
        hp = []
        if not main:
            hq += " WHERE bar IN (SELECT bar_key FROM bars WHERE restaurant=?)"; hp = [me["restaurant"]]
        h = s.q(hq + " ORDER BY ts DESC LIMIT 300", *hp)
        old = None
        if a.get("hid"):
            hid = int(a.get("hid"))
            if hid in set(h.id):
                raw = s.q("SELECT data FROM history WHERE rowid=?", hid).data.iloc[0]
                old = pd.read_json(io.StringIO(raw))
        return render_template("audit.html", page_title="Audit log", au=au, users=users, rlist=rlist, bars=bars, since=since, a=a, main=main, h=h, old=old)

    @app.route("/users", methods=["GET", "POST"])
    @login_required
    def users():
        need("users")
        s = store(); me = current_user(); main = is_main_admin()
        vis = s.org.users_visible_to(me)
        allb = s.org.allowed_bars(me)
        rest_opts = (["(head office – no unit)"] + s.org.restaurants().code.tolist()) if main else [me["restaurant"]]
        assignable = s.roles.assignable(me)
        if request.method == "POST":
            f = request.form; act = f.get("action")
            visible = set(vis.username)
            try:
                if act in ("reset", "reset_any"):
                    who = f.get("username")
                    if who not in visible or who == me["username"]:
                        raise ValueError("you cannot reset this user")
                    pw = s.users.admin_reset(who, me["username"])
                    s.audit("PASSWORD RESET", detail=f"{who} – temporary password issued" + (f" (request {f.get('rid')})" if f.get("rid") else " by admin"))
                    session["temp_pw"] = [who, pw]
                elif act == "email_link":
                    who = f.get("username")
                    if who not in visible or who == me["username"]:
                        raise ValueError("you cannot reset this user")
                    sent, e = email_link(s, who, "reset", me["username"])
                    if not sent:
                        raise ValueError(f"the reset link was not sent: {e}")
                    s.con.execute("UPDATE reset_requests SET status='done', handled_by=?, handled=? WHERE username=? AND status='open'",
                                  (me["username"], dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), who)); s.con.commit()
                    s.audit("PASSWORD RESET LINK SENT", detail=f"{who} – e-mailed to {sent} by admin"); ok(f"Reset link e-mailed to {sent}.")
                elif act == "dismiss":
                    s.users.dismiss_request(int(f.get("rid")), me["username"]); s.audit("RESET REQUEST DISMISSED", detail=f"{f.get('username')} (request {f.get('rid')})")
                elif act == "add":
                    u, r = f.get("u", ""), f.get("role", "controller")
                    rest, ub = _user_scope(s, me, main, r, f.get("rest"), f.getlist("bars"), allb)
                    invite = bool(f.get("invite"))
                    if invite and not f.get("email", "").strip():
                        raise ValueError("an e-mail address is needed to e-mail the new user a link")
                    if invite and not mailer.configured():
                        raise ValueError("e-mail is not set up on the server (MAIL_SERVER in .env) – type a temporary password instead")
                    pw = secrets.token_urlsafe(24) if invite else f.get("p", "")
                    u = s.users.create(u, "", r, pw, me["username"], rest, f.get("first", ""), f.get("second", ""), f.get("payroll", ""), f.get("email", ""))
                    if not invite:
                        s.users.set_password(u, pw, must_change=True)        # the user chooses their own password at first login
                    if ub:
                        s.org.set_user_bars(u, ub, me["username"])
                    s.audit("USER CREATED", detail=f"{u} ({r}, {rest or 'head office – all units'}; outlets {ub or 'all of the unit'}; payroll {f.get('payroll') or '-'}; e-mail {f.get('email') or '-'})")
                    if invite:
                        sent, e = email_link(s, u, "welcome", s.users.get(me["username"])["full_name"] or me["username"])
                        if sent:
                            s.audit("ACCOUNT LINK SENT", detail=f"{u} – e-mailed to {sent}"); ok(f"User added. A link to choose a password was e-mailed to {sent}.")
                        else:
                            warn(f"User added, but the e-mail was not sent ({e}). Use 'E-mail a reset link' or 'Give temporary password' below.")
                    else:
                        ok("User added. They must choose their own password when they first log in.")
                elif act == "change":
                    u = f.get("username")
                    if u not in visible or u == me["username"]:
                        raise ValueError("you cannot change this user")
                    old = s.users.get(u)
                    if old["role"] not in assignable:
                        raise ValueError("this user's role can do more than yours – ask head office to change them")
                    r = f.get("role")
                    rest, ub = _user_scope(s, me, main, r, f.get("rest"), f.getlist("bars"), allb)
                    s.users.update_details(u, f.get("first", ""), f.get("second", ""), f.get("payroll", ""), f.get("email", ""))
                    s.users.set_role(u, r); s.users.set_active(u, f.get("status") == "active")
                    if main:
                        s.users.set_restaurant(u, rest)
                    s.org.set_user_bars(u, ub, me["username"])
                    if f.get("p"):
                        s.users.set_password(u, f.get("p"))
                    s.audit("USER CHANGED", detail=f"{u}: {f.get('first', '')} {f.get('second', '')}, payroll {f.get('payroll') or '-'}, e-mail {f.get('email') or '-'}, "
                                                   f"role {r} (was {old['role']}), unit {rest or 'head office'}, outlets {ub or 'all'}, {f.get('status')}" + (", password reset" if f.get("p") else ""))
                    ok("Updated.")
                elif act == "hidepw":
                    session.pop("temp_pw", None)
            except Exception as e:
                err(str(e))
            return redirect(url_for("users"))
        sel_user = request.args.get("u")
        others = [x for x in vis.username.tolist() if x != me["username"]]
        cur = s.users.get(sel_user) if sel_user in others else (s.users.get(others[0]) if others else None)
        cur_bars = s.org.user_bars(cur["username"]) if cur else []
        rl = s.roles.list()
        roles = [dict(key=r.role_key, label=r.label, scope=r.scope, all_outlets=bool(r.all_outlets)) for r in rl.itertuples() if r.role_key in assignable]
        if cur and cur["role"] not in assignable:
            cur = dict(cur, locked=True)
        return render_template("users.html", page_title="Users", vis=vis, rq=_visible_requests(), others=others, cur=cur, cur_bars=cur_bars,
                               allb=allb, rest_opts=rest_opts, roles=roles, main=main, temp_pw=session.get("temp_pw"),
                               role_names=dict(zip(rl.role_key, rl.label)))

    @app.route("/bars", methods=["GET", "POST"])
    @login_required
    def bars():
        if not (can("unit") or can("units")):
            abort(403)
        s = store(); me = current_user(); main = is_main_admin()
        scope_r = None if main else me["restaurant"]
        if request.method == "POST":
            f = request.form; act = f.get("action")
            try:
                if act == "addrest":
                    if not (main and can("units")):
                        raise ValueError("only head office can add units")
                    c = s.org.add_restaurant(f.get("code", ""), f.get("name", ""), me["username"])
                    for b in [x.strip() for x in f.get("bars", "").split(",") if x.strip()]:
                        s.org.add_bar(c, b, me["username"])
                    s.audit("RESTAURANT CREATED", detail=f"{c} {f.get('name')}; bars: {f.get('bars')}"); ok(f"{f.get('name')} ({c}) added.")
                elif act == "addbar":
                    if not can("unit"):
                        raise ValueError("your role does not manage outlets")
                    rr = f.get("rest") if main else me["restaurant"]
                    k = s.org.add_bar(rr, f.get("name", ""), me["username"], f.get("kind"))
                    s.audit("BAR CREATED", k, detail=f"{f.get('name')} in {rr} ({f.get('kind')})"); ok(f"Bar {f.get('name')} added to {rr}.")
                    if s.org.bar_kind(k) == "Event" and s.org.kitchens(rr) and s.org.catering_without_kitchen(rr):
                        kk = s.org.add_event_kitchen(rr, s.org.bar_name(k), me["username"])
                        s.audit("BAR CREATED", kk, detail=f"{s.org.bar_name(kk)} in {rr} (Event Kitchen – outside catering has its own kitchen)")
                        ok(f"Outside catering has its own kitchen: {s.org.bar_name(kk)} added as an Event Kitchen.")
                elif act == "addkitchen":
                    if not can("unit"):
                        raise ValueError("your role does not manage outlets")
                    rr = f.get("rest") if main else me["restaurant"]
                    if (rr, f.get("name")) not in s.org.catering_without_kitchen(rr):
                        raise ValueError("that outside catering already has a kitchen")
                    kk = s.org.add_event_kitchen(rr, f.get("name"), me["username"])
                    s.audit("BAR CREATED", kk, detail=f"{s.org.bar_name(kk)} in {rr} (Event Kitchen for {f.get('name')})")
                    ok(f"{s.org.bar_name(kk)} added to {rr} as an Event Kitchen.")
                elif act == "rcs":
                    if not can("unit"):
                        raise ValueError("your role does not manage outlets")
                    k = f.get("bar")
                    if k not in set(s.org.bars(scope_r, active_only=False).bar_key):
                        raise ValueError("outlet not found")
                    old = s.org.revenue_centres(k)
                    new = s.org.set_revenue_centres(k, f.get("rcs", ""))
                    rest_ = s.org.restaurant_of(k)
                    clash = [f"{r} ({n})" for kk, n, _, rr in s.org.kitchens(rest_) if kk != k for r in rr if r.lower() in {x.lower() for x in new}]
                    s.audit("KITCHEN REVENUE CENTRES", k, detail=f"{', '.join(old) or '-'} -> {', '.join(new) or '-'}")
                    if clash:
                        warn("Also set for another kitchen: " + ", ".join(clash) + " – each revenue centre's food must come from one kitchen only.")
                    ok(f"{s.org.bar_name(k)} supplies: {', '.join(new) or 'not set'}.")
                elif act in ("status", "kind"):
                    if not can("unit"):
                        raise ValueError("your role does not manage outlets")
                    k = f.get("bar")
                    if k not in set(s.org.bars(scope_r, active_only=False).bar_key):
                        raise ValueError("bar not found")
                    if act == "status":
                        s.org.set_bar_active(k, f.get("status") == "active"); s.audit("BAR " + ("REOPENED" if f.get("status") == "active" else "CLOSED"), k)
                    else:
                        old = s.org.bar_kind(k); s.org.set_bar_kind(k, f.get("kind")); s.audit("BAR TYPE CHANGED", k, detail=f"{old} -> {f.get('kind')}")
                    ok("Updated.")
            except Exception as e:
                err(str(e))
            return redirect(url_for("bars"))
        kitchens = [dict(key=b.bar_key, name=b.name, rest=b.restaurant, kind=b.kind, rcs=", ".join(s.org.revenue_centres(b.bar_key)),
                         default=s.org.default_supply(b.bar_key))
                    for b in s.org.bars(scope_r).itertuples() if b.kind in ("Kitchen", "Event Kitchen")]
        no_kitchen = s.org.catering_without_kitchen(scope_r)
        return render_template("bars.html", page_title="Units & outlets", main=main, can_units=can("units"), kitchens=kitchens, no_kitchen=no_kitchen, rests=s.org.restaurants(active_only=False),
                               allbars=s.org.bars(scope_r, active_only=False), rest_codes=s.org.restaurants().code.tolist(), kinds=BAR_KINDS)

    # ------------------------------------------------------------------ roles and what they may do
    @app.route("/roles", methods=["GET", "POST"])
    @login_required
    def roles():
        need("roles")
        s = store(); me = current_user(); main = is_main_admin()
        units = s.org.restaurants()
        unit = (request.values.get("unit") or "") if main else me["restaurant"]
        if unit and unit not in set(units.code):
            unit = ""
        if request.method == "POST":
            f = request.form; act = f.get("action")
            perms = set(f.getlist("perm"))
            try:
                if act in ("add", "save", "delete") and not main:
                    raise ValueError("only head office changes the roles themselves; you can set what unit roles may do in your unit")
                if act == "add":
                    k = s.roles.add(f.get("label"), f.get("scope"), bool(f.get("all_outlets")), perms, f.get("description"), me["username"])
                    s.audit("ROLE CREATED", detail=f"{k} '{f.get('label')}' ({f.get('scope')}; {'all outlets' if f.get('all_outlets') else 'assigned outlets'}): {', '.join(sorted(perms))}")
                    ok(f"Role {f.get('label')} added.")
                elif act == "save":
                    k = f.get("role"); old = s.roles.get(k)
                    if not old:
                        raise ValueError("role not found")
                    new = s.roles.update(k, f.get("label"), bool(f.get("all_outlets")), perms, f.get("description"), me["username"])
                    s.audit("ROLE CHANGED", detail=f"{k}: {', '.join(sorted(old['perms']))} -> {', '.join(sorted(new))}; "
                                                    f"{'all outlets' if f.get('all_outlets') else 'assigned outlets'}; label {f.get('label')}")
                    ok(f"{f.get('label')} saved.")
                elif act == "delete":
                    k = f.get("role"); s.roles.delete(k); s.audit("ROLE DELETED", detail=k); ok("Role deleted.")
                elif act in ("unit_save", "unit_reset"):
                    if not unit:
                        raise ValueError("choose the unit first")
                    k = f.get("role"); before = s.roles.perms(k, unit)
                    s.roles.set_unit_perms(unit, k, perms if act == "unit_save" else None, me["username"],
                                           limit=None if main else me["perms"])
                    after = s.roles.perms(k, unit)
                    s.audit("ROLE CHANGED FOR UNIT", detail=f"{unit} {k}: {', '.join(sorted(before))} -> {', '.join(sorted(after))}"
                            + (" (back to the role's default)" if act == "unit_reset" else ""))
                    ok("Saved for " + unit + ".")
            except Exception as e:
                err(str(e))
            return redirect(url_for("roles", unit=unit or None))
        rl = s.roles.list()
        rows = []
        ov = s.roles.overrides(unit) if unit else {}
        for r in rl.itertuples():
            rows.append(dict(key=r.role_key, label=r.label, scope=r.scope, all_outlets=bool(r.all_outlets), builtin=bool(r.builtin),
                             description=r.description or "", users=r.users, perms=s.roles.perms(r.role_key),
                             unit_perms=s.roles.perms(r.role_key, unit) if unit else set(), own=r.role_key in ov))
        return render_template("roles.html", page_title="Roles", rows=rows, perms=PERMS, scopes=SCOPES, ho_only=HEAD_OFFICE_ONLY, main=main,
                               unit=unit, units=units, mine=me["perms"])

    # ------------------------------------------------------------------ unit profile and logo
    LOGOS = os.path.join(DATA, "logos")

    def _unit_or_404(code):
        me = current_user(); s = store()
        p = s.org.profile(code)
        if not p or not (me.get("head_office") or code == me["restaurant"] or code in set(s.org.allowed_bars(me).restaurant)):
            abort(404)
        return p

    @app.route("/unit-profile", methods=["GET", "POST"])
    @login_required
    def profile_unit():
        s = store(); me = current_user(); sel = selection()
        code = request.values.get("code") or (sel["rcode"] if sel else me["restaurant"])
        if not code:
            return redirect(url_for("bars"))
        p = _unit_or_404(code)
        editable = can("unit") and (me.get("head_office") or code == me["restaurant"])
        if request.method == "POST":
            if not editable:
                abort(403)
            f = request.form; act = f.get("action")
            try:
                if act == "details":
                    old = {c: p.get(c) for c, _ in PROFILE}
                    new = s.org.save_profile(code, f, me["username"])
                    ch = [f"{c}: '{old[c] or ''}' -> '{new[c]}'" for c, _ in PROFILE if (old[c] or "") != new[c]]
                    s.audit("UNIT PROFILE CHANGED", detail=f"{code}: " + ("; ".join(ch) or "no change")[:900])
                    ok("Unit details saved.")
                elif act == "logo":
                    fs = request.files.get("logo")
                    if not fs or not fs.filename:
                        raise ValueError("choose the logo file")
                    data = fs.read(2 * 1024 * 1024 + 1)
                    if len(data) > 2 * 1024 * 1024:
                        raise ValueError("the logo must be smaller than 2 MB")
                    from PIL import Image
                    try:
                        im = Image.open(io.BytesIO(data)); im.verify()
                        im = Image.open(io.BytesIO(data))
                    except Exception:
                        raise ValueError("this is not an image (PNG, JPG, WEBP or GIF)")
                    if im.format not in ("PNG", "JPEG", "WEBP", "GIF"):
                        raise ValueError("the logo must be a PNG, JPG, WEBP or GIF image")
                    im = im.convert("RGBA"); im.thumbnail((600, 600))
                    os.makedirs(LOGOS, exist_ok=True)
                    name = f"{code}.png"
                    im.save(os.path.join(LOGOS, name), "PNG")          # re-drawn: nothing but the pixels is kept from the upload
                    s.org.set_logo(code, name, me["username"])
                    s.audit("UNIT LOGO CHANGED", detail=f"{code}: {fs.filename} ({im.width}x{im.height})")
                    ok("Logo saved.")
                elif act == "logo_remove":
                    s.org.set_logo(code, None, me["username"]); s.audit("UNIT LOGO REMOVED", detail=code); ok("Logo removed.")
            except Exception as e:
                err(str(e))
            return redirect(url_for("profile_unit", code=code))
        p = s.org.profile(code)
        outs = s.org.bars(code, active_only=False)
        staff = s.org.users_visible_to(me)
        staff = staff[staff.restaurant == code]
        team = staff.groupby("role_name").size().rename("users").reset_index().rename(columns={"role_name": "role"}) if len(staff) else None
        from klg_daily.cli import masters_path
        units = s.org.restaurants() if me.get("head_office") else None
        return render_template("unit_profile.html", page_title="Unit profile", p=p, fields=PROFILE, editable=editable, outs=outs, team=team,
                               masters_file=os.path.basename(masters_path(code)), units=units)

    @app.route("/unit-logo/<code>")
    @login_required
    def logo_unit(code):
        p = _unit_or_404(code)
        path = os.path.join(LOGOS, p.get("logo") or "")
        if not p.get("logo") or not os.path.isfile(path):
            abort(404)
        r = send_file(path, mimetype="image/png", max_age=3600)
        r.headers["X-Content-Type-Options"] = "nosniff"
        return r
