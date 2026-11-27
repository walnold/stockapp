"""Shifts: who works where and when, per department (Bar, Kitchen …) and outlet. The unit's admin allocates the
shifts; every change (time, person, absence, reallocation, cancellation, attendance) is kept in the shift log with the
reason. 'Variance by shift' shares each counted day's variance among the people who were on shift."""
import datetime as dt, io, json
import pandas as pd
from flask import render_template, request, redirect, url_for, send_file, abort
from klg_daily import shifts as sh_mod, unit, engine
from .core import store, selection, masters, login_required, need, cached, ok, err, warn, current_user, is_admin, can, sees_all_outlets

TABS = [("rota", "Rota"), ("allocate", "Allocate shifts"), ("staff", "Staff"), ("setup", "Departments & shift times"),
        ("log", "Change log"), ("variance", "Variance by shift")]
ADMIN_TABS = {"allocate", "setup"}


def _week(d):
    return d - dt.timedelta(days=d.weekday())


def _visible_bars(sel):
    """Head office and roles with 'all outlets' see every outlet of the unit; others only the outlets assigned to them."""
    return None if sees_all_outlets() else sel["bars"].bar_key.tolist()


def _dates(f):
    a = dt.date.fromisoformat(f.get("date_from"))
    b = dt.date.fromisoformat(f.get("date_to") or f.get("date_from"))
    if b < a:
        raise ValueError("the last day is before the first day")
    if (b - a).days > 62:
        raise ValueError("allocate at most two months at a time")
    days = {int(x) for x in f.getlist("weekdays")} or set(range(7))
    return [a + dt.timedelta(i) for i in range((b - a).days + 1) if (a + dt.timedelta(i)).weekday() in days]


def daily_variance(s, sel):
    """Day variance in KES per outlet and counted day this month (as on the Unit summary)."""
    day = sel["day"]
    ubars = tuple((r.bar_key, r.name, r.kind) for r in sel["bars"].itertuples())

    def run():
        m = masters()
        pr = unit.prices(s, m, [b for b, _, _ in ubars], day)
        um = unit.unit_month(s, m, list(ubars), day, pr)
        d = um["daily"]
        if d.empty:
            return d
        key = {name: k for k, name, _ in ubars}
        d = d.assign(bar_key=d.outlet.map(key))
        return d
    return cached("shiftvar", (sel["rcode"], ubars, str(day)), run, size=10)


