"""Roles and role-based access control.

A ROLE is a set of permissions plus where it applies:

* scope "head_office" – TCS, the management board and head-office teams that oversee every unit. Such a user belongs
  to no unit and sees all units and all their outlets.
* scope "unit" – the staff of one unit (restaurant). The user belongs to that unit; with "all outlets" they see every
  outlet of it, otherwise only the outlets assigned to them on the Users page.

PERMISSIONS (what a role may do inside the outlets it can see) are listed in PERMS. Each unit can adjust what its
unit roles may do there (unit_role_perms): e.g. a unit where bar attendants also upload their counts. A unit's
admin may only grant what they hold themselves; head-office roles are the same in every unit.

The built-in roles are created on first start and can be edited (except the system administrator, who always has
every permission); further roles are added on the Roles page. Users who had the old roles keep their access:
admin of a unit -> unit_admin, admin without a unit -> admin (system administrator), controller and viewer as before."""
import datetime as dt, re

PERMS = [
    ("view", "View reports of the outlets they can see"),
    ("note", "Write notes on days and articles"),
    ("upload", "Upload counts, MC movements, POS reports and count scans"),
    ("clear", "Clear or re-load a day's data"),
    ("masters", "Edit articles, recipes, menu and POS map; import recipes; exclude MC documents"),
    ("shifts", "Allocate shifts; staff and departments"),
    ("audit", "See the audit log and change history"),
    ("users", "Add and change users"),
    ("unit", "Unit profile and logo, outlets; change other people's notes"),
    ("roles", "Roles and what they may do"),
    ("units", "Add new units (head office only)"),
]
PERM_KEYS = [p for p, _ in PERMS]
HEAD_OFFICE_ONLY = {"units"}
SCOPES = {"head_office": "Head office (TCS) – every unit", "unit": "Unit staff – one unit"}

ALL = set(PERM_KEYS)
BUILTIN = [
    # key, label, scope, all outlets, permissions, description
    ("admin", "System administrator (TCS)", "head_office", 1, ALL,
     "Head office. Everything in every unit, incl. new units, roles and users."),
    ("tcs_board", "TCS board member", "head_office", 1, {"view", "note", "audit"},
     "Management board overseeing all units: every report of every unit, notes and the audit log; changes nothing."),
    ("tcs_cost_control", "TCS cost controller", "head_office", 1, {"view", "note", "upload", "clear", "masters", "audit"},
     "Head-office cost control across all units: loads and corrects data, recipes and articles."),
    ("unit_admin", "Unit admin", "unit", 1, {"view", "note", "upload", "clear", "masters", "shifts", "audit", "users", "unit", "roles"},
     "Runs the unit: its users, outlets, profile and logo, shifts, recipes, and what each unit role may do there."),
    ("unit_manager", "Unit manager", "unit", 1, {"view", "note", "shifts", "audit"},
     "Manages the unit: every outlet's reports, shifts of the staff, audit log."),
    ("cost_control", "Cost control", "unit", 1, {"view", "note", "upload", "clear", "masters"},
     "The unit's cost controller: counts, MC and POS files, recipes and articles for every outlet of the unit."),
    ("controller", "Stock controller", "unit", 0, {"view", "note", "upload", "clear", "masters"},
     "Loads and checks the data of the outlets assigned to them."),
    ("bar_attendant", "Bar attendant", "unit", 0, {"view", "note"},
     "Sees the variances of the outlets assigned to them and writes notes."),
    ("viewer", "Viewer", "unit", 0, {"view"}, "Read only, assigned outlets."),
]
BUILTIN_KEYS = [b[0] for b in BUILTIN]

SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (role_key TEXT PRIMARY KEY, label TEXT, scope TEXT, all_outlets INTEGER DEFAULT 0, perms TEXT,
                                  description TEXT, builtin INTEGER DEFAULT 0, created TEXT, created_by TEXT, changed TEXT, changed_by TEXT);
