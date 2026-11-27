"""Server-side tasks – run in the app folder (cPanel: Setup Python App -> copy the "source …/activate" command into
Terminal first). No login is needed: whoever can run this on the server already controls the app. Every change is
written to the audit log as user 'terminal'.

  python manage.py check                         settings, database, e-mail, AI reading, Cloudinary – what works on this server
  python manage.py init-db                       create / upgrade the database tables (also done at the first request)
  python manage.py copy-sqlite [--from data/stock.db] [--replace]
                                                 copy an existing SQLite database into the DATABASE_URL database (MariaDB / MySQL)

  python manage.py user list                     users (with names, payroll numbers, e-mail), restaurants and bars
  python manage.py user add USERNAME --first Wanjiru --second Kamau --payroll P0123 --email w@x.co.ke --role controller
                     --restaurant KLG --bars "Main,Garden"      (--role admin without --restaurant = main admin)
                     [--invite]   e-mail a link to choose the password instead of typing one here
  python manage.py user edit USERNAME [--first …] [--second …] [--payroll …] [--email …] [--role …] [--active | --inactive]
  python manage.py user reset USERNAME           type a new password (also reactivates the user)
  python manage.py user reset-link USERNAME      e-mail the user a link to choose a new password

  python manage.py mail-test you@example.com     send a test e-mail with the MAIL_* settings
  python manage.py scans upload-pending          retry Cloudinary uploads that failed (fine as a daily cron job)
  python manage.py cleanup [--days 7]            delete old temporary upload / reading files from data/work

Passwords are asked for twice and not shown (or taken from STOCK_NEW_PASSWORD, for scripts)."""
import argparse, getpass, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)
from dotenv import load_dotenv                      # noqa: E402
load_dotenv(os.path.join(HERE, ".env"))

from klg_daily import db, mailer                     # noqa: E402
from klg_daily.settings import DATA, REPORTS, WORK, base_url   # noqa: E402
from klg_daily.auth import ROLES                     # noqa: E402


def store():
    from klg_daily.store import Store
    st = Store()
    st.user = "terminal"
    return st


def ask_password(user):
    if os.environ.get("STOCK_NEW_PASSWORD"):
        return os.environ["STOCK_NEW_PASSWORD"]
    pw = getpass.getpass(f"Password for {user} (8+ characters, not shown while typing): ")
    if pw != getpass.getpass("Repeat the password: "):
        sys.exit("Passwords do not match - nothing changed.")
    return pw


def link_base():
    b = base_url()
    if not b:
        sys.exit("Set STOCK_BASE_URL in .env (the app's address, e.g. https://stock.yourcompany.co.ke) so the e-mailed link points to the app.")
    return b


def check_restaurant(st, code):
    code = (code or "").strip().upper()
    if code and code not in set(st.org.restaurants(active_only=False).code):
        sys.exit(f"Unknown restaurant '{code}'. Known: {', '.join(st.org.restaurants(active_only=False).code)}")
    return code


