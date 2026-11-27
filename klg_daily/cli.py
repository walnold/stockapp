"""Command line:  python -m klg_daily <command> ...

  daily   --bar Garden --date 2026-10-05 [--count FILE] [--count-kind Daily] [--mc FILE] [--pos FILE]   load + report (one step)
  opening --bar Garden --date 2026-10-01 --count FILE [--column open]                                     month opening count
  count   --bar Garden --date 2026-10-05 --count FILE [--kind Daily|Spot] [--column close|open]
  mc      --bar Garden --mc FILE                         month-to-date MC movement export
  pos     --bar Garden --date 2026-10-05 --pos FILE      month-to-date POS report as at end of that day
  report  --bar Garden --date 2026-10-05                 writes reports/<bar>_<date>.xlsx and prints the notes
  note    --bar Garden --date 2026-10-05 [--article 2150027] --text "..." [--author DG]
  status  --bar Garden --date 2026-10-05                 what is loaded for that day
  clear   --bar Garden --date 2026-10-05 --what "Count – Daily" | "Count – Opening" | "Count – Spot" | POS | MC | Notes
  newmonth --bar Garden --date 2026-11-01                opening of the month = last daily count of the previous month
  (pos also takes --basis MTD|DAY; MTD = month to date as at end of the day, DAY = that day's sales only)
  ocr     --bar Garden --date 2026-10-05 --scan sheet.pdf [--kind Daily] [--save]   read a handwritten count sheet with AI;
          writes reports/<bar>_<date>_ocr.xlsx for review; --save also saves it as the count (review in the app is better)
  trend   --bar Garden --date 2026-12-31 --from 2026-10-01      month-by-month variance over several months
  audit   [--bar Garden] [--from 2026-10-01]                    who did what and when
  adduser --new-user wkamau --first Wanjiru --second Kamau --payroll P0123 --email w@x.co.ke --role controller
          (admin; the very first user created becomes admin; --name "W Kamau" still works instead of --first/--second)
  (to add users on the server without logging in, use:  python manage.py user add …)
  passwd  --new-user wkamau                                      set a password (admin, or your own)

Every command needs --user (password from the STOCK_PASSWORD environment variable or asked for).
"""
import argparse, datetime as dt, getpass, os, sys
import pandas as pd
from .masters import Masters, norm
from .store import Store, sha256
from .auth import can, ROLES
from . import loaders, engine, notes as notes_mod, report

from .settings import HERE, DATA, REPORTS      # STOCK_DATA_DIR / STOCK_REPORTS_DIR (data outside the app on a server)

def masters_path(restaurant=None):
    """data/masters_<CODE>.xlsx if the restaurant has its own master data, otherwise the shared data/masters.xlsx"""
    own = os.path.join(DATA, f"masters_{restaurant}.xlsx") if restaurant else None
    return own if own and os.path.exists(own) else os.path.join(DATA, "masters.xlsx")

class MastersMissing(FileNotFoundError):
    pass

_MASTERS = {}
def masters_for(restaurant=None):
    p = masters_path(restaurant)
    try:
        st_ = os.stat(p)
    except FileNotFoundError:
        raise MastersMissing(f"The master data file is missing: {p}. Copy masters.xlsx into the data folder "
                             f"(STOCK_DATA_DIR = {DATA}) – it holds the articles, POS map and recipes.") from None
    key = (p, st_.st_mtime_ns, st_.st_size)          # changes as soon as the file is edited (also from the web app)
    if key not in _MASTERS:
        _MASTERS[key] = Masters(p)
    return _MASTERS[key]

def ctx(restaurant=None):
    os.makedirs(REPORTS, exist_ok=True)
    return masters_for(restaurant), Store()          # DATABASE_URL, or data/stock.db

def load_count(m, st, bar, date, path, kind="Daily", column="close", name=None):
    """Returns (df, unmatched, replaced_lines)."""
    df, unmatched = loaders.read_count(path, m, date=date, column=column, bar=bar)
    old = st.save_count(bar, date, kind, df, name or os.path.basename(path))
    st.audit("RE-UPLOAD COUNT " + kind if old else "UPLOAD COUNT " + kind, bar, date, f"{len(df)} articles" + (f"; replaced {old} lines (kept in history)" if old else "") +
             (f"; {len(unmatched)} names not matched" if unmatched else ""), name or os.path.basename(path), sha256(path), len(df), old)
    st.log(bar, f"COUNT {kind}" + (" (replaced)" if old else ""), date, os.path.basename(path), len(df),
           (f"replaced {old} lines; " if old else "") + f"{len(unmatched)} names not matched: " + "; ".join(f"{a} ({q:g})" for a, q in unmatched)[:500])
    return df, unmatched, old

