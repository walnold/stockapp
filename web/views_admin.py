"""Admin: audit log and history, users and password resets, restaurants and bars."""
import datetime as dt, io, secrets
import pandas as pd
from flask import render_template, request, redirect, url_for, session, send_file
from klg_daily.auth import ROLES
from klg_daily.org import BAR_KINDS
from klg_daily import mailer
from .core import store, selection, login_required, need, ok, err, warn, current_user, is_main_admin
from .views_auth import email_link


def _visible_requests():
    me = current_user(); s = store()
    rq = s.users.open_requests()
    if is_main_admin():
        return rq
    return rq[(rq.restaurant == me["restaurant"]) & (rq.username != me["username"])] if me["role"] == "admin" else rq.iloc[0:0]


def register(app):

    @app.route("/audit")
    @login_required
    def audit():
        need("admin")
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
        need("admin")
        s = store(); me = current_user(); main = is_main_admin()
        vis = s.org.users_visible_to(me)
        allb = s.org.allowed_bars(me)
        rest_opts = (["(none – main admin)"] + s.org.restaurants().code.tolist()) if main else [me["restaurant"]]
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
                    ur = f.get("rest", rest_opts[0]) if main else me["restaurant"]
                    rest = None if str(ur).startswith("(none") else ur
                    ub = f.getlist("bars")
                    if r != "admin" and not rest:
                        raise ValueError("controllers and viewers must belong to a restaurant")
                    if rest and any(allb.set_index("bar_key").loc[k, "restaurant"] != rest for k in ub if k in set(allb.bar_key)):
                        raise ValueError("assigned bars must belong to the user's restaurant")
                    if not main and r == "admin" and not rest:
                        raise ValueError("only the main admin can create a main admin")
                    invite = bool(f.get("invite"))
                    if invite and not f.get("email", "").strip():
                        raise ValueError("an e-mail address is needed to e-mail the new user a link")
                    if invite and not mailer.configured():
                        raise ValueError("e-mail is not set up on the server (MAIL_SERVER in .env) – type a temporary password instead")
                    pw = secrets.token_urlsafe(24) if invite else f.get("p", "")
                    u = s.users.create(u, "", r, pw, me["username"], rest, f.get("first", ""), f.get("second", ""), f.get("payroll", ""), f.get("email", ""))
                    if not invite:
                        s.users.set_password(u, pw, must_change=True)        # the user chooses their own password at first login
                    if ub and r != "admin":
                        s.org.set_user_bars(u, [k for k in ub if k in set(allb.bar_key)], me["username"])
                    s.audit("USER CREATED", detail=f"{u} ({r}, {rest or 'all restaurants'}; bars {ub}; payroll {f.get('payroll') or '-'}; e-mail {f.get('email') or '-'})")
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
                    r = f.get("role"); ur = f.get("rest") if main else me["restaurant"]
                    rest = None if str(ur or "").startswith("(none") else ur
                    ub = [k for k in f.getlist("bars") if k in set(allb.bar_key)]
                    if r != "admin" and not rest:
                        raise ValueError("controllers and viewers must belong to a restaurant")
                    if rest and any(allb.set_index("bar_key").loc[k, "restaurant"] != rest for k in ub):
                        raise ValueError("assigned bars must belong to the user's restaurant")
                    s.users.update_details(u, f.get("first", ""), f.get("second", ""), f.get("payroll", ""), f.get("email", ""))
                    s.users.set_role(u, r); s.users.set_active(u, f.get("status") == "active")
                    if main:
                        s.users.set_restaurant(u, rest)
                    s.org.set_user_bars(u, [] if r == "admin" else ub, me["username"])
                    if f.get("p"):
                        s.users.set_password(u, f.get("p"))
                    s.audit("USER CHANGED", detail=f"{u}: {f.get('first', '')} {f.get('second', '')}, payroll {f.get('payroll') or '-'}, e-mail {f.get('email') or '-'}, "
                                                   f"role {r}, restaurant {rest or 'all'}, bars {ub}, {f.get('status')}" + (", password reset" if f.get("p") else ""))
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
        return render_template("users.html", page_title="Users", vis=vis, rq=_visible_requests(), others=others, cur=cur, cur_bars=cur_bars,
                               allb=allb, rest_opts=rest_opts, roles=ROLES, main=main, temp_pw=session.get("temp_pw"))

    @app.route("/bars", methods=["GET", "POST"])
    @login_required
    def bars():
        need("admin")
        s = store(); me = current_user(); main = is_main_admin()
        scope_r = None if main else me["restaurant"]
        if request.method == "POST":
            f = request.form; act = f.get("action")
            try:
                if act == "addrest":
                    if not main:
                        raise ValueError("only the main admin can add restaurants")
                    c = s.org.add_restaurant(f.get("code", ""), f.get("name", ""), me["username"])
                    for b in [x.strip() for x in f.get("bars", "").split(",") if x.strip()]:
                        s.org.add_bar(c, b, me["username"])
                    s.audit("RESTAURANT CREATED", detail=f"{c} {f.get('name')}; bars: {f.get('bars')}"); ok(f"{f.get('name')} ({c}) added.")
                elif act == "addbar":
                    rr = f.get("rest") if main else me["restaurant"]
                    k = s.org.add_bar(rr, f.get("name", ""), me["username"], f.get("kind"))
                    s.audit("BAR CREATED", k, detail=f"{f.get('name')} in {rr} ({f.get('kind')})"); ok(f"Bar {f.get('name')} added to {rr}.")
                elif act in ("status", "kind"):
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
        return render_template("bars.html", page_title="Restaurants & bars", main=main, rests=s.org.restaurants(active_only=False),
                               allbars=s.org.bars(scope_r, active_only=False), rest_codes=s.org.restaurants().code.tolist(), kinds=BAR_KINDS)