# ---------------------------------------------------------------------------------------------------- check
def cmd_check(a):
    ok_all = True

    def line(ok, what, detail=""):
        nonlocal ok_all
        ok_all &= ok in (True, None)
        mark = {True: "OK  ", False: "FAIL", None: "--  "}[ok]
        print(f"[{mark}] {what}" + (f": {detail}" if detail else ""))

    print(f"App folder   {HERE}\nData folder  {DATA}\nReports      {REPORTS}\nDatabase     {db.describe()}\n")
    try:
        os.makedirs(WORK, exist_ok=True)
        t = os.path.join(WORK, ".write_test"); open(t, "w").write("x"); os.remove(t)
        line(True, "data folder is writable")
    except Exception as e:
        line(False, "data folder is writable", str(e))
    mp = os.path.join(DATA, "masters.xlsx")
    line(os.path.exists(mp), "masters.xlsx in the data folder", "" if os.path.exists(mp) else f"upload it to {mp}")
    try:
        st = store()
        line(True, "database connection and tables", f"{st.users.count()} user(s), {len(st.org.bars(active_only=False))} bar(s)")
        st.con.close()
    except Exception as e:
        line(False, "database connection and tables", str(e))
    secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
    line(True if len(secret) >= 32 else None, "FLASK_SECRET_KEY", "set" if secret else "not set – a random key is kept in data/secret_key")
    line(True if base_url() else None, "STOCK_BASE_URL (links in e-mails)", base_url() or "not set – links use the address the request came in on")
    if mailer.configured():
        s = mailer.settings()
        line(True, "e-mail (password reset links)", f"{s['server']}:{s['port']} {'SSL' if s['use_ssl'] else 'STARTTLS' if s['use_tls'] else 'plain'} "
                                                  f"from {s['sender']} – test it with: python manage.py mail-test you@example.com")
    else:
        line(None, "e-mail (password reset links)", "MAIL_SERVER not set – forgotten passwords go to the admins as requests")
    from klg_daily import ocr
    line(True if os.environ.get("ANTHROPIC_API_KEY") else None, "ANTHROPIC_API_KEY (AI reading of scans)",
         "set" if os.environ.get("ANTHROPIC_API_KEY") else "not set – users can type a key, or enter counts by hand")
    if ocr.can_render():
        line(True, "PDF pages can be rendered (pypdfium2)", "scans are straightened before reading")
    else:
        try:
            import pypdf  # noqa: F401
            line(None, "PDF pages can be rendered (pypdfium2)", "not available – PDF pages are sent to the AI as PDF (pypdf); previews shown as PDF")
        except ImportError:
            line(False, "PDF reading", "neither pypdfium2 nor pypdf is installed: pip install pypdf")
    if os.environ.get("ANTHROPIC_API_KEY") and a.ai:
        try:
            r = ocr.client().messages.create(model=os.environ.get("STOCK_OCR_MODEL", "claude-sonnet-5-5"), max_tokens=5,
                                              messages=[{"role": "user", "content": "Reply OK"}])
            line(True, "AI service reachable from this server", "".join(getattr(b, "text", "") for b in r.content)[:20])
        except Exception as e:
            line(False, "AI service reachable from this server", f"{type(e).__name__}: {e} (blocked outgoing connections? set HTTPS_PROXY)")
    from klg_daily.scans import cloud_ready
    line(True if cloud_ready() else None, "Cloudinary (copies of the scans)", "set" if cloud_ready() else "not set – scans are kept in the data folder only")
    print("\nAll required parts work." if ok_all else "\nSome parts need attention (FAIL above).")
    if not a.ai and os.environ.get("ANTHROPIC_API_KEY"):
        print("Add --ai to also test the connection to the AI service.")
    return 0 if ok_all else 1


def cmd_init_db(a):
    st = store()
    print(f"Database ready: {db.describe()} – tables: {', '.join(sorted(st.con.tables()))}")


# ---------------------------------------------------------------------------------------------------- copy SQLite -> MySQL
def cmd_copy_sqlite(a):
    src_path = a.src or os.path.join(DATA, "stock.db")
    if not os.path.exists(src_path):
        sys.exit(f"No SQLite database at {src_path}")
    if not db.is_mysql(db.default_url()):
        sys.exit("DATABASE_URL is not a MariaDB / MySQL address – set it in .env first (copy-sqlite copies INTO that database).")
    src = db.connect(src_path)
    st = store()                                     # creates every table in the target
    dst = st.con
    fresh = st.users.count() == 0                    # nothing but the automatic first-run rows yet
    if not fresh and not a.replace:
        sys.exit("The target database already has users. Add --replace to delete ALL its data and copy the SQLite data over it.")
    print(f"Copying {src_path}\n     -> {db.describe()}")
    have = set(dst.tables())
    for t in src.tables():
        if t not in have:
            print(f"  {t}: not used by this version – skipped"); continue
        cols = [c for c in src.columns(t) if c in set(dst.columns(t))]
        dst.execute(f"DELETE FROM {t}")
        rows = src.execute(f"SELECT {', '.join(chr(34) + c + chr(34) for c in cols)} FROM {t} ORDER BY rowid").fetchall()
        sql = f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        for i in range(0, len(rows), 500):
            dst.executemany(sql, rows[i:i + 500])
        dst.commit()
        print(f"  {t}: {len(rows)} rows")
    from klg_daily.auth import Users
    Users(dst, migrate=True)                         # first / second names for users copied from an older database
    st.user = "terminal"; st.audit("DATABASE COPIED", detail=f"from SQLite {src_path} into {db.describe()}")
    print("Done. Restart the app (Setup Python App -> Restart) so it uses the new database.")


# ---------------------------------------------------------------------------------------------------- users
def cmd_roles(a):
    st = store()
    r = st.roles.list()
    r["outlets"] = r.all_outlets.map(lambda x: "all" if x else "assigned")
    print(r[["role_key", "label", "scope", "outlets", "perms", "users"]].to_string(index=False))


def cmd_user_list(a):
    st = store()
    u = st.org.users_visible_to({"username": "terminal", "role": "admin", "restaurant": ""})
    cols = ["username", "first_name", "second_name", "payroll_no", "email", "role", "restaurant", "active", "bars"]
    print("USERS"); print(u[cols].fillna("").to_string(index=False) if len(u) else "  (none)")
    print("\nRESTAURANTS"); print(st.org.restaurants(active_only=False)[["code", "name", "active"]].to_string(index=False))
    print("\nBARS (use the bar_key with --bars)"); print(st.org.bars(active_only=False)[["bar_key", "restaurant", "name", "active"]].to_string(index=False))