def load_mc(m, st, bar, path, name=None):
    """Returns (lines, changes, unknown_articles). What the reader corrected or could not use is in lines.attrs['issues']."""
    lines, unknown, issues = loaders.read_mc_checked(path, m)
    if lines.empty:
        raise ValueError("MC file: no usable movement lines were found." + (" Problems: " + "; ".join(issues.issue.unique()[:5]) if len(issues) else ""))
    ch = st.save_mc(bar, lines, name or os.path.basename(path))
    st.save_mc_checks(bar, name or os.path.basename(path), issues)
    lines.attrs["issues"] = issues
    lines.attrs["older"] = getattr(st, "last_mc_older", False); lines.attrs["kept"] = getattr(st, "last_mc_kept", 0)
    not_used = int((issues.action.str.startswith("NOT USED") | issues.action.str.contains("NOT in expected")).sum()) if len(issues) else 0
    st.audit("UPLOAD MC", bar, f"{lines.date.min():%Y-%m-%d}..{lines.date.max():%Y-%m-%d}", f"{len(lines)} lines; {ch} changed/removed/back-dated vs earlier uploads; {len(issues)} file issues ({not_used} lines not in expected stock)" + (f"; OLDER export than one already loaded – {lines.attrs['kept']} newer lines kept" if lines.attrs["older"] else ""),
             name or os.path.basename(path), sha256(path), len(lines), ch)
    st.log(bar, "MC", f"{lines.date.min():%Y-%m-%d}..{lines.date.max():%Y-%m-%d}", os.path.basename(path), len(lines), f"{ch} changes; {len(issues)} file issues ({not_used} not used); unknown articles: {', '.join(unknown)}")
    return lines, ch, unknown

def _print_mc_issues(iss):
    if iss is None or iss.empty:
        print("MC file check: every line was read and used."); return
    print(f"MC file check: {len(iss)} line(s) corrected or not used:")
    for r in iss.itertuples():
        print(f"  row {'' if pd.isna(r.row) else int(r.row)}: {r.date} {r.type} {r.doc} {r.article} {'' if r.qty is None or pd.isna(r.qty) else f'{r.qty:g}'} – {r.issue} -> {r.action}")

def pos_report_checks(st, bar, kind, date, basis, lines):
    """What the report says about itself (Business Dates, Revenue Centers) against what the upload claims."""
    out = []
    d0, d1 = lines.attrs.get("dates") or (None, None)
    day = pd.Timestamp(date).date()
    if d1 and d1 != day:
        out.append(f"The report covers {d0:%d %b} – {d1:%d %b %Y}, but it is being loaded for {day:%d %b %Y} – check the trading day.")
    if d0 and d1:
        if basis == "MTD" and d0 == d1 and d0.day != 1:
            out.append(f"The report covers one day only ({d0:%d %b}) – choose 'Day only', or export the report from the 1st.")
        if basis == "MTD" and d0 != d1 and d0.day != 1:
            out.append(f"A month-to-date report must start on the 1st; this one starts on {d0:%d %b}.")
        if basis == "DAY" and d0 != d1:
            out.append(f"The report covers {d0:%d %b} – {d1:%d %b}, not one day – choose 'Month to date'.")
    out += revenue_centre_checks(st, bar, kind, lines)
    return out


