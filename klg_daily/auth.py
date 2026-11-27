"""User accounts. Passwords are stored as salted PBKDF2-SHA256 hashes (never in plain text).
Roles and what they may do: see roles.py (head-office and unit roles, editable on the Roles page).

Each user has a first name, second name, payroll number and e-mail address. Users are only ever added by an admin
(Users page) or on the server's terminal (manage.py user add) – there is no self sign-up.
Forgotten passwords: a single-use link is e-mailed to the user (password_tokens); only a SHA-256 hash of the link's
token is stored, so the database alone cannot be used to reset a password."""
import hashlib, hmac, os, re, secrets, string, datetime as dt

from .roles import BUILTIN_KEYS, default_perms
ROLES = tuple(BUILTIN_KEYS)                 # the built-in roles; more can be added on the Roles page
ITER = 200_000
DETAILS = ("first_name", "second_name", "payroll_no", "email")

USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, full_name TEXT, role TEXT, salt TEXT, pw_hash TEXT,
                                  active INTEGER DEFAULT 1, created TEXT, created_by TEXT, last_login TEXT);
"""

def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ITER).hex()

def _now(delta_minutes=0):
    return (dt.datetime.now() + dt.timedelta(minutes=delta_minutes)).strftime("%Y-%m-%d %H:%M:%S")

def can(role, action):
    """A built-in role's default permission (see roles.PERMS). The app checks the roles table instead (Roles.can),
    which also knows custom roles and each unit's own settings. 'admin' = may manage users."""
    return ("users" if action == "admin" else action) in default_perms(role)

RESET_SCHEMA = """
CREATE TABLE IF NOT EXISTS reset_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, requested TEXT, note TEXT,
                                           status TEXT DEFAULT 'open', handled_by TEXT, handled TEXT);
"""

TOKENS_SCHEMA = """
CREATE TABLE IF NOT EXISTS password_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, token_hash TEXT, purpose TEXT,
                                            created TEXT, expires TEXT, used TEXT, requested_ip TEXT);
"""

def temp_password(n=10):
    """Readable temporary password, e.g. 'Kq7-mR4x-2p' (no 0/O/1/l)."""
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    raw = "".join(secrets.choice(alphabet) for _ in range(n))
    return f"{raw[:3]}-{raw[3:7]}-{raw[7:]}"

def _token_hash(token):
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")

def split_name(full_name):
    """'Wanjiru Kamau Njeri' -> ('Wanjiru', 'Kamau Njeri')"""
    parts = (full_name or "").split()
    return (parts[0] if parts else ""), " ".join(parts[1:])