CREATE TABLE IF NOT EXISTS unit_role_perms (restaurant TEXT, role_key TEXT, perms TEXT, changed TEXT, changed_by TEXT, PRIMARY KEY (restaurant, role_key));
"""


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean(perms, scope):
    p = {x for x in perms if x in ALL}
    if scope != "head_office":
        p -= HEAD_OFFICE_ONLY
    return p


def _join(p):
    return ",".join(k for k in PERM_KEYS if k in p)


def _split(s):
    return {x for x in str(s or "").split(",") if x}


def default_perms(role):
    """Permissions of a built-in role without a database (command line before the roles table exists)."""
    b = next((b for b in BUILTIN if b[0] == role), None)
    return set(b[4]) if b else set()


class Roles:
    def __init__(self, con, migrate=True):
        self.con = con
        self._memo = {}
        if not migrate:
            return
        con.executescript(SCHEMA)
        con.add_column("users", "restaurant TEXT")
        for key, label, scope, allo, perms, desc in BUILTIN:
            if not con.execute("SELECT 1 FROM roles WHERE role_key=?", (key,)).fetchone():
                con.execute("INSERT INTO roles (role_key, label, scope, all_outlets, perms, description, builtin, created, created_by) "
                            "VALUES (?,?,?,?,?,?,1,?, 'setup')", (key, label, scope, allo, _join(perms), desc, _now()))
        # old roles: an admin of a unit is that unit's admin; an admin without a unit stays the system administrator
        con.execute("UPDATE users SET role='unit_admin' WHERE role='admin' AND restaurant IS NOT NULL AND restaurant<>''")
        con.execute("UPDATE roles SET perms=? WHERE role_key='admin'", (_join(ALL),))     # always everything, also new permissions
        con.commit()

    # ---------------------------------------------------------------- reading
    def list(self):
        df = self.con.read_sql("SELECT role_key, label, scope, all_outlets, perms, description, builtin FROM roles ORDER BY scope, builtin DESC, label")
        n = dict(self.con.execute("SELECT role, COUNT(*) FROM users GROUP BY role").fetchall())
        df["users"] = df.role_key.map(lambda k: int(n.get(k, 0)))
        order = {k: i for i, k in enumerate(BUILTIN_KEYS)}
        df["o"] = df.role_key.map(lambda k: order.get(k, 99))
        return df.sort_values(["scope", "o", "label"]).drop(columns="o").reset_index(drop=True)

    def keys(self):
        return [k for (k,) in self.con.execute("SELECT role_key FROM roles")]

    def get(self, key):
        r = self.con.execute("SELECT role_key, label, scope, all_outlets, perms, description, builtin FROM roles WHERE role_key=?", (key,)).fetchone()
        if not r:
            return None
        return dict(key=r[0], label=r[1], scope=r[2], all_outlets=bool(r[3]), perms=_split(r[4]), description=r[5] or "", builtin=bool(r[6]))

    def unit_override(self, restaurant, key):
        r = self.con.execute("SELECT perms FROM unit_role_perms WHERE restaurant=? AND role_key=?", (restaurant or "", key)).fetchone()
        return _split(r[0]) if r else None

    def overrides(self, restaurant):
        return {k: _split(p) for k, p in self.con.execute("SELECT role_key, perms FROM unit_role_perms WHERE restaurant=?", (restaurant,)).fetchall()}

    def perms(self, key, restaurant=None):
        """What a role may do – in `restaurant` when the unit has its own setting for this (unit) role."""
        r = self.get(key)
        if not r:
            return set()
        if key == "admin":
            return set(ALL)
        if r["scope"] == "unit" and restaurant:
            o = self.unit_override(restaurant, key)
            if o is not None:
                return _clean(o, "unit")
        return _clean(r["perms"], r["scope"])

    def info(self, me):
        """The role of a user (dict with role, restaurant) -> dict(key, label, scope, all_outlets, perms, head_office)."""
        k = (me.get("role"), me.get("restaurant") or "")
        if k not in self._memo:
            r = self.get(k[0]) or dict(key=k[0], label=k[0] or "?", scope="unit", all_outlets=False, perms=set(), description="", builtin=False)
            self._memo[k] = dict(key=r["key"], label=r["label"], scope=r["scope"], all_outlets=bool(r["all_outlets"]),
                                 perms=self.perms(k[0], k[1]), head_office=r["scope"] == "head_office")
        return self._memo[k]

    def can(self, me, perm):
        return bool(me) and perm in self.info(me)["perms"]

    # ---------------------------------------------------------------- changing
    def _forget(self):
        self._memo.clear()

    def add(self, label, scope, all_outlets, perms, description, by):
        label = " ".join(str(label or "").split())
        if not label:
            raise ValueError("the role needs a name")
        if scope not in SCOPES:
            raise ValueError("choose head office or unit")
        key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or "role"
        if key in self.keys() or self.con.execute("SELECT 1 FROM roles WHERE LOWER(label)=?", (label.lower(),)).fetchone():
            raise ValueError(f"a role called '{label}' already exists")
        p = _clean(perms, scope) | {"view"}
        self.con.execute("INSERT INTO roles (role_key, label, scope, all_outlets, perms, description, builtin, created, created_by) VALUES (?,?,?,?,?,?,0,?,?)",
                         (key, label, scope, 1 if (all_outlets or scope == "head_office") else 0, _join(p), (description or "").strip(), _now(), by))
        self.con.commit(); self._forget()
        return key

    def update(self, key, label, all_outlets, perms, description, by):
        r = self.get(key)
        if not r:
            raise ValueError("role not found")
        if key == "admin":
            perms = ALL
        label = " ".join(str(label or r["label"]).split())
        p = _clean(perms, r["scope"]) | {"view"}
        allo = 1 if (all_outlets or r["scope"] == "head_office") else 0
        self.con.execute("UPDATE roles SET label=?, all_outlets=?, perms=?, description=?, changed=?, changed_by=? WHERE role_key=?",
                         (label, allo, _join(p), (description or "").strip(), _now(), by, key))
        self.con.commit(); self._forget()
        return p

    def delete(self, key):
        r = self.get(key)
        if not r:
            raise ValueError("role not found")
        if r["builtin"]:
            raise ValueError("a built-in role cannot be deleted (take its permissions away instead)")
        n = self.con.execute("SELECT COUNT(*) FROM users WHERE role=?", (key,)).fetchone()[0]
        if n:
            raise ValueError(f"{n} user(s) still have the role {r['label']} – give them another role first")
        self.con.execute("DELETE FROM unit_role_perms WHERE role_key=?", (key,))
        self.con.execute("DELETE FROM roles WHERE role_key=?", (key,))
        self.con.commit(); self._forget()

    def set_unit_perms(self, restaurant, key, perms, by, limit=None):
        """What a unit role may do in one unit. `limit`: the permissions of the person making the change (no one gives
        more than they have). perms None = back to the role's default."""
        r = self.get(key)
        if not r or r["scope"] != "unit":
            raise ValueError("only unit roles can be set per unit")
        p = None
        if perms is not None:                          # checked before anything is written
            p = _clean(perms, "unit") | {"view"}
            if limit is not None:
                cur = self.perms(key, restaurant)
                extra = p - set(limit) - cur
                if extra:
                    raise ValueError("you cannot give permissions you do not have yourself: " + ", ".join(sorted(extra)))
        self.con.execute("DELETE FROM unit_role_perms WHERE restaurant=? AND role_key=?", (restaurant, key))
        if p is not None:
            self.con.execute("INSERT INTO unit_role_perms (restaurant, role_key, perms, changed, changed_by) VALUES (?,?,?,?,?)",
                             (restaurant, key, _join(p), _now(), by))
        self.con.commit(); self._forget()

    def assignable(self, me, restaurant=None):
        """Roles `me` may give to a user (in `restaurant`): head office with Users – any role; a unit's user admin – the
        unit roles whose permissions there they hold themselves."""
        mine = self.info(me)
        out = []
        for r in self.list().itertuples():
            if mine["head_office"]:
                out.append(r.role_key)
            elif r.scope == "unit" and self.perms(r.role_key, me.get("restaurant")) <= mine["perms"]:
                out.append(r.role_key)
        return out
