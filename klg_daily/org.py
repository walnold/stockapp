"""Restaurants, their bars, and which users may work on which bars.

* A restaurant (e.g. KLG – Kengele's) has one or more bars (Main, Garden, Outside Catering).
* Each bar has a fixed key used in all stored data (counts, MC, POS, notes, audit).
* Users: what they see depends on their role (roles.py): a head-office (TCS) role sees every unit and outlet; a unit
  role with "all outlets" sees every outlet of the user's unit; other unit roles only the outlets assigned to them.
* Each unit has a profile: name, address, contacts, manager, tax PIN, notes and a logo (data/logos)."""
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
    "Event Kitchen": "Outside-catering kitchen – its own food stock for events: no opening stock at the start of the month, works only "
                     "when there are events; food sold on its revenue centre is taken from its stock through the recipes",
}


def is_kitchen(kind):
    """Reads the food groups of the POS report and takes dishes out of stock through their recipes."""
    return kind in ("Kitchen", "Event Kitchen")


def is_event(kind):
    """Works only on event days: no opening stock carried into the month, idle days are normal."""
    return kind in ("Event", "Event Kitchen")


def rc_norm(name):
    return " ".join(str(name).lower().split())


def is_catering_rc(name):
    """A POS revenue centre of outside catering – its food comes from the catering kitchen, never the main kitchen."""
    n = rc_norm(name)
    return "catering" in n or "outside" in n or "event" in n

def guess_kind(name):
    n = str(name).lower()
    if ("outside" in n or "catering" in n) and "kitchen" in n:
        return "Event Kitchen"
    if "outside" in n or "catering" in n or n.strip() in ("oc", "klg-oc"):
        return "Event"
    if "virtual" in n or "warehouse" in n:
        return "Warehouse"
    if "kitchen" in n:
        return "Kitchen"
    return "Standard"

def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

PROFILE = [("name", "Name"), ("legal_name", "Registered / legal name"), ("address", "Address"), ("town", "Town"),
           ("phone", "Phone"), ("email", "E-mail"), ("manager", "Unit manager"), ("tax_pin", "KRA PIN / VAT no."),
           ("opening_hours", "Opening hours"), ("description", "About the unit")]


