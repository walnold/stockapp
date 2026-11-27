"""Data store: every upload is kept by bar and date; nothing is lost when the next day is loaded.
MariaDB / MySQL when DATABASE_URL is set, otherwise the SQLite file data/stock.db (see db.py)."""
import datetime as dt, hashlib, json
import pandas as pd
from . import db
from .auth import Users
from .org import Org

SCHEMA = """
CREATE TABLE IF NOT EXISTS counts (bar TEXT, date TEXT, kind TEXT, code INTEGER, qty REAL, article TEXT, source TEXT, loaded_at TEXT);
CREATE TABLE IF NOT EXISTS mc_lines (bar TEXT, date TEXT, type TEXT, doc TEXT, counterparty TEXT, mc_code INTEGER, code INTEGER, article TEXT, qty REAL, loaded_at TEXT);
CREATE TABLE IF NOT EXISTS mc_changes (bar TEXT, logged_at TEXT, change TEXT, date TEXT, type TEXT, doc TEXT, mc_code INTEGER, article TEXT, old_qty REAL, new_qty REAL);
CREATE TABLE IF NOT EXISTS pos_mtd (bar TEXT, asof TEXT, item TEXT, line_type TEXT, over TEXT, sub TEXT, qty REAL, amount REAL, source TEXT, loaded_at TEXT);
CREATE TABLE IF NOT EXISTS notes (bar TEXT, date TEXT, code INTEGER, text TEXT, author TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS uploads (bar TEXT, kind TEXT, date TEXT, file TEXT, lines INTEGER, info TEXT, loaded_at TEXT);
CREATE TABLE IF NOT EXISTS audit (ts TEXT, username TEXT, action TEXT, bar TEXT, date TEXT, detail TEXT, file TEXT, file_sha256 TEXT, lines INTEGER, replaced INTEGER);
CREATE TABLE IF NOT EXISTS history (ts TEXT, username TEXT, action TEXT, tbl TEXT, bar TEXT, date TEXT, rows INTEGER, data TEXT);
CREATE TABLE IF NOT EXISTS mc_file_checks (bar TEXT, loaded_at TEXT, username TEXT, file TEXT, row INTEGER, date TEXT, type TEXT, doc TEXT, article TEXT, qty REAL, issue TEXT, action TEXT);
"""

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    return h.hexdigest()

def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

SCANS_SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (id INTEGER PRIMARY KEY AUTOINCREMENT, bar TEXT, date TEXT, kind TEXT, file_name TEXT,
    local_path TEXT, sha256 TEXT, pages INTEGER, dataset_path TEXT, source TEXT, saved_at TEXT, username TEXT,
    active INTEGER DEFAULT 1, cloud_status TEXT, cloud_url TEXT, cloud_public_id TEXT, cloud_error TEXT, cloud_at TEXT);