def cmd_user_add(a):
    import secrets
    st = store()
    user = a.username.strip().lower()
    rest = check_restaurant(st, a.restaurant)
    if a.role == "admin" and rest:
        a.role = "unit_admin"                     # before roles existed: an admin of a restaurant
    ri = st.roles.get(a.role)
    if not ri:
        sys.exit(f"Unknown role '{a.role}'. Roles: {', '.join(st.roles.keys())} (python manage.py roles)")
    if ri["scope"] == "head_office":
        rest = None
    elif not rest:
        sys.exit(f"--restaurant is required for the unit role '{a.role}'")
    if st.users.get(user):
        sys.exit(f"User '{user}' already exists - use: python manage.py user edit {user}  /  user reset {user}")
    keys = [k.strip() for k in (a.bars or "").split(",") if k.strip()]
    if keys:
        own = set(st.org.bars(rest, active_only=False).bar_key)
        bad = [k for k in keys if k not in own]
        if bad:
            sys.exit(f"Not bars of {rest}: {bad}. Bars of {rest}: {', '.join(sorted(own))}")
    if a.invite:
        if not a.email:
            sys.exit("--invite needs --email")
        if not mailer.configured():
            sys.exit("--invite: e-mail is not set up (MAIL_SERVER in .env). Leave out --invite to type a password.")
        base = link_base()
    first, second = a.first, a.second
    if first is None and second is None and a.name:
        first, second = a.name.split(" ", 1) if " " in a.name else (a.name, "")
    pw = secrets.token_urlsafe(24) if a.invite else ask_password(user)
    st.users.create(user, "", a.role, pw, "terminal", rest or None, first or "", second or "", a.payroll, a.email)
    if keys and not ri["all_outlets"]:
        st.org.set_user_bars(user, keys, "terminal")
    kind = f"{ri['label']} (head office, all units)" if ri["scope"] == "head_office" else f"{ri['label']} of {rest}"
    st.audit("USER CREATED", detail=f"{user} ({kind}; bars {keys}; payroll {a.payroll or '-'}; e-mail {a.email or '-'}) via terminal")
    print(f"Created '{user}' as {kind}" + (f" with bars {', '.join(keys)}." if keys else "."))
    if a.invite:
        try:
            sent = mailer.send_password_link(st, user, base, "welcome", "the administrator")
            st.audit("ACCOUNT LINK SENT", detail=f"{user} – e-mailed to {sent}")
            print(f"A link to choose the password was e-mailed to {sent}.")
        except Exception as e:
            print(f"The e-mail was NOT sent ({e}). Set a password with: python manage.py user reset {user}")


def cmd_user_edit(a):
    st = store()
    u = st.users.get(a.username)
    if not u:
        sys.exit(f"No user '{a.username}'. Run 'python manage.py user list' to see the users.")
    pick = lambda new, old: old if new is None else new
    st.users.update_details(u["username"], pick(a.first, u["first_name"]), pick(a.second, u["second_name"]),
                            pick(a.payroll, u["payroll_no"]), pick(a.email, u["email"]))
    if a.role:
        st.users.set_role(u["username"], a.role)
    if a.active or a.inactive:
        st.users.set_active(u["username"], bool(a.active))
    n = st.users.get(u["username"])
    st.audit("USER CHANGED", detail=f"{n['username']}: {n['first_name']} {n['second_name']}, payroll {n['payroll_no'] or '-'}, "
                                    f"e-mail {n['email'] or '-'}, role {n['role']}, {'active' if n['active'] else 'inactive'} via terminal")
    print(f"Updated '{n['username']}': {n['first_name']} {n['second_name']}, payroll {n['payroll_no'] or '-'}, e-mail {n['email'] or '-'}, "
          f"role {n['role']}, {'active' if n['active'] else 'inactive'}.")


def cmd_user_reset(a):
    st = store()
    u = st.users.find(a.username)
    if not u:
        sys.exit(f"No user '{a.username}'. Run 'python manage.py user list' to see the users.")
    st.users.set_password(u, ask_password(u)); st.users.set_active(u, True)
    st.audit("PASSWORD RESET", detail=f"{u} via terminal")
    print(f"Password for '{u}' changed. Log in with the new password.")


def cmd_user_reset_link(a):
    st = store()
    u = st.users.find(a.username)
    if not u:
        sys.exit(f"No user '{a.username}'.")
    if not mailer.configured():
        sys.exit("E-mail is not set up (MAIL_SERVER in .env). Use: python manage.py user reset " + u)
    try:
        sent = mailer.send_password_link(st, u, link_base(), "reset", "terminal")
    except Exception as e:
        sys.exit(f"Not sent: {e}")
    st.audit("PASSWORD RESET LINK SENT", detail=f"{u} – e-mailed to {sent} via terminal")
    print(f"Reset link e-mailed to {sent} (valid {mailer.link_minutes('reset')} minutes).")