class Org:
    def __init__(self, con, migrate=True, roles=None):
        self.con = con
        self.roles = roles
        if not migrate:
            return
        con.executescript(SCHEMA)
        con.add_column("users", "restaurant TEXT")
        con.add_column("audit", "restaurant TEXT")
        if self.con.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
            self._first_setup()
        con.add_column("bars", "kind TEXT")
        for c, _ in PROFILE[1:]:
            con.add_column("restaurants", f"{c} TEXT")
        for c in ("logo TEXT", "profile_changed TEXT", "profile_changed_by TEXT"):
            con.add_column("restaurants", c)
        con.add_column("bars", "revenue_centres TEXT")        # kitchens: the POS revenue centres whose food they supply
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

    def revenue_centres(self, bar_key):
        """The POS revenue centres a kitchen supplies (as named on the Simphony report), [] when not set."""
        r = self.con.execute("SELECT revenue_centres FROM bars WHERE bar_key=?", (bar_key,)).fetchone()
        return [x.strip() for x in str(r[0] or "").split(",") if x.strip()] if r else []

    def set_revenue_centres(self, bar_key, text):
        names = [x.strip() for x in re.split(r"[,\n;]", str(text or "")) if x.strip()]
        self.con.execute("UPDATE bars SET revenue_centres=? WHERE bar_key=?", (", ".join(names) or None, bar_key)); self.con.commit()
        return names

    def kitchens(self, restaurant):
        """The unit's kitchens: [(bar_key, name, kind, [revenue centres])]."""
        return [(b.bar_key, b.name, b.kind, self.revenue_centres(b.bar_key)) for b in self.bars(restaurant).itertuples() if is_kitchen(b.kind)]

    def rc_kitchen(self, restaurant, rc, kitchens=None):
        """The kitchen supplying a POS revenue centre: (bar_key, name), or None when it cannot be told. The revenue centres
        set on Units & outlets come first; otherwise outside catering always has its own kitchen (the unit's Event Kitchen)
        and every other revenue centre is supplied by the main kitchen."""
        ks = self.kitchens(restaurant) if kitchens is None else kitchens
        for k, n, _, rr in ks:
            if rc_norm(rc) in {rc_norm(x) for x in rr}:
                return (k, n)
        want = "Event Kitchen" if is_catering_rc(rc) else "Kitchen"
        cand = [(k, n) for k, n, kind, rr in ks if kind == want and not rr]
        return cand[0] if len(cand) == 1 else None

    def default_supply(self, bar_key):
        """What a kitchen supplies when its revenue centres are not set (text for the screens)."""
        if self.revenue_centres(bar_key):
            return ""
        return "outside catering" if self.bar_kind(bar_key) == "Event Kitchen" else "every revenue centre except outside catering"

    def catering_without_kitchen(self, restaurant=None):
        """Outside-catering outlets that have no kitchen of their own yet: [(restaurant, name)]."""
        b = self.bars(restaurant)
        names = {(r.restaurant, r.name.lower()) for r in b.itertuples() if r.kind == "Event Kitchen"}
        has_ek = {r.restaurant for r in b.itertuples() if r.kind == "Event Kitchen"}
        return [(r.restaurant, r.name) for r in b.itertuples() if r.kind == "Event"
                and (r.restaurant, f"{r.name} kitchen".lower()) not in names and r.restaurant not in has_ek]

    def add_event_kitchen(self, restaurant, event_name, by):
        """Outside catering always has its own kitchen: an Event Kitchen outlet '<name> Kitchen'."""
        name = event_name if "kitchen" in event_name.lower() else f"{event_name} Kitchen"
        return self.add_bar(restaurant, name, by, "Event Kitchen")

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

    # ---------------------------------------------------------------- unit profile
    def profile(self, code):
        cols = ["code"] + [c for c, _ in PROFILE] + ["logo", "active", "profile_changed", "profile_changed_by"]
        r = self.con.execute(f"SELECT {', '.join(cols)} FROM restaurants WHERE code=?", (code,)).fetchone()
        return dict(zip(cols, r)) if r else None

    def save_profile(self, code, fields, by):
        if not self.profile(code):
            raise ValueError("unit not found")
        vals = {c: " ".join(str(fields.get(c) or "").split()) if c != "description" else str(fields.get(c) or "").strip() for c, _ in PROFILE}
        if not vals["name"]:
            raise ValueError("the unit needs a name")
        if vals["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", vals["email"]):
            raise ValueError(f"'{vals['email']}' is not an e-mail address")
        sets = ", ".join(f"{c}=?" for c in vals)
        self.con.execute(f"UPDATE restaurants SET {sets}, profile_changed=?, profile_changed_by=? WHERE code=?",
                         (*vals.values(), _now(), by, code))
        self.con.commit()
        return vals

    def set_logo(self, code, filename, by):
        self.con.execute("UPDATE restaurants SET logo=?, profile_changed=?, profile_changed_by=? WHERE code=?", (filename, _now(), by, code))
        self.con.commit()

    # ---------------------------------------------------------------- access
    def role_info(self, me):
        if self.roles is not None:
            return self.roles.info(me)
        from .roles import default_perms, BUILTIN
        b = next((x for x in BUILTIN if x[0] == me.get("role")), None)
        return dict(key=me.get("role"), label=me.get("role"), scope=b[2] if b else "unit", all_outlets=bool(b and b[3]),
                    perms=default_perms(me.get("role")), head_office=bool(b and b[2] == "head_office"))

    def is_head_office(self, me):
        """Head office (TCS): sees every unit."""
        return bool(me) and self.role_info(me)["head_office"]

    def is_main_admin(self, me):
        """Kept for older code: a head-office user (all units)."""
        return self.is_head_office(me)

    def allowed_bars(self, me):
        """DataFrame of the bars this user may open."""
        ri = self.role_info(me)
        if ri["head_office"]:
            return self.bars()
        if ri["all_outlets"]:
            return self.bars(me["restaurant"]) if me.get("restaurant") else self.bars().iloc[0:0]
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
        info = {(r, x): self.role_info(dict(role=r, restaurant=x)) for r, x in set(zip(df.role, df.restaurant))}
        df["role_name"] = [info[(r, x)]["label"] for r, x in zip(df.role, df.restaurant)]
        ho = [info[(r, x)]["head_office"] for r, x in zip(df.role, df.restaurant)]
        allo = [info[(r, x)]["all_outlets"] for r, x in zip(df.role, df.restaurant)]
        df.loc[ho, "bars"] = "all units (head office)"
        df.loc[[a and not h for a, h in zip(allo, ho)], "bars"] = "all outlets of the unit"
        if self.is_head_office(me):
            return df
        return df[df.restaurant == me["restaurant"]]