"""

class Store:
    _ready = set()                      # databases already created / upgraded / repaired in this process

    def __init__(self, path=None):
        """path: a DATABASE_URL (mysql://…, mariadb://…, sqlite:///…), a SQLite file, or None for the configured database."""
        self.url = path or db.default_url()
        self.con = db.connect(self.url)
        first = self.url not in Store._ready          # once per process: the web app opens the database on every request
        if first:
            self.con.executescript(SCHEMA)
        self.users = Users(self.con, migrate=first)
        from .roles import Roles
        self.roles = Roles(self.con, migrate=first)
        self.user = "system"            # set to the logged-in user by the app / command line
        if first:
            self.con.add_column("uploads", "username TEXT")
            self.con.add_column("notes", "edited TEXT")
        self.org = Org(self.con, migrate=first, roles=self.roles)
        from .shifts import Shifts
        self.shifts = Shifts(self.con, self.org, migrate=first)
        if first:
            self.con.add_column("pos_mtd", "basis TEXT DEFAULT 'MTD'")   # older databases: every report so far was month to date
            self.con.executescript(SCANS_SCHEMA)
            self.repair_mc_dates()
            Store._ready.add(self.url)

    # ---- scanned count sheets (kept files, Cloudinary copy); the ACTIVE scan is the one behind the stored count
    def add_scan(self, bar, date, kind, file_name, local_path, file_sha, pages, dataset_path="", source="OCR"):
        self.con.execute("UPDATE scans SET active=0 WHERE bar=? AND date=? AND kind=?", (bar, str(date), kind))
        cur = self.con.execute("INSERT INTO scans (bar, date, kind, file_name, local_path, sha256, pages, dataset_path, source, saved_at, username, active, cloud_status) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,'pending')",
                               (bar, str(date), kind, file_name, local_path, file_sha, int(pages or 0), dataset_path, source, now(), self.user))
        self.con.commit()
        return cur.lastrowid

    def deactivate_scans(self, bar, date, kind):
        n = self.con.execute("UPDATE scans SET active=0 WHERE bar=? AND date=? AND kind=? AND active=1", (bar, str(date), kind)).rowcount
        self.con.commit()
        return n

    def set_scan_cloud(self, sid, status, url="", public_id="", error=""):
        self.con.execute("UPDATE scans SET cloud_status=?, cloud_url=?, cloud_public_id=?, cloud_error=?, cloud_at=? WHERE id=?",
                         (status, url, public_id, (error or "")[:500], now(), sid))
        self.con.commit()

    def scans(self, bar, date=None, month=None):
        q, p = "SELECT * FROM scans WHERE bar=?", [bar]
        if date:
            q += " AND date=?"; p.append(str(date))
        if month:
            q += " AND date LIKE ?"; p.append(f"{month}%")
        return self.q(q + " ORDER BY date DESC, active DESC, saved_at DESC", *p)

    def repair_mc_dates(self):
        """MC lines saved with day and month swapped (Excel turned 03-10-2026 into 10 March) are put back on their real date.
        The real month comes from the document number (TM2610-… / VBR2610-… = October 2026). Runs at every start; does nothing
        once the data is clean. The lines are copied to the history before they are changed."""
        import re
        df = self.con.read_sql("SELECT rowid AS rid, mc_lines.* FROM mc_lines")
        if df.empty:
            return 0
        def fix(r):
            m = re.match(r"^\s*[A-Za-z]{1,4}(\d{2})(\d{2})-", str(r.doc))
            if not m:
                return None
            y, mo = 2000 + int(m.group(1)), int(m.group(2))
            d = pd.Timestamp(r.date)
            if (d.year, d.month) == (y, mo) or d.day > 12 or not 1 <= mo <= 12:
                return None
            try:
                sw = pd.Timestamp(year=d.year, month=d.day, day=d.month)
            except ValueError:
                return None
            return str(sw.date()) if (sw.year, sw.month) == (y, mo) else None
        df["fixed"] = [fix(r) for r in df.itertuples()]
        bad = df[df.fixed.notna()]
        if bad.empty:
            return 0
        keep = df[df.fixed.isna()]
        have = set(zip(keep.bar, keep.date, keep.type, keep.doc, keep.mc_code, keep.qty.round(6)))
        moved = dropped = 0
        for bar, g in bad.groupby("bar"):
            self.con.execute("INSERT INTO history (ts, username, action, tbl, bar, date, rows, data) VALUES (?,?,?,?,?,?,?,?)", (now(), "system", "MC DATES REPAIRED (day/month swapped) – lines before repair",
                             "mc_lines", bar, "", len(g), g.drop(columns=["rid", "fixed"]).to_json(orient="records")))
            mv = dr = 0
            for r in g.itertuples():
                if (bar, r.fixed, r.type, r.doc, r.mc_code, round(r.qty, 6)) in have:      # the correct line is already there: drop the copy
                    self.con.execute("DELETE FROM mc_lines WHERE rowid=?", (int(r.rid),)); dr += 1
                else:
                    self.con.execute("UPDATE mc_lines SET date=? WHERE rowid=?", (r.fixed, int(r.rid))); mv += 1
            moved += mv; dropped += dr
            self.audit("MC DATES REPAIRED", bar, f"{g.fixed.min()}..{g.fixed.max()}",
                       f"{len(g)} MC lines were saved with day and month swapped (e.g. {g.date.iloc[0]} is really {g.fixed.iloc[0]}): "
                       f"{mv} moved to the real date" + (f", {dr} duplicates removed" if dr else "") + ". Old lines kept in the history.", lines=len(g))
        self.con.commit()
        return moved + dropped

    def log(self, bar, kind, date, file, lines, info=""):
        self.con.execute("INSERT INTO uploads (bar, kind, date, file, lines, info, loaded_at, username) VALUES (?,?,?,?,?,?,?,?)",
                         (bar, kind, str(date), str(file), int(lines), info, now(), self.user))
        self.con.commit()

    # ---- audit trail and history (nothing is deleted without a copy being kept)
    def audit(self, action, bar="", date="", detail="", file="", file_sha="", lines=0, replaced=0):
        rest = self.org.restaurant_of(bar) if bar else getattr(self, "restaurant", "")
        self.con.execute("INSERT INTO audit (ts, username, action, bar, date, detail, file, file_sha256, lines, replaced, restaurant) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (now(), self.user, action, bar, str(date or ""), detail, str(file or ""), file_sha or "", int(lines or 0), int(replaced or 0), rest or ""))
        self.con.commit()

    def _archive(self, action, tbl, where, params, bar="", date=""):
        df = self.con.read_sql(f"SELECT * FROM {tbl} WHERE {where}", params)
        if len(df):
            self.con.execute("INSERT INTO history (ts, username, action, tbl, bar, date, rows, data) VALUES (?,?,?,?,?,?,?,?)",
                             (now(), self.user, action, tbl, bar, str(date or ""), len(df), df.to_json(orient="records", date_format="iso")))
        return len(df)

    # counts: a re-upload of the same bar/date/kind replaces it; returns how many lines were replaced
    def save_count(self, bar, date, kind, df, source):
        old = self._archive("REPLACED by re-upload", "counts", "bar=? AND date=? AND kind=?", (bar, str(date), kind), bar, date)
        self.con.execute("DELETE FROM counts WHERE bar=? AND date=? AND kind=?", (bar, str(date), kind))
        self.con.executemany("INSERT INTO counts (bar, date, kind, code, qty, article, source, loaded_at) VALUES (?,?,?,?,?,?,?,?)",
                             [(bar, str(date), kind, int(r.code), float(r.qty), r.article, str(source), now()) for r in df.itertuples()])
        self.con.commit()
        return old

    # MC month to date: lines for the dates covered by the file replace what was there; differences are logged
    def save_mc(self, bar, lines, source):
        if lines.empty:
            return 0
        # replace window: per calendar month in the file, from its first to its last date
        # (a stray line from another month must never wipe the months in between)
        wins = [(g["date"].min().date(), g["date"].max().date()) for _, g in lines.groupby(lines["date"].dt.to_period("M"))]
        where = " OR ".join(["(date BETWEEN ? AND ?)"] * len(wins))
        prm = [str(x) for w in wins for x in w]
        old = self.con.read_sql(f"SELECT * FROM mc_lines WHERE bar=? AND ({where})", [bar] + prm)
        prev_max = self.con.execute("SELECT MAX(date) FROM mc_lines WHERE bar=?", (bar,)).fetchone()[0]
        key = lambda df: (df["type"] + "|" + df["doc"] + "|" + df["mc_code"].astype(str) + "|" + df["date"].astype(str).str[:10])
        new = lines.copy(); new["k"] = key(new); new["occ"] = new.groupby("k").cumcount(); new["k"] += "|" + new["occ"].astype(str)
        changes = 0
        # An OLDER export (it ends before the last MC date already loaded for that month) must not remove lines:
        # a newer export can hold documents posted late and back-dated into these dates, which the older file
        # never had. Lines missing from an older file are kept; only changed quantities and new lines are taken.
        older = False
        for a, b in wins:
            mx = self.con.execute("SELECT MAX(date) FROM mc_lines WHERE bar=? AND date BETWEEN ? AND ?",
                                  (bar, str(a.replace(day=1)), str((pd.Timestamp(a) + pd.offsets.MonthEnd(0)).date()))).fetchone()[0]
            if mx and str(b) < mx:
                older = True
        self.last_mc_older = older
        keep = []
        if not old.empty:
            old["k"] = key(old); old["occ"] = old.groupby("k").cumcount(); old["k"] += "|" + old["occ"].astype(str)
            o, n = old.set_index("k"), new.set_index("k")
            for k in o.index.difference(n.index):
                r = o.loc[k]
                if older:
                    keep.append(r); continue
                changes += 1
                self.con.execute("INSERT INTO mc_changes (bar, logged_at, change, date, type, doc, mc_code, article, old_qty, new_qty) VALUES (?,?,?,?,?,?,?,?,?,?)", (bar, now(), "LINE REMOVED", r["date"], r["type"], r["doc"], int(r["mc_code"]), r["article"], float(r["qty"]), None))
            for k in o.index.intersection(n.index):
                if abs(float(o.loc[k, "qty"]) - float(n.loc[k, "qty"])) > 1e-6:
                    r = n.loc[k]; changes += 1
                    self.con.execute("INSERT INTO mc_changes (bar, logged_at, change, date, type, doc, mc_code, article, old_qty, new_qty) VALUES (?,?,?,?,?,?,?,?,?,?)", (bar, now(), "QTY CHANGED", str(r["date"])[:10], r["type"], r["doc"], int(r["mc_code"]), r["article"], float(o.loc[k, "qty"]), float(r["qty"])))
            for k in n.index.difference(o.index):
                r = n.loc[k]
                if prev_max and str(r["date"])[:10] <= prev_max:
                    changes += 1
                    self.con.execute("INSERT INTO mc_changes (bar, logged_at, change, date, type, doc, mc_code, article, old_qty, new_qty) VALUES (?,?,?,?,?,?,?,?,?,?)", (bar, now(), "BACK-DATED", str(r["date"])[:10], r["type"], r["doc"], int(r["mc_code"]), r["article"], None, float(r["qty"])))
        span = "; ".join(f"{a}..{b}" for a, b in wins)
        self._archive("REPLACED by MC re-upload", "mc_lines", f"bar=? AND ({where})", tuple([bar] + prm), bar, span)
        self.con.execute(f"DELETE FROM mc_lines WHERE bar=? AND ({where})", [bar] + prm)
        self.con.executemany("INSERT INTO mc_lines (bar, date, type, doc, counterparty, mc_code, code, article, qty, loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(bar, str(r.date.date()), r.type, r.doc, r.counterparty, int(r.mc_code), int(r.code), r.article, float(r.qty), now()) for r in lines.itertuples()])
        if keep:                                   # lines from the newer export that this older file does not have
            self.con.executemany("INSERT INTO mc_lines (bar, date, type, doc, counterparty, mc_code, code, article, qty, loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(bar, str(r["date"])[:10], r["type"], r["doc"], r["counterparty"], int(r["mc_code"]), int(r["code"]), r["article"], float(r["qty"]), r["loaded_at"]) for r in keep])
        self.last_mc_kept = len(keep)
        self.con.commit()
        return changes

    def save_mc_checks(self, bar, file, issues):
        """What the MC reader corrected or could not use, kept per upload so it can be reviewed later."""
        if issues is None or issues.empty:
            return 0
        at = now()
        self.con.executemany("INSERT INTO mc_file_checks (bar, loaded_at, username, file, row, date, type, doc, article, qty, issue, action) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [(bar, at, self.user, file, None if pd.isna(r.row) else int(r.row), str(r.date), str(r.type), str(r.doc), str(r.article),
              None if r.qty is None or pd.isna(r.qty) else float(r.qty), r.issue, r.action) for r in issues.itertuples()])
        self.con.commit()
        return len(issues)

    def mc_checks(self, bar, latest_only=True):
        q = self.q("SELECT * FROM mc_file_checks WHERE bar=? ORDER BY loaded_at, row", bar)
        if latest_only and not q.empty:
            q = q[q.loaded_at == q.loaded_at.max()]
        return q

    def save_pos(self, bar, asof, lines, source, basis="MTD"):
        """basis MTD = month to date as at end of `asof`; DAY = that day's sales only. Re-upload replaces the day."""
        old = self._archive("REPLACED by re-upload", "pos_mtd", "bar=? AND asof=?", (bar, str(asof)), bar, asof)
        self.con.execute("DELETE FROM pos_mtd WHERE bar=? AND asof=?", (bar, str(asof)))
        self.con.executemany("INSERT INTO pos_mtd (bar, asof, item, line_type, over, sub, qty, amount, source, loaded_at, basis) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(bar, str(asof), r.item, r.line_type, r.over, r.sub, float(r.qty), float(r.amount), str(source), now(), basis) for r in lines.itertuples()])
        self.con.commit()
        return old

    # ---- what is loaded for a day, and clearing it
    def loaded(self, bar, date):
        d = str(date)
        rows = []
        for kind, n, src, at in self.con.execute("SELECT kind, COUNT(*), MAX(source), MAX(loaded_at) FROM counts WHERE bar=? AND date=? GROUP BY kind", (bar, d)):
            rows.append(("Count – " + kind, n, src, at))
        for n, src, at, basis in self.con.execute("SELECT COUNT(*), MAX(source), MAX(loaded_at), MAX(basis) FROM pos_mtd WHERE bar=? AND asof=?", (bar, d)):
            if n:
                rows.append((f"POS sales ({'month to date' if basis != 'DAY' else 'day only'})", n, src, at))
        for n, at in self.con.execute("SELECT COUNT(*), MAX(loaded_at) FROM mc_lines WHERE bar=? AND date=?", (bar, d)):
            if n:
                rows.append(("MC lines dated this day", n, "", at))
        for n, in self.con.execute("SELECT COUNT(*) FROM notes WHERE bar=? AND date=?", (bar, d)):
            if n:
                rows.append(("Notes", n, "", ""))
        return pd.DataFrame(rows, columns=["What", "Lines", "File", "Loaded at"])

    def clear(self, bar, date, what):
        """what: 'Count – Daily' / 'Count – Opening' / 'Count – Spot' / 'POS' / 'MC' / 'Notes'. Returns lines removed."""
        d = str(date)
        spec = {"POS": ("pos_mtd", "bar=? AND asof=?", (bar, d)), "MC": ("mc_lines", "bar=? AND date=?", (bar, d)),
                "Notes": ("notes", "bar=? AND date=?", (bar, d))}
        if what.startswith("Count"):
            spec[what] = ("counts", "bar=? AND date=? AND kind=?", (bar, d, what.split("–")[-1].strip()))
        if what in spec:
            self._archive("CLEARED", *spec[what], bar=bar, date=d)
        if what.startswith("Count"):
            kind = what.split("–")[-1].strip()
            n = self.con.execute("DELETE FROM counts WHERE bar=? AND date=? AND kind=?", (bar, d, kind)).rowcount
        elif what == "POS":
            n = self.con.execute("DELETE FROM pos_mtd WHERE bar=? AND asof=?", (bar, d)).rowcount
        elif what == "MC":
            n = self.con.execute("DELETE FROM mc_lines WHERE bar=? AND date=?", (bar, d)).rowcount
        elif what == "Notes":
            n = self.con.execute("DELETE FROM notes WHERE bar=? AND date=?", (bar, d)).rowcount
        else:
            raise ValueError(what)
        self.con.commit()
        self.log(bar, "CLEAR " + what, date, "", n, "cleared by user")
        self.audit("CLEAR", bar, date, what, lines=n)
        return n

    def last_daily_count_before(self, bar, date):
        r = self.con.execute("SELECT MAX(date) FROM counts WHERE bar=? AND kind='Daily' AND date < ?", (bar, str(date))).fetchone()[0]
        return r

    def carry_forward_opening(self, bar, month_start):
        """Copy the last Daily count before the 1st as the new month's Opening count (dated the 1st)."""
        last = self.last_daily_count_before(bar, month_start)
        if not last:
            return None, 0
        df = self.con.read_sql("SELECT code, qty, article FROM counts WHERE bar=? AND kind='Daily' AND date=?", (bar, last))
        self.save_count(bar, month_start, "Opening", df, f"carried forward from the {last} closing count")
        self.log(bar, "COUNT Opening", month_start, f"carry forward {last}", len(df), "closing count of the previous month used as opening")
        self.audit("NEW MONTH OPENING", bar, month_start, f"opening = closing count of {last}", lines=len(df))
        return last, len(df)

    def pos_check(self, bar, asof, lines, basis):
        """Warnings for a POS upload: month-to-date totals must not go down from the previous report in the same month."""
        if basis != "MTD":
            return []
        d = pd.Timestamp(asof)
        prev = self.con.execute("SELECT MAX(asof) FROM pos_mtd WHERE bar=? AND asof < ? AND asof >= ?", (bar, str(asof), str(d.replace(day=1).date()))).fetchone()[0]
        if not prev:
            return [] if d.day == 1 else [f"No earlier sales report this month – all sales from the 1st to {d:%d %b} will be booked on {d:%d %b}."]
        p = self.con.read_sql("SELECT item, line_type, SUM(qty) qty, SUM(amount) amount FROM pos_mtd WHERE bar=? AND asof=? GROUP BY item, line_type", (bar, prev))
        warn = []
        new_amt, old_amt = lines["amount"].sum(), p["amount"].sum()
        if new_amt + 1 < old_amt:
            warn.append(f"Total sales KES {new_amt:,.0f} are lower than the {prev} report (KES {old_amt:,.0f}). This looks like a single-day report or the wrong date – choose 'Day only' or check the date.")
        m = lines.groupby(["item", "line_type"], as_index=False)[["qty"]].sum().merge(p, on=["item", "line_type"], how="right", suffixes=("", "_prev")).fillna(0)
        down = m[m["qty"] + 1e-9 < m["qty_prev"]]
        if len(down):
            warn.append(f"{len(down)} items have a lower month-to-date quantity than on {prev} (e.g. " + ", ".join(down["item"].head(5)) + ") – voids, or a report for a shorter period.")
        nxt = self.con.execute("SELECT MIN(asof) FROM pos_mtd WHERE bar=? AND asof > ? AND basis='MTD'", (bar, str(asof))).fetchone()[0]
        if nxt and pd.Timestamp(nxt).month == d.month:
            later = self.con.execute("SELECT SUM(amount) FROM pos_mtd WHERE bar=? AND asof=?", (bar, nxt)).fetchone()[0] or 0
            if new_amt > later + 1:
                warn.append(f"Total sales KES {new_amt:,.0f} are higher than the later {nxt} report (KES {later:,.0f}) – check the date of this report.")
        if (d - pd.Timestamp(prev)).days > 1:
            warn.append(f"No sales report for the day(s) between {prev} and {d:%Y-%m-%d}: those days' sales will be booked on {d:%d %b}.")
        return warn

    def add_note(self, bar, date, text, code=None, author=""):
        self.con.execute("INSERT INTO notes (bar, date, code, text, author, created) VALUES (?,?,?,?,?,?)", (bar, str(date), code, text, author or self.user, now()))
        self.con.commit()
        self.audit("NOTE ADDED", bar, date, (f"[{code}] " if code else "") + text[:300])

    def edit_note(self, rowid, text):
        r = self.con.execute("SELECT bar, date, text FROM notes WHERE rowid=?", (rowid,)).fetchone()
        self._archive("NOTE EDITED", "notes", "rowid=?", (rowid,), r[0], r[1])
        self.con.execute("UPDATE notes SET text=?, edited=? WHERE rowid=?", (text, f"{now()} by {self.user}", rowid)); self.con.commit()
        self.audit("NOTE EDITED", r[0], r[1], f"was: {r[2][:150]} | now: {text[:150]}")

    def delete_note(self, rowid):
        r = self.con.execute("SELECT bar, date, text FROM notes WHERE rowid=?", (rowid,)).fetchone()
        self._archive("NOTE DELETED", "notes", "rowid=?", (rowid,), r[0], r[1])
        self.con.execute("DELETE FROM notes WHERE rowid=?", (rowid,)); self.con.commit()
        self.audit("NOTE DELETED", r[0], r[1], r[2][:300])

    def q(self, sql, *params):
        return self.con.read_sql(sql, params)
