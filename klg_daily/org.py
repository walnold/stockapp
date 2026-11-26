"""Restaurants, their bars, and which users may work on which bars.

* A restaurant (e.g. KLG – Kengele's) has one or more bars (Main, Garden, Outside Catering).
* Each bar has a fixed key used in all stored data (counts, MC, POS, notes, audit).
* Users: an admin with no restaurant is the MAIN admin (all restaurants); an admin linked to a restaurant is that
  restaurant's admin (all its bars); controllers and viewers work only on the bars assigned to them."""
import re, datetime as dt
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS restaurants (code TEXT PRIMARY KEY, name TEXT, active INTEGER DEFAULT 1, created TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS bars (bar_key TEXT PRIMARY KEY, restaurant TEXT, name TEXT, active INTEGER DEFAULT 1, created TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS user_bars (username TEXT, bar_key TEXT, assigned TEXT, assigned_by TEXT, PRIMARY KEY (username, bar_key));
"""

BAR_KINDS = {
    "Standard": "Normal bar – opening stock, MC movements, POS sales and counts",
    "Event": "Outside catering – no opening stock at the start of the month; works only when there are events",
    "Warehouse": "Virtual warehouse – opening stock and MC movements, no POS sales",
    "Kitchen": "Kitchen / food store – opening stock, MC movements, counts; food sold on POS is taken from stock through the recipes",
}

def guess_kind(name):
    n = str(name).lower()
    if "outside" in n or "catering" in n or n.strip() in ("oc", "klg-oc"):
        return "Event"
    if "virtual" in n or "warehouse" in n:
        return "Warehouse"
    if "kitchen" in n:
        return "Kitchen"
    return "Standard"

def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

class Org:
    def __init__(self, con, migrate=True):
        self.con = con
        if not migrate:
            return
        con.executescript(SCHEMA)
        con.add_column("users", "restaurant TEXT")
        con.add_column("audit", "restaurant TEXT")
        if self.con.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
            self._first_setup()
        con.add_column("bars", "kind TEXT")
        for key, name, kind in con.execute("SELECT bar_key, name, kind FROM bars").fetchall():
            if not kind:                       # existing bars: type taken from the name (an admin can change it)
                con.execute("UPDATE bars SET kind=? WHERE bar_key=?", (guess_kind(name), key))
        con.commit()

    def _first_setup(self):
        """Existing installations: Kengele's with its three bars, keeping the bar keys already in the data."""
        self.con.execute("INSERT OR IGNORE INTO restaurants (code, name, active, created, created_by) VALUES ('KLG', 'Kengele''s', 1, ?, 'setup')", (_now(),))
        for b in ("Main", "Garden", "Outside Catering"):
            self.con.execute("INSERT OR IGNORE INTO bars (bar_key, restaurant, name, active, created, created_by) VALUES (?, 'KLG', ?, 1, ?, 'setup')", (b, b, _now()))
        # existing controllers / viewers keep access to the Kengele's bars
        for (u,) in self.con.execute("SELECT username FROM users WHERE role IN ('controller','viewer')").fetchall():
            self.con.execute("UPDATE users SET restaurant='KLG' WHERE username=?", (u,))
            for b in ("Main", "Garden", "Outside Catering"):
                self.con.execute("INSERT OR IGNORE INTO user_bars (username, bar_key, assigned, assigned_by) VALUES (?,?,?, 'setup')", (u, b, _now()))
        self.con.execute("UPDATE audit SET restaurant='KLG' WHERE bar IN ('Main','Garden','Outside Catering')")
        self.con.commit()

    # ---------------------------------------------------------------- restaurants & bars
    def restaurants(self, only=None, active_only=True):
        q = "SELECT code, name, active, created, created_by FROM restaurants WHERE 1=1" + (" AND active=1" if active_only else "")
        df = self.con.read_sql(q + " ORDER BY name")
        return df[df.code == only] if only else df

    def add_restaurant(self, code, name, by):
        code = re.sub(r"[^A-Za-z0-9]", "", code).upper()
        if not code or not name.strip():
            raise ValueError("code and name are required")
        if self.con.execute("SELECT 1 FROM restaurants WHERE code=?", (code,)).fetchone():
            raise ValueError(f"restaurant code {code} already exists")
        self.con.execute("INSERT INTO restaurants (code, name, active, created, created_by) VALUES (?,?,1,?,?)", (code, name.strip(), _now(), by)); self.con.commit()
        return code

    def bars(self, restaurant=None, active_only=True):
        q = "SELECT b.bar_key, b.restaurant, r.name AS restaurant_name, b.name, COALESCE(b.kind,'Standard') AS kind, b.active, b.created, b.created_by FROM bars b JOIN restaurants r ON r.code=b.restaurant WHERE 1=1"
        p = []
        if restaurant:
            q += " AND b.restaurant=?"; p.append(restaurant)
        if active_only:
            q += " AND b.active=1 AND r.active=1"
        return self.con.read_sql(q + " ORDER BY r.name, b.name", p)

    def add_bar(self, restaurant, name, by, kind=None):
        if not name.strip():
            raise ValueError("bar name is required")
        key = f"{restaurant}-{name.strip()}"
        if self.con.execute("SELECT 1 FROM bars WHERE bar_key=?", (key,)).fetchone():
            raise ValueError(f"{name} already exists in {restaurant}")
        kind = kind if kind in BAR_KINDS else guess_kind(name)
        self.con.execute("INSERT INTO bars (bar_key, restaurant, name, active, created, created_by, kind) VALUES (?,?,?,1,?,?,?)",
                         (key, restaurant, name.strip(), _now(), by, kind)); self.con.commit()
        return key

    def bar_kind(self, bar_key):
        r = self.con.execute("SELECT kind, name FROM bars WHERE bar_key=?", (bar_key,)).fetchone()
        if not r:
            return guess_kind(bar_key)
        return r[0] if r[0] in BAR_KINDS else guess_kind(r[1])

    def set_bar_kind(self, bar_key, kind):
        if kind not in BAR_KINDS:
            raise ValueError(f"unknown bar type {kind}")
        self.con.execute("UPDATE bars SET kind=? WHERE bar_key=?", (kind, bar_key)); self.con.commit()

    def set_bar_active(self, key, active):
        self.con.execute("UPDATE bars SET active=? WHERE bar_key=?", (1 if active else 0, key)); self.con.commit()

    def set_restaurant_active(self, code, active):
        self.con.execute("UPDATE restaurants SET active=? WHERE code=?", (1 if active else 0, code)); self.con.commit()

    def restaurant_of(self, bar_key):
        r = self.con.execute("SELECT restaurant FROM bars WHERE bar_key=?", (bar_key,)).fetchone()
        return r[0] if r else ""

    def bar_name(self, bar_key):
        r = self.con.execute("SELECT name FROM bars WHERE bar_key=?", (bar_key,)).fetchone()
        return r[0] if r else bar_key

    # ---------------------------------------------------------------- access
    def is_main_admin(self, me):
        return me["role"] == "admin" and not me.get("restaurant")

    def allowed_bars(self, me):
        """DataFrame of the bars this user may open."""
        if self.is_main_admin(me):
            return self.bars()
        if me["role"] == "admin":
            return self.bars(me["restaurant"])
        keys = [k for (k,) in self.con.execute("SELECT bar_key FROM user_bars WHERE username=?", (me["username"],))]
        b = self.bars()
        return b[b.bar_key.isin(keys)]

    def may_open(self, me, bar_key):
        return bar_key in set(self.allowed_bars(me).bar_key)

    def user_bars(self, username):
        return [k for (k,) in self.con.execute("SELECT bar_key FROM user_bars WHERE username=?", (username,))]

    def set_user_bars(self, username, keys, by):
        self.con.execute("DELETE FROM user_bars WHERE username=?", (username,))
        self.con.executemany("INSERT INTO user_bars (username, bar_key, assigned, assigned_by) VALUES (?,?,?,?)", [(username, k, _now(), by) for k in keys]); self.con.commit()

    def users_visible_to(self, me):
        df = self.con.read_sql("SELECT username, first_name, second_name, payroll_no, email, role, restaurant, active, created, created_by, last_login "
                               "FROM users ORDER BY username")
        df["bars"] = df.username.map(lambda u: ", ".join(self.bar_name(k) for k in self.user_bars(u)))
        df["restaurant"] = df["restaurant"].fillna("")
        df.loc[(df.role == "admin") & (df.restaurant == ""), "bars"] = "all restaurants (main admin)"
        df.loc[(df.role == "admin") & (df.restaurant != ""), "bars"] = "all bars of the restaurant"
        if self.is_main_admin(me):
            return df
        return df[df.restaurant == me["restaurant"]]
