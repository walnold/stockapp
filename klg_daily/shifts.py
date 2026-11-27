"""Shift management: departments, staff, shifts, reallocations, and variances shared out to the staff on shift.

* Departments (Bar, Kitchen, …) belong to a unit (restaurant); every outlet belongs to one department.
* Staff are the people who work the shifts (they need no login; one can be linked to an app user).
* A shift = one person, one outlet, one trading day, planned start–end (a shift may run past midnight: it stays on the
  trading day it started), a duty (Bartender, Cashier, Chef …) and a status:
      scheduled  – planned (counts as on shift unless marked otherwise)
      worked     – attendance recorded (actual clock-in / clock-out times may differ from the plan)
      absent     – the person did not come (carries no variance); usually with a replacement
      cancelled  – the shift was called off
  Nothing is deleted: every change keeps the old values in shift_log with who, when and why.
* Variances: an outlet's day variance (KES) covers the days since its previous count. It is shared among the people on
  shift at that outlet over those days, by hours (actual hours when recorded). Absent people carry nothing; their
  replacement does. This shows who was responsible – a pointer for follow-up, not a verdict."""
import datetime as dt, json
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (id INTEGER PRIMARY KEY AUTOINCREMENT, restaurant TEXT, name TEXT, active INTEGER DEFAULT 1, created TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS staff (id INTEGER PRIMARY KEY AUTOINCREMENT, restaurant TEXT, department_id INTEGER, first_name TEXT, second_name TEXT,
    payroll_no TEXT, duty TEXT, phone TEXT, username TEXT, active INTEGER DEFAULT 1, created TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS shift_types (id INTEGER PRIMARY KEY AUTOINCREMENT, restaurant TEXT, name TEXT, start_time TEXT, end_time TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS shifts (id INTEGER PRIMARY KEY AUTOINCREMENT, restaurant TEXT, bar_key TEXT, date TEXT, start_time TEXT, end_time TEXT,
    staff_id INTEGER, duty TEXT, status TEXT, actual_start TEXT, actual_end TEXT, replaces_id INTEGER, replaced_by_id INTEGER, reason TEXT,
    note TEXT, created TEXT, created_by TEXT, updated TEXT, updated_by TEXT);
CREATE TABLE IF NOT EXISTS shift_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, username TEXT, restaurant TEXT, shift_id INTEGER, bar_key TEXT,
    date TEXT, action TEXT, detail TEXT, before_data TEXT, after_data TEXT, reason TEXT);
"""

STATUSES = ("scheduled", "worked", "absent", "cancelled")
ON_SHIFT = ("scheduled", "worked")
DEFAULT_TYPES = [("Morning", "07:00", "15:00"), ("Evening", "15:00", "23:00"), ("Double", "10:00", "23:00")]
FIELDS = ["bar_key", "date", "start_time", "end_time", "staff_id", "duty", "status", "actual_start", "actual_end", "replaces_id", "replaced_by_id", "reason", "note"]


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hhmm(v, what="time"):
    """'7', '7:30', '0730', '19.30' -> '07:30'."""
    s = str(v or "").strip().replace(".", ":")
    if not s:
        raise ValueError(f"{what} is required")
    if ":" not in s:
        s = s.zfill(4) if len(s) > 2 else s + ":00"
        if ":" not in s:
            s = s[:-2] + ":" + s[-2:]
    h, m = s.split(":", 1)
    h, m = int(h), int(m or 0)
    if not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m):
        raise ValueError(f"{what} '{v}' is not a time (HH:MM)")
    return f"{h % 24:02d}:{m:02d}"


def interval(date, start, end):
    """(start datetime, end datetime) of a shift on trading day `date`; an end at or before the start is the next day."""
    d = dt.date.fromisoformat(str(date))
    a = dt.datetime.combine(d, dt.time.fromisoformat(start))
    b = dt.datetime.combine(d, dt.time.fromisoformat(end))
    if b <= a:
        b += dt.timedelta(days=1)
    return a, b


def hours(date, start, end):
    a, b = interval(date, start, end)
    return (b - a).total_seconds() / 3600


class Shifts:
    def __init__(self, con, org, migrate=True):
        self.con, self.org = con, org
        if migrate:
            con.executescript(SCHEMA)
            con.add_column("bars", "department_id INTEGER")

    # ---------------------------------------------------------------- departments
    def ensure_defaults(self, restaurant, by="setup"):
        """A unit's first visit: departments Bar and Kitchen, every outlet placed by its type, and three shift times."""
        if not restaurant:
            return
        if not self.con.execute("SELECT 1 FROM departments WHERE restaurant=?", (restaurant,)).fetchone():
            for n in ("Bar", "Kitchen"):
                self.con.execute("INSERT INTO departments (restaurant, name, active, created, created_by) VALUES (?,?,1,?,?)", (restaurant, n, _now(), by))
        deps = {n: i for i, n in self.con.execute("SELECT id, name FROM departments WHERE restaurant=?", (restaurant,)).fetchall()}
        for key, kind, dep in self.con.execute("SELECT bar_key, kind, department_id FROM bars WHERE restaurant=?", (restaurant,)).fetchall():
            if not dep:
                want = "Kitchen" if kind in ("Kitchen", "Event Kitchen") else "Bar"
                if want in deps:
                    self.con.execute("UPDATE bars SET department_id=? WHERE bar_key=?", (deps[want], key))
        if not self.con.execute("SELECT 1 FROM shift_types WHERE restaurant=?", (restaurant,)).fetchone():
            for n, a, b in DEFAULT_TYPES:
                self.con.execute("INSERT INTO shift_types (restaurant, name, start_time, end_time, active) VALUES (?,?,?,?,1)", (restaurant, n, a, b))
        self.con.commit()

    def departments(self, restaurant, active_only=True):
        q = "SELECT id, name, active, created, created_by FROM departments WHERE restaurant=?" + (" AND active=1" if active_only else "")
        return self.con.read_sql(q + " ORDER BY name", (restaurant,))

    def add_department(self, restaurant, name, by):
        name = str(name or "").strip()
        if not name:
            raise ValueError("department name is required")
        if self.con.execute("SELECT 1 FROM departments WHERE restaurant=? AND LOWER(name)=LOWER(?)", (restaurant, name)).fetchone():
            raise ValueError(f"{name} already exists")
        self.con.execute("INSERT INTO departments (restaurant, name, active, created, created_by) VALUES (?,?,1,?,?)", (restaurant, name, _now(), by))
        self.con.commit()

    def set_outlet_department(self, bar_key, dep_id):
        self.con.execute("UPDATE bars SET department_id=? WHERE bar_key=?", (int(dep_id) if dep_id else None, bar_key)); self.con.commit()

    def outlets(self, restaurant):
        return self.con.read_sql("SELECT b.bar_key, b.name, COALESCE(b.kind,'Standard') AS kind, b.department_id, d.name AS department "
                                 "FROM bars b LEFT JOIN departments d ON d.id=b.department_id WHERE b.restaurant=? AND b.active=1 ORDER BY b.name", (restaurant,))

    # ---------------------------------------------------------------- shift times
    def shift_types(self, restaurant):
        return self.con.read_sql("SELECT id, name, start_time, end_time FROM shift_types WHERE restaurant=? AND active=1 ORDER BY start_time", (restaurant,))

    def add_shift_type(self, restaurant, name, start, end):
        if not str(name or "").strip():
            raise ValueError("name is required")
        self.con.execute("INSERT INTO shift_types (restaurant, name, start_time, end_time, active) VALUES (?,?,?,?,1)",
                         (restaurant, name.strip(), hhmm(start, "start"), hhmm(end, "end")))
        self.con.commit()

    def remove_shift_type(self, tid, restaurant):
        self.con.execute("UPDATE shift_types SET active=0 WHERE id=? AND restaurant=?", (int(tid), restaurant)); self.con.commit()

    # ---------------------------------------------------------------- staff
    def staff(self, restaurant, active_only=False):
        q = ("SELECT s.id, s.first_name, s.second_name, s.payroll_no, s.duty, s.department_id, d.name AS department, s.phone, s.username, s.active, "
             "s.created, s.created_by FROM staff s LEFT JOIN departments d ON d.id=s.department_id WHERE s.restaurant=?")
        df = self.con.read_sql(q + (" AND s.active=1" if active_only else "") + " ORDER BY s.first_name, s.second_name", (restaurant,))
        df["name"] = (df.first_name.fillna("") + " " + df.second_name.fillna("")).str.strip()
        return df

    def save_staff(self, restaurant, rec, by, sid=None):
        first = str(rec.get("first_name") or "").strip()
        if not first:
            raise ValueError("first name is required")
        pay = str(rec.get("payroll_no") or "").strip() or None
        if pay:
            hit = self.con.execute("SELECT id FROM staff WHERE restaurant=? AND payroll_no=?", (restaurant, pay)).fetchone()
            if hit and (sid is None or int(hit[0]) != int(sid)):
                raise ValueError(f"payroll number {pay} is already used")
        vals = (first, str(rec.get("second_name") or "").strip(), pay, str(rec.get("duty") or "").strip(),
                int(rec["department_id"]) if rec.get("department_id") else None, str(rec.get("phone") or "").strip(),
                str(rec.get("username") or "").strip() or None, 0 if str(rec.get("active", "1")) in ("0", "N", "") else 1)
        if sid:
            old = self._staff_row(sid, restaurant)
            self.con.execute("UPDATE staff SET first_name=?, second_name=?, payroll_no=?, duty=?, department_id=?, phone=?, username=?, active=? "
                             "WHERE id=? AND restaurant=?", vals + (int(sid), restaurant))
            self.con.commit()
            return int(sid), old
        cur = self.con.execute("INSERT INTO staff (first_name, second_name, payroll_no, duty, department_id, phone, username, active, restaurant, created, created_by) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?)", vals + (restaurant, _now(), by))
        self.con.commit()
        return cur.lastrowid, None

    def _staff_row(self, sid, restaurant=None):
        q, p = "SELECT * FROM staff WHERE id=?", [int(sid)]
        if restaurant:
            q += " AND restaurant=?"; p.append(restaurant)
        df = self.con.read_sql(q, p)
        if df.empty:
            raise ValueError("this person is not on the staff list of the unit")
        return {k: (None if isinstance(v, float) and v != v else v) for k, v in df.iloc[0].to_dict().items()}

    def staff_name(self, sid):
        r = self.con.execute("SELECT first_name, second_name, payroll_no FROM staff WHERE id=?", (int(sid),)).fetchone() if sid else None
        return (f"{r[0]} {r[1] or ''}".strip() + (f" ({r[2]})" if r[2] else "")) if r else ""

    # ---------------------------------------------------------------- shifts
    def get(self, shid, restaurant=None):
        q, p = "SELECT * FROM shifts WHERE id=?", [int(shid)]
        if restaurant:
            q += " AND restaurant=?"; p.append(restaurant)
        df = self.con.read_sql(q, p)
        if df.empty:
            raise ValueError("shift not found")
        d = df.iloc[0].to_dict()
        return {k: (None if isinstance(v, float) and v != v else v) for k, v in d.items()}

    def _log(self, by, restaurant, shid, action, detail, before=None, after=None, reason="", bar_key="", date=""):
        js = lambda d: json.dumps({k: d.get(k) for k in FIELDS}, default=str) if d else None
        self.con.execute("INSERT INTO shift_log (ts, username, restaurant, shift_id, bar_key, date, action, detail, before_data, after_data, reason) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (_now(), by, restaurant, shid, bar_key, str(date), action, detail, js(before), js(after), reason or ""))

    def _clash(self, staff_id, date, start, end, skip=None):
        """Another shift of the same person that overlaps this one (absent / cancelled shifts do not count)."""
        a, b = interval(date, start, end)
        d = dt.date.fromisoformat(str(date))
        rows = self.con.read_sql("SELECT id, bar_key, date, start_time, end_time FROM shifts WHERE staff_id=? AND date BETWEEN ? AND ? "
                                 "AND status IN ('scheduled','worked')", (int(staff_id), str(d - dt.timedelta(days=1)), str(d + dt.timedelta(days=1))))
        for r in rows.itertuples():
            if skip and int(r.id) == int(skip):
                continue
            x, y = interval(r.date, r.start_time, r.end_time)
            if x < b and a < y:
                return f"{self.staff_name(staff_id)} is already on shift {r.date} {r.start_time}–{r.end_time} at {self.org.bar_name(r.bar_key)}"
        return None

    def _check(self, restaurant, bar_key, staff_id):
        if self.org.restaurant_of(bar_key) != restaurant:
            raise ValueError("choose an outlet of this unit")
        st = self._staff_row(staff_id, restaurant)
        if not st.get("active"):
            raise ValueError(f"{self.staff_name(staff_id)} is no longer active")

    def add(self, restaurant, by, bar_key, dates, start, end, staff_ids, duty="", note="", replaces_id=None):
        """One shift per person and date. Returns the new shift ids; nothing is saved when any of them clashes."""
        start, end = hhmm(start, "start"), hhmm(end, "end")
        if start == end:
            raise ValueError("start and end are the same")
        if not staff_ids:
            raise ValueError("choose who works the shift")
        if not dates:
            raise ValueError("choose the day(s)")
        plan = []
        for d in dates:
            for sid in staff_ids:
                self._check(restaurant, bar_key, sid)
                c = self._clash(sid, d, start, end)
                if c:
                    raise ValueError(c)
                plan.append((str(d), int(sid)))
        if len(set(plan)) != len(plan):
            raise ValueError("the same person was chosen twice")
        ids = []
        for d, sid in plan:
            rec = dict(bar_key=bar_key, date=d, start_time=start, end_time=end, staff_id=sid, duty=duty or self._staff_row(sid).get("duty") or "",
                       status="scheduled", replaces_id=replaces_id, note=note or "")
            cur = self.con.execute("INSERT INTO shifts (restaurant, bar_key, date, start_time, end_time, staff_id, duty, status, replaces_id, note, created, created_by) "
                                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (restaurant, bar_key, d, start, end, sid, rec["duty"], "scheduled", replaces_id, rec["note"], _now(), by))
            shid = cur.lastrowid; ids.append(shid)
            self._log(by, restaurant, shid, "ALLOCATED" if not replaces_id else "ALLOCATED AS REPLACEMENT",
                      f"{self.staff_name(sid)} – {self.org.bar_name(bar_key)} {d} {start}–{end}" + (f" ({rec['duty']})" if rec["duty"] else "") +
                      (f", replacing shift {replaces_id}" if replaces_id else ""), after=rec, bar_key=bar_key, date=d)
        self.con.commit()
        return ids

    def _need_reason(self, reason):
        if not str(reason or "").strip():
            raise ValueError("give the reason for the change – it is kept in the shift log")
        return str(reason).strip()

    def edit(self, restaurant, by, shid, reason, **chg):
        """Change outlet, date, times, person or duty of a shift (reason required)."""
        reason = self._need_reason(reason)
        old = self.get(shid, restaurant)
        if old["status"] in ("absent", "cancelled"):
            raise ValueError(f"this shift is {old['status']} – allocate a new one instead")
        new = dict(old)
        for k in ("bar_key", "date", "duty", "note"):
            if chg.get(k) is not None:
                new[k] = str(chg[k]).strip()
        if chg.get("start_time"):
            new["start_time"] = hhmm(chg["start_time"], "start")
        if chg.get("end_time"):
            new["end_time"] = hhmm(chg["end_time"], "end")
        if chg.get("staff_id"):
            new["staff_id"] = int(chg["staff_id"])
        self._check(restaurant, new["bar_key"], new["staff_id"])
        c = self._clash(new["staff_id"], new["date"], new["start_time"], new["end_time"], skip=shid)
        if c:
            raise ValueError(c)
        diff = [k for k in ("bar_key", "date", "start_time", "end_time", "staff_id", "duty", "note") if str(new.get(k) or "") != str(old.get(k) or "")]
        if not diff:
            raise ValueError("nothing was changed")
        self.con.execute("UPDATE shifts SET bar_key=?, date=?, start_time=?, end_time=?, staff_id=?, duty=?, note=?, updated=?, updated_by=? WHERE id=?",
                         (new["bar_key"], new["date"], new["start_time"], new["end_time"], new["staff_id"], new["duty"], new["note"], _now(), by, int(shid)))
        show = lambda k, v: self.staff_name(v) if k == "staff_id" else (self.org.bar_name(v) if k == "bar_key" else v)
        self._log(by, restaurant, shid, "CHANGED", "; ".join(f"{k}: {show(k, old.get(k))} → {show(k, new.get(k))}" for k in diff),
                  before=old, after=new, reason=reason, bar_key=new["bar_key"], date=new["date"])
        self.con.commit()
        return diff

    def absent(self, restaurant, by, shid, reason, replacement_id=None, start=None, end=None):
        """The person cannot make it: the shift is marked absent and, with a replacement, a new shift is allocated to
        the replacement (same outlet, day and times unless given) and the two are linked both ways."""
        reason = self._need_reason(reason)
        old = self.get(shid, restaurant)
        if old["status"] in ("absent", "cancelled"):
            raise ValueError(f"this shift is already {old['status']}")
        new_id = None
        if replacement_id:
            if int(replacement_id) == int(old["staff_id"]):
                raise ValueError("the replacement must be someone else")
            self.con.execute("UPDATE shifts SET status='absent', reason=?, updated=?, updated_by=? WHERE id=?", (reason, _now(), by, int(shid)))
            try:
                new_id = self.add(restaurant, by, old["bar_key"], [old["date"]], start or old["start_time"], end or old["end_time"],
                                  [int(replacement_id)], duty=old.get("duty") or "", note=f"covering for {self.staff_name(old['staff_id'])}: {reason}",
                                  replaces_id=int(shid))[0]
            except Exception:
                self.con.rollback()
                raise
            self.con.execute("UPDATE shifts SET replaced_by_id=? WHERE id=?", (new_id, int(shid)))
        else:
            self.con.execute("UPDATE shifts SET status='absent', reason=?, updated=?, updated_by=? WHERE id=?", (reason, _now(), by, int(shid)))
        after = dict(old, status="absent", reason=reason, replaced_by_id=new_id)
        self._log(by, restaurant, shid, "ABSENT – REALLOCATED" if new_id else "ABSENT",
                  f"{self.staff_name(old['staff_id'])} did not work {self.org.bar_name(old['bar_key'])} {old['date']} {old['start_time']}–{old['end_time']}" +
                  (f"; reallocated to {self.staff_name(replacement_id)} (shift {new_id})" if new_id else "; no replacement"),
                  before=old, after=after, reason=reason, bar_key=old["bar_key"], date=old["date"])
        self.con.commit()
        return new_id

    def cancel(self, restaurant, by, shid, reason):
        reason = self._need_reason(reason)
        old = self.get(shid, restaurant)
        if old["status"] == "cancelled":
            raise ValueError("already cancelled")
        self.con.execute("UPDATE shifts SET status='cancelled', reason=?, updated=?, updated_by=? WHERE id=?", (reason, _now(), by, int(shid)))
        self._log(by, restaurant, shid, "CANCELLED", f"{self.staff_name(old['staff_id'])} – {self.org.bar_name(old['bar_key'])} {old['date']} {old['start_time']}–{old['end_time']}",
                  before=old, after=dict(old, status="cancelled", reason=reason), reason=reason, bar_key=old["bar_key"], date=old["date"])
        self.con.commit()

    def attendance(self, restaurant, by, shid, actual_start, actual_end, reason=""):
        """Records the times the person really worked (status 'worked')."""
        old = self.get(shid, restaurant)
        if old["status"] in ("absent", "cancelled"):
            raise ValueError(f"this shift is {old['status']}")
        a, b = hhmm(actual_start, "clock-in"), hhmm(actual_end, "clock-out")
        self.con.execute("UPDATE shifts SET status='worked', actual_start=?, actual_end=?, updated=?, updated_by=? WHERE id=?", (a, b, _now(), by, int(shid)))
        self._log(by, restaurant, shid, "ATTENDANCE", f"{self.staff_name(old['staff_id'])} worked {a}–{b} (planned {old['start_time']}–{old['end_time']})",
                  before=old, after=dict(old, status="worked", actual_start=a, actual_end=b), reason=reason, bar_key=old["bar_key"], date=old["date"])
        self.con.commit()

    def list(self, restaurant, start, end, bar_keys=None, include_off=True):
        q = ("SELECT h.*, s.first_name, s.second_name, s.payroll_no, b.name AS outlet, d.name AS department FROM shifts h "
             "LEFT JOIN staff s ON s.id=h.staff_id LEFT JOIN bars b ON b.bar_key=h.bar_key LEFT JOIN departments d ON d.id=b.department_id "
             "WHERE h.restaurant=? AND h.date BETWEEN ? AND ?")
        p = [restaurant, str(start), str(end)]
        if bar_keys is not None:
            if not len(bar_keys):
                return pd.DataFrame()
            q += f" AND h.bar_key IN ({','.join('?' * len(bar_keys))})"; p += list(bar_keys)
        if not include_off:
            q += " AND h.status IN ('scheduled','worked')"
        df = self.con.read_sql(q + " ORDER BY h.date, h.start_time, b.name", p)
        if df.empty:
            return df
        df["name"] = (df.first_name.fillna("") + " " + df.second_name.fillna("")).str.strip()
        df["hours"] = [self.worked_hours(r) for r in df.to_dict("records")]
        return df

    @staticmethod
    def worked_hours(r):
        if r.get("status") not in ON_SHIFT:
            return 0.0
        a, b = (r.get("actual_start"), r.get("actual_end")) if r.get("actual_start") and r.get("actual_end") and r.get("actual_start") == r.get("actual_start") \
            else (r["start_time"], r["end_time"])
        return hours(r["date"], a, b)

    def log(self, restaurant, start=None, end=None, shift_id=None):
        q, p = "SELECT ts, username, action, shift_id, bar_key, date, detail, reason, before_data, after_data FROM shift_log WHERE restaurant=?", [restaurant]
        if shift_id:
            q += " AND shift_id=?"; p.append(int(shift_id))
        if start:
            q += " AND ts >= ?"; p.append(str(start))
        if end:
            q += " AND ts < ?"; p.append(str(end + dt.timedelta(days=1)) if isinstance(end, dt.date) else str(end))
        return self.con.read_sql(q + " ORDER BY ts DESC, id DESC", p)


# ------------------------------------------------------------------ variances and the people on shift
def variance_by_staff(sh, restaurant, daily, outlets, start, end):
    """daily: one row per outlet (bar_key) and counted day with the day variance in KES (day_kes).
    Each counted day's variance covers the days after the previous count up to that day; it is shared among the people
    on shift at that outlet on those days, by hours. Returns (per_person, per_count) DataFrames."""
    if daily is None or daily.empty:
        return pd.DataFrame(), pd.DataFrame()
    shifts = sh.list(restaurant, start - dt.timedelta(days=31), end, include_off=False)
    per_count, shares = [], []
    for key, g in daily.sort_values("date").groupby("bar_key"):
        prev = None
        for r in g.itertuples():
            d = pd.Timestamp(r.date).date()
            first = (prev + dt.timedelta(days=1)) if prev else d.replace(day=1)
            prev = d
            if d < start or d > end:
                continue
            on = shifts[(shifts.bar_key == key) & (pd.to_datetime(shifts.date).dt.date >= first) & (pd.to_datetime(shifts.date).dt.date <= d)] if len(shifts) else shifts
            tot = float(on.hours.sum()) if len(on) else 0.0
            people = on.groupby(["staff_id", "name"], as_index=False).agg(hours=("hours", "sum"), shifts=("id", "count")) if len(on) else pd.DataFrame()
            per_count.append({"Outlet": outlets.get(key, key), "Counted day": d, "Covers": f"{first:%d %b} – {d:%d %b}" if first != d else f"{d:%d %b}",
                              "Day variance (KES)": round(float(r.day_kes), 0), "Hours on shift": round(tot, 1),
                              "On shift": ", ".join(f"{p.name} ({p.hours:g} h)" for p in people.itertuples()) if len(people) else "NOBODY ON THE ROTA"})
            for p in people.itertuples() if len(people) else []:
                share = float(r.day_kes) * p.hours / tot if tot else 0.0
                shares.append(dict(staff_id=p.staff_id, name=p.name, outlet=outlets.get(key, key), hours=p.hours, shifts=p.shifts, share=share))
    pc = pd.DataFrame(per_count)
    if not shares:
        return pd.DataFrame(), pc
    s = pd.DataFrame(shares)
    pp = s.groupby(["staff_id", "name"], as_index=False).agg(outlets=("outlet", lambda x: ", ".join(sorted(set(x)))), shifts=("shifts", "sum"),
                                                             hours=("hours", "sum"), net=("share", "sum"),
                                                             shortages=("share", lambda x: x[x < 0].sum()), overs=("share", lambda x: x[x > 0].sum()))
    pp["per_hour"] = pp.net / pp.hours.where(pp.hours > 0)
    pp = pp.sort_values("net")
    pp.columns = ["staff_id", "Name", "Outlets", "Shifts", "Hours", "Net share (KES)", "Shortages share (KES)", "Overs share (KES)", "Net per hour (KES)"]
    for c in pp.columns[5:]:
        pp[c] = pp[c].round(0)
    pp["Hours"] = pp["Hours"].round(1)
    return pp.drop(columns="staff_id"), pc