def register(app):

    @app.route("/shifts", methods=["GET", "POST"])
    @login_required
    def shifts():
        sel = selection(); s = store(); me = current_user(); sh = s.shifts
        r = sel["rcode"]
        sh.ensure_defaults(r, me["username"])
        tab = request.values.get("tab", "rota")
        admin = can("shifts")
        if tab in ADMIN_TABS and not admin:
            tab = "rota"
        if request.method == "POST":
            need("shifts")
            try:
                msg = _post(request.form, s, r, me["username"])
                if msg:
                    ok(msg)
            except ValueError as e:
                err(f"Not saved: {e}")
            return redirect(request.form.get("back") or url_for("shifts", tab=tab))
        outs = sh.outlets(r)
        vis = _visible_bars(sel)
        if vis is not None:
            outs = outs[outs.bar_key.isin(vis)]
        deps = sh.departments(r)
        staff = sh.staff(r)
        ctx = dict(page_title="Shifts", tab=tab, tabs=[t for t in TABS if admin or t[0] not in ADMIN_TABS], admin=admin, outs=outs, deps=deps,
                   staff=staff, active_staff=staff[staff.active == 1], types=sh.shift_types(r), rname=sel["rname"])
        dep = request.args.get("dep", "")
        if tab == "rota":
            wk = _week(dt.date.fromisoformat(request.args["week"]) if request.args.get("week") else sel["day"])
            days = [wk + dt.timedelta(i) for i in range(7)]
            keys = outs[outs.department_id.astype(str) == dep].bar_key.tolist() if dep else outs.bar_key.tolist()
            lst = sh.list(r, days[0], days[-1], keys)
            grid = {}
            for x in (lst.to_dict("records") if len(lst) else []):
                grid.setdefault((x["staff_id"], x["name"]), {}).setdefault(x["date"], []).append(x)
            people = sorted(grid, key=lambda k: k[1].lower())
            today = lst[lst.date == str(sel["day"])] if len(lst) else lst
            hrs = lst[lst.status.isin(sh_mod.ON_SHIFT)].groupby("name").hours.sum().round(1).to_dict() if len(lst) else {}
            ctx.update(days=days, grid=grid, people=people, today=today, dep=dep, wk=wk, hrs=hrs,
                       prev=wk - dt.timedelta(days=7), nxt=wk + dt.timedelta(days=7))
        elif tab == "allocate":
            ctx.update(pre_out=request.args.get("bar", sel["bar"]), pre_date=request.args.get("date", str(sel["day"])))
        elif tab == "staff":
            sid = request.args.get("sid")
            cur = staff[staff.id == int(sid)].iloc[0].to_dict() if sid and sid.isdigit() and (staff.id == int(sid)).any() else None
            users = s.org.users_visible_to(me)
            ctx.update(cur=cur, users=users[users.restaurant.isin([r, ""])].username.tolist())
        elif tab == "log":
            since = request.args.get("since") or str(sel["day"].replace(day=1))
            lg = sh.log(r, dt.date.fromisoformat(since))          # changes made since that date, up to now
            if vis is not None and len(lg):
                lg = lg[lg.bar_key.isin(vis)]
            if request.args.get("download") and len(lg):
                buf = io.BytesIO(); lg.to_csv(buf, index=False); buf.seek(0)
                s.audit("SHIFT LOG DOWNLOADED", detail=f"{r} from {since}")
                return send_file(buf, as_attachment=True, download_name=f"shift_log_{r}_{since}_{sel['day']}.csv", mimetype="text/csv")
            lg = lg.drop(columns=["before_data", "after_data"]) if len(lg) else lg
            if len(lg):
                lg["bar_key"] = lg.bar_key.map(lambda k: s.org.bar_name(k) if k else "")
                lg = lg.rename(columns={"ts": "When", "username": "By", "action": "Action", "shift_id": "Shift", "bar_key": "Outlet", "date": "Shift day",
                                        "detail": "What", "reason": "Reason"})
            ctx.update(lg=lg, since=since)
        elif tab == "variance":
            start = sel["day"].replace(day=1)
            d = daily_variance(s, sel)
            if vis is not None and len(d):
                d = d[d.bar_key.isin(vis)]
            names = dict(zip(sel["bars"].bar_key, sel["bars"].name))
            pp, pc = sh_mod.variance_by_staff(sh, r, d, names, start, sel["day"])
            ctx.update(pp=pp, pc=pc, start=start, tax=unit.TAX_FACTOR)
        return render_template("shifts.html", **ctx)

    def _post(f, s, r, by):
        sh = s.shifts
        act = f.get("action")
        sid = lambda k: int(f.get(k)) if f.get(k, "").strip().isdigit() else None
        if act == "allocate":
            people = [int(x) for x in f.getlist("staff_ids") if x.isdigit()]
            dates = _dates(f)
            ids = sh.add(r, by, f.get("bar_key"), dates, f.get("start"), f.get("end"), people, f.get("duty", "").strip(), f.get("note", "").strip())
            s.audit("SHIFTS ALLOCATED", f.get("bar_key"), f"{dates[0]}..{dates[-1]}",
                    f"{len(ids)} shift(s) {f.get('start')}–{f.get('end')}: " + ", ".join(sh.staff_name(p) for p in people))
            return f"{len(ids)} shift(s) allocated."
        if act in ("edit", "absent", "cancel", "attendance"):
            shid = sid("shift_id")
            old = sh.get(shid, r)
            if act == "edit":
                diff = sh.edit(r, by, shid, f.get("reason"), bar_key=f.get("bar_key"), date=f.get("date"), start_time=f.get("start"),
                               end_time=f.get("end"), staff_id=sid("staff_id"), duty=f.get("duty"), note=f.get("note"))
                s.audit("SHIFT CHANGED", old["bar_key"], old["date"], f"shift {shid}: {', '.join(diff)} changed – {f.get('reason')}")
                return f"Shift {shid} changed ({', '.join(diff)})."
            if act == "absent":
                new = sh.absent(r, by, shid, f.get("reason"), sid("replacement_id"), f.get("start") or None, f.get("end") or None)
                s.audit("SHIFT ABSENT" + (" – REALLOCATED" if new else ""), old["bar_key"], old["date"],
                        f"shift {shid}: {sh.staff_name(old['staff_id'])} absent – {f.get('reason')}" + (f"; covered by {sh.staff_name(sid('replacement_id'))} (shift {new})" if new else ""))
                return f"{sh.staff_name(old['staff_id'])} marked absent" + (f"; shift reallocated to {sh.staff_name(sid('replacement_id'))}." if new else " – no replacement.")
            if act == "cancel":
                sh.cancel(r, by, shid, f.get("reason"))
                s.audit("SHIFT CANCELLED", old["bar_key"], old["date"], f"shift {shid}: {sh.staff_name(old['staff_id'])} – {f.get('reason')}")
                return f"Shift {shid} cancelled."
            sh.attendance(r, by, shid, f.get("actual_start"), f.get("actual_end"), f.get("reason", ""))
            s.audit("SHIFT ATTENDANCE", old["bar_key"], old["date"], f"shift {shid}: {sh.staff_name(old['staff_id'])} worked {f.get('actual_start')}–{f.get('actual_end')}")
            return "Attendance recorded."
        if act == "staff":
            rec = {k: f.get(k, "") for k in ("first_name", "second_name", "payroll_no", "duty", "department_id", "phone", "username", "active")}
            new_id, old = sh.save_staff(r, rec, by, sid("sid"))
            s.audit("STAFF " + ("CHANGED" if old else "ADDED"), detail=f"{r}: {rec['first_name']} {rec['second_name']} ({rec['payroll_no']}), {rec['duty']}" +
                    ("" if rec["active"] == "1" else " – inactive"))
            return f"{rec['first_name']} {rec['second_name']} {'updated' if old else 'added'}."
        if act == "department":
            sh.add_department(r, f.get("name"), by)
            s.audit("DEPARTMENT ADDED", detail=f"{r}: {f.get('name')}")
            return f"Department {f.get('name')} added."
        if act == "outlet_department":
            sh.set_outlet_department(f.get("bar_key"), f.get("department_id"))
            s.audit("OUTLET DEPARTMENT", f.get("bar_key"), detail=f"department {f.get('department_id')}")
            return "Outlet moved."
        if act == "shift_type":
            sh.add_shift_type(r, f.get("name"), f.get("start"), f.get("end"))
            return f"Shift time {f.get('name')} added."
        if act == "shift_type_remove":
            sh.remove_shift_type(f.get("id"), r)
            return "Shift time removed."
        raise ValueError("unknown action")

    @app.route("/shifts/<int:shid>")
    @login_required
    def shift_detail(shid):
        sel = selection(); s = store(); sh = s.shifts
        try:
            x = sh.get(shid, sel["rcode"])
        except ValueError:
            abort(404)
        vis = _visible_bars(sel)
        if vis is not None and x["bar_key"] not in vis:
            abort(404)
        lg = sh.log(sel["rcode"], shift_id=shid)
        def pretty(js):
            if not js or js != js:
                return ""
            d = json.loads(js)
            return f"{d.get('date')} {d.get('start_time')}–{d.get('end_time')} · {sh.staff_name(d.get('staff_id'))} · {s.org.bar_name(d.get('bar_key'))} · {d.get('status')}" + \
                   (f" · worked {d.get('actual_start')}–{d.get('actual_end')}" if d.get("actual_start") else "")
        if len(lg):
            lg["Before"] = lg.before_data.map(pretty); lg["After"] = lg.after_data.map(pretty)
            lg = lg[["ts", "username", "action", "detail", "reason", "Before", "After"]].rename(
                columns={"ts": "When", "username": "By", "action": "Action", "detail": "What", "reason": "Reason"})
        staff = sh.staff(sel["rcode"], active_only=True)
        outs = sh.outlets(sel["rcode"])
        return render_template("shift.html", page_title=f"Shift {shid}", x=x, name=sh.staff_name(x["staff_id"]), outlet=s.org.bar_name(x["bar_key"]),
                               lg=lg, staff=staff, outs=outs, admin=can("shifts"), hours=sh_mod.Shifts.worked_hours(x),
                               rep=sh.staff_name(sh.get(x["replaced_by_id"])["staff_id"]) if x.get("replaced_by_id") else "",
                               orig=sh.staff_name(sh.get(x["replaces_id"])["staff_id"]) if x.get("replaces_id") else "")


def on_shift(s, sel, res):
    """People on shift at the selected outlet for the days the day variance covers (after the previous count up to the
    selected day). Used on Day variance and Summary."""
    day = sel["day"]
    prev = [d for d in res.get("counted_days", []) if d < day] if res else []
    first = (prev[-1] + dt.timedelta(days=1)) if prev else day
    lst = s.shifts.list(sel["rcode"], first, day, [sel["bar"]])
    return first, lst