def revenue_centre_checks(st, bar, kind, lines):
    """Which kitchen's stock the food of the report belongs to. A unit can have several kitchens – the main kitchen
    and e.g. an outside-catering kitchen with its own stock – each supplying the POS revenue centres set for it on
    Units & outlets. A kitchen's report must cover exactly its revenue centres: one more counts another kitchen's food
    twice, one less leaves food sold out of stock."""
    from .org import is_kitchen, is_catering_rc, rc_norm
    meta = lines.attrs.get("meta") or {}
    rc_txt = meta.get("revenue centers") or meta.get("revenue centres") or ""
    rcs = [x.strip() for x in rc_txt.split(",") if x.strip()]
    rest = st.org.restaurant_of(bar)
    kitchens = st.org.kitchens(rest) if rest else []
    assign = {r: st.org.rc_kitchen(rest, r, kitchens) for r in rcs}              # revenue centre -> (kitchen key, name) | None
    out = []
    if is_kitchen(kind) and rcs:
        mine = st.org.revenue_centres(bar)
        own = [r for r, v in assign.items() if v and v[0] == bar]
        other = [f"{r} (supplied by {v[1]})" for r, v in assign.items() if v and v[0] != bar]
        no_ek = not any(kd == "Event Kitchen" for _, _, kd, _ in kitchens)
        cat = [r for r, v in assign.items() if v is None and is_catering_rc(r) and no_ek and kind == "Kitchen"]
        unowned = [r for r, v in assign.items() if v is None and r not in cat]
        missing = [r for r in mine if rc_norm(r) not in {rc_norm(x) for x in rcs}]
        if other:
            out.append("This report includes revenue centres of another kitchen: " + ", ".join(other) + " – their food would be "
                       "taken from this kitchen's stock as well. Export the report for this kitchen's revenue centres only: " + (", ".join(own) or "-") + ".")
        if cat:
            out.append("Outside catering has its own kitchen, but this report includes " + ", ".join(cat) + f" and {rest} has no Event Kitchen "
                       "outlet yet: add one (e.g. 'Outside Catering Kitchen') on Units & outlets and export this kitchen's report without "
                       "outside catering – otherwise the catering food is taken from this kitchen's stock.")
        if unowned:
            out.append("Revenue centres in this report that no kitchen is set to supply: " + ", ".join(unowned) +
                       " – their food is taken from this kitchen's stock (set each kitchen's revenue centres on Units & outlets).")
        if missing:
            out.append("This kitchen supplies " + ", ".join(missing) + ", but the report does not include it – food sold there is not "
                       "taken from stock. Export the report with all of: " + ", ".join(mine) + ".")
        if not (other or cat or unowned or missing):
            out.append(f"Food of {rc_txt} is taken from this kitchen's stock.")
    elif not is_kitchen(kind) and lines.attrs.get("food_lines") and kitchens:
        sup = sorted({v[1] for v in assign.values() if v}) or [kitchens[0][1]]
        out.append(f"{lines.attrs['food_lines']} food item line(s) in this report are not counted at this bar: food comes out of the "
                   f"kitchen's stock ({', '.join(sup)}) – load the food report there.")
    return out


def load_pos(m, st, bar, date, path, basis="MTD", name=None):
    """Returns (lines, warnings, replaced_lines)."""
    kind = st.org.bar_kind(bar)
    lines = loaders.read_pos(path, m, kind)
    warn = pos_report_checks(st, bar, kind, date, basis, lines) + st.pos_check(bar, date, lines, basis)
    old = st.save_pos(bar, date, lines, name or os.path.basename(path), basis)
    st.audit(("RE-UPLOAD POS " if old else "UPLOAD POS ") + basis, bar, date, f"{len(lines)} lines" + (f"; replaced {old} lines (kept in history)" if old else "") +
             ("; WARNINGS: " + " | ".join(warn) if warn else ""), name or os.path.basename(path), sha256(path), len(lines), old)
    st.log(bar, f"POS {basis}" + (" (replaced)" if old else ""), date, os.path.basename(path), len(lines), " | ".join(warn)[:500])
    return lines, warn, old

def run_report(m, st, bar, date, explanations=None):
    res = engine.compute(st, m, bar, date)
    if explanations is None:
        try:
            from .explain import explain_for_day
            explanations = explain_for_day(st, masters_for, bar, date)[0]
        except Exception:
            explanations = None
    path = os.path.join(REPORTS, f"{bar}_{date:%Y-%m-%d}.xlsx")
    report.write_report(res, date, st, path, explanations)
    return res, path

