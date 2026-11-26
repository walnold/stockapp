"""Log in / out, first administrator, forgotten passwords (e-mailed reset link), forced and own password change,
bar and day selection."""
import datetime as dt
from flask import render_template, request, redirect, url_for, session, abort
from klg_daily import mailer
from klg_daily.settings import base_url
from .core import store, current_user, login_required, ok, err, info, safe_next, log


def link_base():
    """The app's address for links in e-mails: STOCK_BASE_URL, or the address this request came in on."""
    return base_url() or request.url_root.rstrip("/")


def email_link(s, username, purpose="reset", by=""):
    """Sends a reset / new-account link. Returns (sent_to, error)."""
    try:
        return mailer.send_password_link(s, username, link_base(), purpose, by, request.remote_addr or ""), ""
    except Exception as e:
        log.warning("password e-mail to %s not sent: %s", username, e)
        return "", str(e)


def register(app):

    @app.route("/login", methods=["GET", "POST"])
    def login():
        s = store()
        if s.users.count() == 0:                                     # first run: create the administrator
            if request.method == "POST" and request.form.get("form") == "first":
                f = request.form
                if f.get("p1") != f.get("p2"):
                    err("Passwords do not match.")
                else:
                    try:
                        u = s.users.create(f.get("u", ""), "", "admin", f.get("p1", ""), "first-run", None,
                                           f.get("first", ""), f.get("second", ""), f.get("payroll", ""), f.get("email", ""))
                        s.user = u; s.audit("USER CREATED", detail=f"{u} (admin) – first user")
                        ok("Administrator created – log in."); return redirect(url_for("login"))
                    except Exception as e:
                        err(str(e))
            return render_template("login.html", first=True)
        if request.method == "POST":
            f = request.form
            if f.get("form") == "forgot":
                return forgot(s, f)
            me = s.users.verify(f.get("u", ""), f.get("p", ""))
            s.user = s.users.find(f.get("u")) or (f.get("u") or "").strip().lower()
            if me:
                session.clear(); session.permanent = True
                session["user"] = me["username"]
                s.user = me["username"]; s.audit("LOGIN", detail="web app")
                return redirect(safe_next(request.args.get("next")))
            s.audit("LOGIN FAILED", detail="web app")
            err("Wrong user name or password, or the user is inactive. User names are lower case, e.g. data_analyst.")
        return render_template("login.html", first=False)

    def forgot(s, f):
        """E-mails a reset link when the user has an e-mail address and e-mail is set up; otherwise (or if sending fails)
        the request goes to the administrators (Users page). The same message is shown either way, so the form does not
        tell anyone which user names or addresses exist."""
        login_ = (f.get("u") or "").strip().lower()
        u = s.users.find(login_)
        user = s.users.get(u) if u else None
        s.user = u or "(unknown)"
        how = "unknown user name or e-mail"
        if user and user["active"]:
            if user.get("email") and mailer.configured():
                if s.users.recent_token(u):
                    how = "e-mail link already sent in the last minutes – not sent again"
                else:
                    sent, e = email_link(s, u)
                    how = f"reset link e-mailed to {sent}" if sent else f"e-mail failed ({e[:150]}) – request passed to the admins"
                    if not sent:
                        s.users.request_reset(u, f.get("note", ""))
            else:
                s.users.request_reset(u, f.get("note", ""))
                how = "request passed to the admins (" + ("no e-mail address" if not user.get("email") else "e-mail not set up") + ")"
        elif user:
            how = "user is inactive – nothing sent"
        s.audit("RESET REQUESTED", detail=f"{how}; " + (f.get("note") or "")[:200])
        info("If the user name or e-mail address belongs to an active account, a link to choose a new password has been e-mailed "
             "to its address (check the spam folder; the link expires in "
             f"{mailer.link_minutes('reset')} minutes). If the account has no e-mail address, your administrator has been asked "
             "to reset the password – they will give you a temporary password.")
        return redirect(url_for("login"))

    @app.route("/password/reset/<token>", methods=["GET", "POST"])
    def reset_password(token):
        """The page the e-mailed link opens: choose a new password (no login needed; the link works once)."""
        s = store()
        if len(token) > 200:
            abort(404)
        u = s.users.check_token(token)
        if not u:
            return render_template("reset_password.html", valid=False, page_title="Reset password")
        purpose = s.users.token_purpose(token)
        if request.method == "POST":
            n1, n2 = request.form.get("n1", ""), request.form.get("n2", "")
            if n1 != n2:
                err("The passwords do not match.")
            else:
                try:
                    s.users.use_token(token, n1)
                    s.user = u
                    s.audit("PASSWORD RESET", detail=f"{u} – new password chosen from the e-mailed " + ("new-account" if purpose == "welcome" else "reset") + " link")
                    session.clear()
                    ok("Password saved – log in with your user name and the new password.")
                    return redirect(url_for("login"))
                except Exception as e:
                    err(str(e))
        return render_template("reset_password.html", valid=True, user=s.users.get(u), welcome=purpose == "welcome", page_title="Choose a new password")

    @app.route("/logout")
    def logout():
        if current_user():
            store().audit("LOGOUT", detail="web app")
        session.clear()
        return redirect(url_for("login"))

    @app.route("/password/new", methods=["GET", "POST"])
    def forced_password():
        me = current_user()
        if not me:
            return redirect(url_for("login"))
        if request.method == "POST":
            n1, n2 = request.form.get("n1", ""), request.form.get("n2", "")
            if n1 != n2:
                err("The passwords do not match.")
            else:
                try:
                    store().users.set_password(me["username"], n1)
                    store().audit("PASSWORD CHANGED", detail=f"{me['username']} – replaced temporary password")
                    ok("Password changed."); return redirect(url_for("home"))
                except Exception as e:
                    err(str(e))
        return render_template("password_forced.html")

    @app.route("/password", methods=["GET", "POST"])
    @login_required
    def my_password():
        me = current_user()
        if request.method == "POST":
            f = request.form
            if not store().users.verify(me["username"], f.get("o", "")):
                err("Current password is wrong.")
            elif f.get("n1") != f.get("n2"):
                err("New passwords do not match.")
            else:
                try:
                    store().users.set_password(me["username"], f.get("n1", ""))
                    store().audit("PASSWORD CHANGED", detail=me["username"]); ok("Password changed.")
                    return redirect(url_for("home"))
                except Exception as e:
                    err(str(e))
        return render_template("password.html", page_title="My account")

    @app.route("/select", methods=["POST", "GET"])
    @login_required
    def select():
        f = request.values
        if f.get("rest"):
            if f.get("rest") != session.get("rest"):
                session.pop("bar", None)
            session["rest"] = f.get("rest")
        if f.get("bar"):
            session["bar"] = f.get("bar")
        if f.get("day"):
            try:
                session["day"] = dt.date.fromisoformat(f.get("day")).isoformat()
            except ValueError:
                err("Not a valid date.")
        return redirect(safe_next(f.get("next")))

    @app.route("/")
    @login_required
    def home():
        from .core import selection
        if selection() is None:
            return render_template("message.html", title="No bars", text="You have no bars assigned yet – ask your admin to assign you to a bar.")
        return redirect(url_for("summary"))