class Users:
    def __init__(self, con, migrate=True):
        self.con = con
        if migrate:
            con.executescript(USERS_SCHEMA)
            con.executescript(RESET_SCHEMA)
            con.executescript(TOKENS_SCHEMA)
            con.add_column("users", "must_change INTEGER DEFAULT 0")
            for c in DETAILS:
                con.add_column("users", f"{c} TEXT")
            # users created before first / second names existed: split the full name once
            for u, full in con.execute("SELECT username, full_name FROM users WHERE first_name IS NULL AND second_name IS NULL").fetchall():
                f, s = split_name(full)
                con.execute("UPDATE users SET first_name=?, second_name=? WHERE username=?", (f, s, u))
            con.commit()

    def count(self):
        return self.con.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    # ---- details
    def _clean_details(self, username, first_name, second_name, payroll_no, email):
        first_name, second_name = (first_name or "").strip(), (second_name or "").strip()
        payroll_no, email = (payroll_no or "").strip(), (email or "").strip().lower()
        if email and not _EMAIL.match(email):
            raise ValueError(f"'{email}' is not a valid e-mail address")
        if email and self.con.execute("SELECT 1 FROM users WHERE email=? AND username<>?", (email, username)).fetchone():
            raise ValueError(f"the e-mail address {email} is already used by another user")
        if payroll_no and self.con.execute("SELECT 1 FROM users WHERE payroll_no=? AND username<>?", (payroll_no, username)).fetchone():
            raise ValueError(f"payroll number {payroll_no} is already used by another user")
        return first_name, second_name, payroll_no or None, email or None

    def create(self, username, full_name, role, password, created_by, restaurant=None,
               first_name=None, second_name=None, payroll_no=None, email=None):
        """full_name is used for the first / second name when those are not given (older callers)."""
        self._check_role(role)
        if len(password) < 8:
            raise ValueError("password must be at least 8 characters")
        username = (username or "").strip().lower()
        if not username:
            raise ValueError("user name is required")
        if not _USERNAME.match(username):
            raise ValueError("user name: 2–64 lower-case letters, digits, '.', '_' or '-' (no spaces), e.g. wkamau")
        if self.con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError(f"user name '{username}' already exists")
        if first_name is None and second_name is None:
            first_name, second_name = split_name(full_name)
        first_name, second_name, payroll_no, email = self._clean_details(username, first_name, second_name, payroll_no, email)
        full = f"{first_name} {second_name}".strip() or (full_name or "").strip()
        salt = os.urandom(16).hex()
        self.con.execute("INSERT INTO users (username, full_name, role, salt, pw_hash, active, created, created_by, restaurant, "
                         "first_name, second_name, payroll_no, email) VALUES (?,?,?,?,?,1,?,?,?,?,?,?,?)",
                         (username, full, role, salt, _hash(password, salt), _now(), created_by, restaurant or None,
                          first_name, second_name, payroll_no, email))
        self.con.commit()
        return username

    def update_details(self, username, first_name, second_name, payroll_no, email):
        first_name, second_name, payroll_no, email = self._clean_details(username, first_name, second_name, payroll_no, email)
        self.con.execute("UPDATE users SET first_name=?, second_name=?, full_name=?, payroll_no=?, email=? WHERE username=?",
                         (first_name, second_name, f"{first_name} {second_name}".strip(), payroll_no, email, username))
        self.con.commit()

    def find(self, login):
        """User name or e-mail address -> user name (or None)."""
        x = (login or "").strip().lower()
        if not x:
            return None
        r = self.con.execute("SELECT username FROM users WHERE username=?", (x,)).fetchone()
        if not r and "@" in x:
            r = self.con.execute("SELECT username FROM users WHERE email=?", (x,)).fetchone()
        return r[0] if r else None

    def verify(self, username, password):
        """username may also be the user's e-mail address."""
        u = self.find(username)
        r = self.con.execute("SELECT salt, pw_hash, role, active, full_name, restaurant, must_change FROM users WHERE username=?", (u,)).fetchone() if u else None
        if not r or not r[3]:
            return None
        if hmac.compare_digest(_hash(password, r[0]), r[1]):
            self.con.execute("UPDATE users SET last_login=? WHERE username=?", (_now(), u))
            self.con.commit()
            return {"username": u, "role": r[2], "full_name": r[4], "restaurant": r[5] or "", "must_change": bool(r[6])}
        return None

    def set_password(self, username, password, must_change=False):
        if len(password) < 8:
            raise ValueError("password must be at least 8 characters")
        salt = os.urandom(16).hex()
        username = username.strip().lower()
        self.con.execute("UPDATE users SET salt=?, pw_hash=?, must_change=? WHERE username=?",
                         (salt, _hash(password, salt), 1 if must_change else 0, username))
        # a new password makes every reset link sent earlier useless
        self.con.execute("UPDATE password_tokens SET used=? WHERE username=? AND used IS NULL", (f"superseded {_now()}", username))
        self.con.commit()

    # ---- password reset by e-mail: single-use links
    def create_token(self, username, purpose="reset", minutes=60, ip=""):
        """Returns the token for the link; only its hash is stored."""
        token = secrets.token_urlsafe(32)
        self.con.execute("INSERT INTO password_tokens (username, token_hash, purpose, created, expires, requested_ip) VALUES (?,?,?,?,?,?)",
                         (username, _token_hash(token), purpose, _now(), _now(minutes), (ip or "")[:64]))
        self.con.commit()
        return token

    def recent_token(self, username, minutes=2):
        """True when a link was sent to this user in the last few minutes (no flood of e-mails)."""
        return self.con.execute("SELECT 1 FROM password_tokens WHERE username=? AND created >= ?", (username, _now(-minutes))).fetchone() is not None

    def check_token(self, token):
        """The user name the link belongs to, or None when the link is unknown, used, expired or the user is inactive."""
        r = self.con.execute("SELECT t.username, t.expires, t.used, u.active, t.purpose FROM password_tokens t JOIN users u ON u.username=t.username "
                             "WHERE t.token_hash=?", (_token_hash(token),)).fetchone()
        if not r or r[2] or not r[3] or r[1] < _now():
            return None
        return r[0]

    def token_purpose(self, token):
        r = self.con.execute("SELECT purpose FROM password_tokens WHERE token_hash=?", (_token_hash(token),)).fetchone()
        return r[0] if r else ""

    def use_token(self, token, password):
        """Sets the new password from a valid link and closes the link (and any open reset request). Returns the user name."""
        u = self.check_token(token)
        if not u:
            raise ValueError("this link is not valid any more – ask for a new one")
        self.set_password(u, password)
        self.con.execute("UPDATE password_tokens SET used=? WHERE token_hash=?", (f"used {_now()}", _token_hash(token)))
        self.con.execute("UPDATE reset_requests SET status='done', handled_by='e-mail link', handled=? WHERE username=? AND status='open'", (_now(), u))
        self.con.commit()
        return u

    # ---- password reset requests (login screen "Forgot password?" when no e-mail can be sent) and admin resets
    def request_reset(self, username, note=""):
        """Stores a request. Returns True if the user exists (the caller shows the same message either way)."""
        u = (username or "").strip().lower()
        exists = self.con.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone() is not None
        if exists and not self.con.execute("SELECT 1 FROM reset_requests WHERE username=? AND status='open'", (u,)).fetchone():
            self.con.execute("INSERT INTO reset_requests (username, requested, note) VALUES (?,?,?)", (u, _now(), (note or "")[:300]))
            self.con.commit()
        return exists

    def open_requests(self):
        return self.con.read_sql("SELECT r.id, r.username, u.full_name, u.role, u.restaurant, u.email, r.requested, r.note FROM reset_requests r "
                                 "LEFT JOIN users u ON u.username=r.username WHERE r.status='open' ORDER BY r.requested")

    def admin_reset(self, username, by):
        """Sets a temporary password the user must change at next login; closes open requests. Returns the password."""
        pw = temp_password()
        self.set_password(username, pw, must_change=True)
        self.con.execute("UPDATE users SET active=1 WHERE username=?", (username,))
        self.con.execute("UPDATE reset_requests SET status='done', handled_by=?, handled=? WHERE username=? AND status='open'", (by, _now(), username))
        self.con.commit()
        return pw

    def dismiss_request(self, rid, by):
        self.con.execute("UPDATE reset_requests SET status='dismissed', handled_by=?, handled=? WHERE id=?", (by, _now(), rid)); self.con.commit()

    def _check_role(self, role):
        try:
            known = [k for (k,) in self.con.execute("SELECT role_key FROM roles")]
        except Exception:
            known = list(ROLES)
        if role not in (known or ROLES):
            raise ValueError(f"unknown role '{role}' – one of: {', '.join(known or ROLES)}")

    def set_role(self, username, role):
        self._check_role(role)
        self.con.execute("UPDATE users SET role=? WHERE username=?", (role, username)); self.con.commit()

    def set_restaurant(self, username, restaurant):
        self.con.execute("UPDATE users SET restaurant=? WHERE username=?", (restaurant or None, username)); self.con.commit()

    FIELDS = ["username", "full_name", "role", "restaurant", "active", "first_name", "second_name", "payroll_no", "email", "must_change", "last_login"]

    def get(self, username):
        r = self.con.execute(f"SELECT {', '.join(self.FIELDS)} FROM users WHERE username=?", ((username or "").strip().lower(),)).fetchone()
        return dict(zip(self.FIELDS, r)) if r else None

    def set_active(self, username, active):
        self.con.execute("UPDATE users SET active=? WHERE username=?", (1 if active else 0, username)); self.con.commit()

    def list(self):
        return self.con.read_sql("SELECT username, first_name, second_name, payroll_no, email, role, active, created, created_by, last_login "
                                 "FROM users ORDER BY username")