# ---------------------------------------------------------------------------------------------------- other
def cmd_mail_test(a):
    if not mailer.configured():
        sys.exit("E-mail is not set up: add MAIL_SERVER, MAIL_PORT, MAIL_USERNAME, MAIL_PASSWORD (and MAIL_FROM) to .env.")
    s = mailer.settings()
    print(f"Sending through {s['server']}:{s['port']} ({'SSL' if s['use_ssl'] else 'STARTTLS' if s['use_tls'] else 'plain'}) as {s['sender']} …")
    try:
        mailer.send(a.to, f"{mailer.APP_NAME}: test e-mail", "This is a test e-mail from the stock app. E-mail works – password reset links can be sent.")
    except Exception as e:
        sys.exit(f"Not sent: {type(e).__name__}: {e}")
    print(f"Sent to {a.to}. Check the inbox (and the spam folder).")


def cmd_scans_upload_pending(a):
    from klg_daily import scans as scans_mod
    st = store(); st.user = "cloud-upload"
    todo = st.q("SELECT id, bar FROM scans WHERE COALESCE(cloud_status,'') <> 'uploaded' ORDER BY id")
    done = 0
    for r in todo.itertuples():
        status, msg = scans_mod.upload_and_record(st, int(r.id), st.org.restaurant_of(r.bar))
        done += status == "uploaded"
        print(f"  scan {r.id} ({r.bar}): {status}" + (f" – {msg[:150]}" if status != "uploaded" else ""))
    print(f"{done} of {len(todo)} waiting scan(s) uploaded.")


def cmd_cleanup(a):
    cut, n = time.time() - a.days * 86400, 0
    for sub in ("uploads", "scans", os.path.join("scans", "pages"), "jobs"):
        d = os.path.join(WORK, sub)
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if os.path.isfile(p) and os.path.getmtime(p) < cut:
                os.remove(p); n += 1
    print(f"Removed {n} temporary file(s) older than {a.days} days from {WORK}.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="manage.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="what works on this server"); p.add_argument("--ai", action="store_true", help="also call the AI service once")
    p.set_defaults(fn=cmd_check)
    sub.add_parser("init-db", help="create / upgrade the tables").set_defaults(fn=cmd_init_db)
    sub.add_parser("roles", help="list the roles and what they may do").set_defaults(fn=cmd_roles)
    p = sub.add_parser("copy-sqlite", help="copy a SQLite database into DATABASE_URL")
    p.add_argument("--from", dest="src"); p.add_argument("--replace", action="store_true"); p.set_defaults(fn=cmd_copy_sqlite)

    pu = sub.add_parser("user", help="list / add / edit / reset users").add_subparsers(dest="ucmd", required=True)
    pu.add_parser("list").set_defaults(fn=cmd_user_list)
    p = pu.add_parser("add")
    p.add_argument("username"); p.add_argument("--first"); p.add_argument("--second"); p.add_argument("--name", default="", help="older form: full name")
    p.add_argument("--payroll"); p.add_argument("--email"); p.add_argument("--role", default="controller", help="role key (python manage.py roles); built-in: " + ", ".join(ROLES))
    p.add_argument("--restaurant", default=""); p.add_argument("--bars", default="", help='comma separated bar keys, e.g. "Main,Garden"')
    p.add_argument("--invite", action="store_true", help="e-mail a link to choose the password"); p.set_defaults(fn=cmd_user_add)
    p = pu.add_parser("edit")
    p.add_argument("username"); p.add_argument("--first"); p.add_argument("--second"); p.add_argument("--payroll"); p.add_argument("--email")
    p.add_argument("--role", help="role key"); g = p.add_mutually_exclusive_group(); g.add_argument("--active", action="store_true"); g.add_argument("--inactive", action="store_true")
    p.set_defaults(fn=cmd_user_edit)
    p = pu.add_parser("reset"); p.add_argument("username"); p.set_defaults(fn=cmd_user_reset)
    p = pu.add_parser("reset-link"); p.add_argument("username"); p.set_defaults(fn=cmd_user_reset_link)

    p = sub.add_parser("mail-test"); p.add_argument("to"); p.set_defaults(fn=cmd_mail_test)
    ps = sub.add_parser("scans").add_subparsers(dest="scmd", required=True)
    ps.add_parser("upload-pending").set_defaults(fn=cmd_scans_upload_pending)
    p = sub.add_parser("cleanup"); p.add_argument("--days", type=int, default=7); p.set_defaults(fn=cmd_cleanup)
    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except ValueError as e:
        sys.exit(f"Not changed: {e}")


if __name__ == "__main__":
    sys.exit(main())