def main(argv=None):
    ap = argparse.ArgumentParser(prog="klg_daily", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["daily", "opening", "count", "mc", "pos", "report", "note", "status", "clear", "newmonth", "trend", "audit", "adduser", "passwd", "ocr", "addrestaurant", "addbar", "assign", "bars", "mccheck", "ocrfix"])
    ap.add_argument("--restaurant", default=""); ap.add_argument("--code", default=""); ap.add_argument("--bars", default="")
    ap.add_argument("--scan"); ap.add_argument("--save", action="store_true")
    ap.add_argument("--user"); ap.add_argument("--new-user"); ap.add_argument("--name", default=""); ap.add_argument("--role", default="controller")
    ap.add_argument("--first"); ap.add_argument("--second"); ap.add_argument("--payroll"); ap.add_argument("--email")
    ap.add_argument("--from", dest="date_from")
    ap.add_argument("--basis", default="MTD", choices=["MTD", "DAY"]); ap.add_argument("--what")
    ap.add_argument("--bar", default=""); ap.add_argument("--date")
    ap.add_argument("--count"); ap.add_argument("--kind", default="Daily"); ap.add_argument("--column", default="close")
    ap.add_argument("--mc"); ap.add_argument("--pos"); ap.add_argument("--article", type=int); ap.add_argument("--text"); ap.add_argument("--author", default=""); ap.add_argument("--find", default="")
    a = ap.parse_args(argv)
    m, st = ctx()
    date = dt.date.fromisoformat(a.date) if a.date else None
    # ---- authentication
    if st.users.count() == 0:
        if a.command != "adduser":
            sys.exit("No users yet. Create the first (admin) user:  python -m klg_daily adduser --new-user NAME --name \"Full Name\"")
        pw = os.environ.get("STOCK_NEW_PASSWORD") or getpass.getpass("Password for the new admin: ")
        st.users.create(a.new_user, a.name, "admin", pw, "first-run", None, a.first, a.second, a.payroll, a.email); st.user = a.new_user.lower()
        st.audit("USER CREATED", detail=f"{a.new_user} (admin) – first user"); print(f"Admin user {a.new_user} created."); return
    if not a.user:
        sys.exit("--user is required")
    me = st.users.verify(a.user, os.environ.get("STOCK_PASSWORD") or getpass.getpass(f"Password for {a.user}: "))
    if not me:
        st.user = a.user; st.audit("LOGIN FAILED", detail="command line"); sys.exit("Wrong user name or password, or user inactive.")
    st.user = me["username"]
    need = {"daily": "upload", "opening": "upload", "count": "upload", "mc": "upload", "pos": "upload", "clear": "clear", "newmonth": "upload",
            "note": "note", "adduser": "users", "ocr": "upload", "addrestaurant": "units", "addbar": "unit", "assign": "users", "bars": "view", "report": "view", "mccheck": "view", "ocrfix": "upload", "status": "view", "trend": "view", "audit": "view", "passwd": "view"}[a.command]
    if not st.roles.can(me, need):
        st.audit("DENIED", a.bar, date, f"{a.command} needs {need}"); sys.exit(f"{me['username']} ({me['role']}) is not allowed to {a.command}.")
    main_admin = st.org.is_main_admin(me)
    if a.bar and not st.org.may_open(me, a.bar):
        st.audit("DENIED", a.bar, date, f"{a.command}: bar not assigned to {me['username']}"); sys.exit(f"{me['username']} has no access to bar '{a.bar}'.")
    if a.bar:
        m = masters_for(st.org.restaurant_of(a.bar))
    if a.command == "ocrfix":
        # re-read the kept scan datasets of a bar with the current rules; --save replaces the stored counts
        from . import ocr
        kept = ocr.kept_files(os.path.join(DATA, "ocr"), a.bar)
        if date:
            kept = kept[kept.date == str(date)]
        if kept.empty:
            sys.exit(f"No kept scan datasets for {a.bar}" + (f" on {date}" if date else "") + " in data/ocr.")
        for r in kept.itertuples():
            ds, cnt = ocr.rebuild_saved(r.path, m)
            cur = st.q("SELECT code, SUM(qty) qty FROM counts WHERE bar=? AND date=? AND kind=? GROUP BY code", a.bar, r.date, r.kind)
            diff = ocr.compare_counts(cur, cnt, m)
            print(f"{a.bar} {r.date} {r.kind}: {len(diff)} line(s) differ from the stored count")
            for x in diff.itertuples():
                print(f"   {x.article}: {x.before:g} -> {x.after:g}")
            if a.save and len(diff):
                old = st.save_count(a.bar, dt.date.fromisoformat(r.date), r.kind, cnt, f"OCR re-read: {os.path.basename(r.path)}")
                st.audit("RE-UPLOAD COUNT " + r.kind + " (OCR re-read, current rules)", a.bar, r.date,
                         f"{len(diff)} lines changed: " + "; ".join(f"{x.article} {x.before:g}->{x.after:g}" for x in diff.itertuples())[:900],
                         os.path.basename(r.path), sha256(r.path), len(cnt), old)
                print(f"   saved – replaced {old} lines (old count kept in the history)")
        if not a.save:
            print("Nothing saved. Add --save to replace the stored counts.")
        return
    if a.command == "mccheck":
        # read an MC export WITHOUT loading it: what is used, what is corrected, what is left out, and (with --find) every line of one article
        lines, unknown, issues = loaders.read_mc_checked(a.mc, m)
        print(f"{a.mc}: {lines.attrs.get('file_lines')} lines with a quantity; {len(lines)} usable; dates {lines.date.min():%d %b} – {lines.date.max():%d %b %Y}")
        print("By type:", lines.groupby("type").qty.agg(["count", "sum"]).to_dict("index"))
        _print_mc_issues(issues)
        if a.find:
            f = lines[lines.article.str.contains(a.find, case=False, regex=False)]
            print(f"\nLines for '{a.find}' ({len(f)}):")
            print(f[["date", "type", "doc", "mc_code", "code", "article", "qty"]].assign(date=f.date.dt.strftime("%d %b")).to_string(index=False) if len(f) else "  none in this file")
            if a.bar and len(f):
                db = st.q("SELECT date, type, doc, code, qty FROM mc_lines WHERE bar=? AND code IN (%s) ORDER BY date" % ",".join(str(int(c)) for c in set(f.code)), a.bar)
                print(f"\nAlready loaded for {a.bar}:"); print(db.to_string(index=False) if len(db) else "  nothing")
        return
    if a.command == "bars":
        print(st.org.allowed_bars(me)[["bar_key", "restaurant", "restaurant_name", "name"]].to_string(index=False)); return
    if a.command == "addrestaurant":
        if not main_admin:
            sys.exit("Only the main admin can create restaurants.")
        code = st.org.add_restaurant(a.code, a.name, st.user)
        for b in [x.strip() for x in a.bars.split(",") if x.strip()]:
            st.org.add_bar(code, b, st.user)
        st.audit("RESTAURANT CREATED", detail=f"{code} {a.name}; bars: {a.bars}"); print(f"Restaurant {code} created."); return
    if a.command == "addbar":
        rest = a.restaurant.upper() if main_admin else me["restaurant"]
        key = st.org.add_bar(rest, a.name, st.user); st.audit("BAR CREATED", key, detail=f"{a.name} in {rest}"); print(f"Bar {key} created."); return
    if a.command == "assign":
        target = st.users.get(a.new_user)
        if not target or (not main_admin and target["restaurant"] != me["restaurant"]):
            sys.exit("Unknown user, or user of another restaurant.")
        keys = [k.strip() for k in a.bars.split(",") if k.strip()]
        allowed = set(st.org.allowed_bars(me).bar_key)
        bad = [k for k in keys if k not in allowed]
        if bad:
            sys.exit(f"Not your bars: {bad}")
        st.org.set_user_bars(target["username"], keys, st.user); st.audit("USER BARS CHANGED", detail=f"{target['username']}: {keys}"); print("Assigned."); return
    if a.command == "adduser":
        rest = (a.restaurant.upper() or None) if main_admin else me["restaurant"]
        if a.role not in st.roles.assignable(me):
            sys.exit(f"{me['username']} may not give the role '{a.role}'.")
        if st.roles.info(dict(role=a.role))["head_office"]:
            rest = None                                  # head office (TCS) roles belong to no unit
        elif not rest:
            sys.exit(f"'{a.role}' is a unit role: give --restaurant CODE")
        pw = os.environ.get("STOCK_NEW_PASSWORD") or getpass.getpass(f"Password for {a.new_user}: ")
        st.users.create(a.new_user, a.name, a.role, pw, st.user, rest, a.first, a.second, a.payroll, a.email)
        keys = [k.strip() for k in a.bars.split(",") if k.strip()]
        if keys:
            st.org.set_user_bars(a.new_user.lower(), keys, st.user)
        st.audit("USER CREATED", detail=f"{a.new_user} ({a.role}, {rest or 'all restaurants'}; bars {keys})"); print("User created."); return
    if a.command == "passwd":
        target = (a.new_user or st.user).lower()
        if target != st.user and not st.roles.can(me, "users"):
            sys.exit("Only a user administrator can change another user's password.")
        st.users.set_password(target, os.environ.get("STOCK_NEW_PASSWORD") or getpass.getpass(f"New password for {target}: "))
        st.audit("PASSWORD CHANGED", detail=target); print("Password changed."); return
    if a.command == "audit":
        if not st.roles.can(me, "audit"):
            sys.exit("Your role does not allow reading the audit log.")
        q = "SELECT * FROM audit WHERE 1=1" + ("" if main_admin else f" AND restaurant='{me['restaurant']}'") + (" AND bar=?" if a.bar else "") + (" AND ts >= ?" if a.date_from else "") + " ORDER BY ts"
        params = [p for p in (a.bar, a.date_from) if p]
        print(st.q(q, *params).to_string(index=False)); return
    if a.command == "ocr":
        from . import ocr
        imgs = ocr.pdf_to_images(a.scan)
        rows, head = ocr.extract_rows(imgs, m.count_sheet["Printed name"].tolist(), progress=lambda n, t: print(f"reading page {n}/{t}"))
        ds = ocr.build_dataset(rows, m)
        out = os.path.join(REPORTS, f"{a.bar}_{date}_ocr.xlsx")
        with pd.ExcelWriter(out) as xw:
            ds.to_excel(xw, sheet_name="Dataset", index=False); rows.to_excel(xw, sheet_name="Lines as read", index=False)
        st.audit("OCR READ", a.bar, date, f"{len(imgs)} pages, {len(rows)} lines; header {head}", os.path.basename(a.scan), sha256(a.scan), len(rows))
        print(f"Header: {head}; {len(ds)} lines; {int((ds.issues != '').sum())} to check -> {out}")
        for r in ds[ds.issues != ""].itertuples():
            print(f"  CHECK {r.article}: '{r.working}' – {r.issues}")
        if a.save:
            cnt = ocr.to_count(ds); old = st.save_count(a.bar, date, a.kind, cnt, f"OCR (AI, unreviewed): {os.path.basename(a.scan)}")
            st.audit(("RE-UPLOAD COUNT " if old else "UPLOAD COUNT ") + a.kind + " (OCR AI, unreviewed)", a.bar, date, f"{len(cnt)} articles",
                     os.path.basename(a.scan), sha256(a.scan), len(cnt), old)
            print(f"Saved as the {a.kind} count: {len(cnt)} articles" + (f" (replaced {old} lines)" if old else ""))
        return
    if a.command == "trend":
        t, ms = engine.compute_range(st, m, a.bar, dt.date.fromisoformat(a.date_from), date)
        print(ms.round(1).to_string(index=False)); st.audit("VIEW TREND", a.bar, f"{a.date_from}..{date}"); return
    if a.command == "opening":
        df, um, old = load_count(m, st, a.bar, date, a.count, "Opening", a.column); print(f"Opening loaded: {len(df)} articles" + (f" (replaced {old} lines)" if old else "") + f"; unmatched: {um}")
    if a.command == "count":
        df, um, old = load_count(m, st, a.bar, date, a.count, a.kind, a.column); print(f"{a.kind} count loaded: {len(df)} articles" + (f" (replaced {old} lines)" if old else "") + f"; unmatched: {um}")
    if a.command == "mc" or (a.command == "daily" and a.mc):
        lines, ch, unk = load_mc(m, st, a.bar, a.mc); print(f"MC loaded: {len(lines)} lines, {ch} changes vs earlier uploads; unknown articles: {unk}")
        _print_mc_issues(lines.attrs.get("issues"))
    if a.command == "pos" or (a.command == "daily" and a.pos):
        lines, warn, old = load_pos(m, st, a.bar, date, a.pos, a.basis); print(f"POS ({a.basis}) loaded: {len(lines)} lines for {date}" + (f" (replaced {old} lines)" if old else ""))
        for w in warn: print("WARNING:", w)
    if a.command == "daily" and a.count:
        df, um, old = load_count(m, st, a.bar, date, a.count, a.kind, a.column); print(f"Count loaded: {len(df)} articles" + (f" (replaced {old} lines)" if old else "") + f"; unmatched: {um}")
    if a.command == "status":
        print(st.loaded(a.bar, date).to_string(index=False))
    if a.command == "clear":
        print(f"Cleared {st.clear(a.bar, date, a.what)} lines ({a.what}, {a.bar}, {date}).")
    if a.command == "newmonth":
        last, n = st.carry_forward_opening(a.bar, date.replace(day=1))
        print(f"Opening for {date:%B %Y}: {n} articles carried forward from the {last} closing count." if last else "No earlier daily count found – load the opening count with: opening --count FILE")
    if a.command == "note":
        st.add_note(a.bar, date, a.text, a.article, a.author or st.user); print("Note saved.")
    if a.command in ("daily", "report"):
        res, path = run_report(m, st, a.bar, date)
        st.audit("REPORT", a.bar, date, os.path.basename(path))
        for c, code, x in notes_mod.auto_notes(res, date):
            print(f"[{c}] {x}")
        print("Report:", path)

if __name__ == "__main__":
    main()
