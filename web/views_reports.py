"""Report pages: Unit summary (KES), Summary, Day variance, Article history, Notes, Trend, Data checks."""
import datetime as dt, html, io, os, pickle
import pandas as pd
import markdown as md
from flask import render_template, request, redirect, url_for, send_file
from markupsafe import Markup
from klg_daily import engine, notes as notes_mod, qa, unit, issues as issues_mod
from klg_daily.cli import masters_for, masters_path, run_report
from klg_daily.explain import explain_for_day
from .core import (store, selection, masters, login_required, need, cached, compute, ok, warn, err, info, current_user, is_admin, can, WORK)
from klg_daily.scans import safe


def _explain(bar, day):
    def run():
        ex, r_full, sib = explain_for_day(store(), masters_for, bar, day)
        return ex, r_full, list(sib)
    return cached("explain", (bar, str(day)), run, size=30)


def _splits():
    sel = selection()
    return cached("splits", (sel["bar"], str(sel["day"])), lambda: engine.opening_split_check(store(), masters(), sel["bar"], sel["day"]))


def _qa_path():
    sel = selection()
    os.makedirs(WORK, exist_ok=True)
    return os.path.join(WORK, f"qa_{safe(current_user()['username'])}__{safe(sel['bar'])}_{sel['day']}.pkl")


def _qa_hist():
    p = _qa_path()
    if os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    return []


def _md(text):
    return Markup(md.markdown(html.escape(str(text), quote=False).replace("&gt;", ">"), extensions=["tables"]))


def register(app):

    # ------------------------------------------------------------------ unit summary (all outlets, KES)
    @app.route("/unit", endpoint="unit")
    @login_required
    def unit_page():
        sel = selection(); s = store(); day = sel["day"]
        ubars = tuple((r.bar_key, r.name, r.kind) for r in sel["bars"].itertuples())
        m2 = (day.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        m2 = (m2 - dt.timedelta(days=1)).replace(day=1)
        try:
            v = request.args.get("from", "")
            t0 = dt.date.fromisoformat(v + "-01" if len(v) == 7 else v).replace(day=1)
        except ValueError:
            t0 = m2
        thr = float(request.args.get("thr", 5000) or 5000)
        topn = int(request.args.get("top", 25) or 25)

        def run():
            m = masters()
            pr = unit.prices(s, m, [b for b, _, _ in ubars], day)
            um = unit.unit_month(s, m, list(ubars), day, pr)
            tm, ta = unit.trend(s, m, list(ubars), t0, day, pr)
            return pr, um, tm, ta
        pr, um, tm, ta = cached("unit", (sel["rcode"], ubars, str(day), str(t0)), run, size=10)
        o = um["outlets"]
        ctx = dict(page_title="Unit summary", t0=t0, thr=thr, topn=topn, o=o, um=um, pr=pr)
        if o.empty or (o.counted_days.fillna(0).sum() == 0 and (o.net_kes == 0).all()):
            ctx["empty"] = True
            return render_template("unit.html", **ctx)
        tot = o[o.outlet == "Unit total"].iloc[0]
        osh = o.copy()
        osh["net_pct_sales"] = pd.to_numeric(osh.net_pct_sales, errors="coerce").astype(float)
        osh["as_at"] = osh.as_at.map(lambda x: "" if x is None or pd.isna(x) else f"{x:%a %d %b}")
        osh["counted_days"] = osh.counted_days.map(lambda x: "" if x is None or pd.isna(x) else int(x))
        osh = osh.rename(columns={"outlet": "Outlet", "type": "Type", "as_at": "As at (last count)", "net_kes": "Net KES", "shortages_kes": "Shortages KES",
                                  "overs_kes": "Overs KES", "sales_kes": "Sales KES", "net_pct_sales": "Net % of sales", "counted_days": "Counted days", "unpriced": "Unpriced lines"})
        wk = um["weekly"]
        dl = um["daily"]
        pv = dv = None
        if len(dl):
            pv = dl.pivot_table(index="date", columns="outlet", values="mtd_kes").sort_index().ffill()
            pv["Unit total"] = pv.sum(axis=1)
            dv = dl.pivot_table(index="date", columns="outlet", values="day_kes").fillna(0.0)
            dv["Unit total"] = dv.sum(axis=1)
        if len(tm):
            have = tm[(tm.outlet != "Unit total") & (tm.counted_days.fillna(0) > 0)].month.unique()
            tm = tm[tm.month.isin(have)]
        net = tt_ = None
        if len(tm):
            net = tm[tm.outlet != "Unit total"].pivot_table(index="month", columns="outlet", values="net_kes", aggfunc="sum")
            tt_ = tm[tm.outlet == "Unit total"].set_index("month")[["net_kes", "shortages_kes", "overs_kes", "sales_kes", "net_pct_sales"]]
            tt_.columns = ["Net KES", "Shortages KES", "Overs KES", "Sales KES", "Net % of sales"]
            tt_["Net % of sales"] = pd.to_numeric(tt_["Net % of sales"], errors="coerce")
        mj = unit.major_articles(um["articles"], thr, topn)
        outs_ = [c for c in mj.columns if c not in ("code", "article", "overgroup", "unit", "price", "Unit total", "gross", "btl_eq", "days_short", "days_over", "pattern")] if len(mj) else []
        aa = um["articles"]
        if len(aa):
            aa = aa[aa.var_cum.astype(float).abs() > 0.01].sort_values("cum_kes").drop(columns=["upb"])
        art_tr = unit.article_trend(ta, topn)
        if request.args.get("download"):
            buf = io.BytesIO()
            with pd.ExcelWriter(buf) as xw:
                o.to_excel(xw, sheet_name="By outlet", index=False)
                if len(wk): wk.to_excel(xw, sheet_name="Weekly")
                if len(dl): dl.to_excel(xw, sheet_name="Daily", index=False)
                if len(tm): tm.to_excel(xw, sheet_name="Monthly trend", index=False)
                if len(mj): mj.to_excel(xw, sheet_name="Major variances", index=False)
                if len(um["articles"]): um["articles"].to_excel(xw, sheet_name="Article by outlet", index=False)
                if len(art_tr): art_tr.to_excel(xw, sheet_name="Article trend")
                pr.join(masters().am["MC Article Name"]).to_excel(xw, sheet_name="Prices used")
            buf.seek(0); store().audit("UNIT SUMMARY DOWNLOADED", None, day, sel["rcode"])
            return send_file(buf, as_attachment=True, download_name=f"unit_summary_{sel['rcode']}_{day}.xlsx")
        lab = lambda idx: [pd.Timestamp(d).strftime("%a %d") for d in idx]
        ser = lambda df, skip=(): {c: df[c].tolist() for c in df.columns if c not in skip}
        mj_fmt = {c: "kes" for c in outs_ + ["Unit total"]}; mj_fmt.update({"gross KES": "kes0", "price": "kes0", "btl eq.": "1"})
        ctx.update(tot=tot, osh=osh, wk=wk, pv=pv, dv=dv, net=net, tt=tt_, mj=mj, outs=outs_, aa=aa, art_tr=art_tr, tax=unit.TAX_FACTOR,
                   wk_series=ser(wk, ("Unit total", "Unit cumulative")) if len(wk) else {},
                   pv_labels=lab(pv.index) if pv is not None else [], pv_series=ser(pv) if pv is not None else {},
                   dv_labels=lab(dv.index) if dv is not None else [], dv_series=ser(dv, ("Unit total",)) if dv is not None else {},
                   net_series=ser(net) if net is not None else {}, mj_fmt=mj_fmt,
                   kes_all=lambda df, skip=(): {c: "kes" for c in df.columns if c not in skip})
        return render_template("unit.html", **ctx)

    # ------------------------------------------------------------------ summary (one bar, one day)
    @app.route("/summary", methods=["GET", "POST"])
    @login_required
    def summary():
        sel = selection(); s = store(); bar, day = sel["bar"], sel["day"]
        if request.method == "POST":
            act = request.form.get("action")
            if act == "exclude":
                need("masters")
                _exclude_doc(request.form.get("doc"), request.form.get("why", "Opening split"))
                return redirect(url_for("summary"))
            if act == "ask":
                q = (request.form.get("question") or "").strip()
                if q:
                    expl, res_full, sib = _explain(bar, day)
                    data = qa.ReportData(s, bar, sel["bar_label"], day, res_full, expl, sib)
                    try:
                        ans, calls = qa.ask(data, q, api_key=request.form.get("key") or None)
                    except Exception as e:
                        ans, calls = f"The question could not be answered: {e}", []
                    h = _qa_hist(); h.append((q, ans))
                    with open(_qa_path(), "wb") as f:
                        pickle.dump(h, f)
                    s.audit("QUESTION", bar, day, f"{q[:250]} | looked up: {', '.join(c[0] for c in calls)[:150]}")
                return redirect(url_for("summary") + "#ask")
            if act == "clearqa":
                if os.path.exists(_qa_path()):
                    os.remove(_qa_path())
                return redirect(url_for("summary") + "#ask")
            if act == "report":
                try:
                    expl = _explain(bar, day)[0]
                    _, path = run_report(masters(), s, bar, day, explanations=expl)
                    s.audit("REPORT DOWNLOADED", bar, day, os.path.basename(path))
                    return send_file(path, as_attachment=True, download_name=os.path.basename(path))
                except Exception as e:
                    err(f"The Excel report could not be written: {e}")
                    return redirect(url_for("summary"))
        res = compute(); t = res["table"]
        ctx = dict(page_title="Summary", splits=_splits(), res=res, empty=t.empty)
        if t.empty:
            return render_template("summary.html", **ctx)
        sm = notes_mod.summaries(res, day)
        try:
            expl, res_full, sib = _explain(bar, day)
        except Exception as e:
            expl = pd.DataFrame(); warn(f"Explanations could not be worked out: {e}")
        mix = pd.DataFrame(); ex = expl
        if len(expl):
            mix = expl.groupby("cause").agg(articles=("article", "count"), btl_eq=("var_day_btl", "sum")).sort_values("btl_eq", key=lambda x: -x.abs())
            picked = request.args.getlist("cause") or mix.index.tolist()
            conf = request.args.get("conf", "all")
            ex = expl[expl.cause.isin(picked)]
            if conf != "all":
                ex = ex[ex.confidence.isin(["high"] if conf == "high" else ["high", "medium"])]
            ex = ex.reindex(ex.var_day_btl.abs().sort_values(ascending=False).index)
            ex = ex[["article", "unit", "var_day", "var_day_btl", "cause", "confidence", "evidence", "check", "other_causes"]].rename(columns={"check": "what to check"})
            ctx.update(picked=picked, conf=conf)
        daily = sm["daily"]
        ctx.update(sm=sm, mix=mix, ex=ex, expl_n=len(expl), daily=daily, observations=notes_mod.auto_notes(res, day),
                   cov=res.get("coverage"), qa_hist=[(q, _md(a)) for q, a in _qa_hist()],
                   has_key=bool(os.environ.get("ANTHROPIC_API_KEY")))
        return render_template("summary.html", **ctx)

    def _exclude_doc(doc, why):
        import openpyxl
        from klg_daily.masters_edit import backup, _save
        sel = selection(); s = store()
        p = masters_path(sel["rcode"])
        backup(p)
        wb = openpyxl.load_workbook(p)
        ws = wb["ExcludeDocs"]
        bars_ = ", ".join(s.org.bars(sel["rcode"]).bar_key.tolist())
        ws.append([doc, bars_, why, current_user()["username"], dt.date.today().isoformat()])
        _save(wb, p)
        s.audit("MC DOCUMENT EXCLUDED", sel["bar"], sel["day"], f"{doc} added to ExcludeDocs for {bars_}: {why}")
        ok(f"{doc} excluded for all bars of {sel['rcode']}. The report now leaves it out.")

    # ------------------------------------------------------------------ day variance
    @app.route("/dayvar")
    @login_required
    def dayvar():
        sel = selection(); day = sel["day"]
        res = compute(); t = res["table"]
        # a kitchen counts in kilos / litres, where less than 1 unit is still money (0.15 kg of fillet): show every variance
        kitchen = store().org.bar_kind(sel["bar"]) in ("Kitchen", "Event Kitchen")
        view = request.args.get("view", "mtd"); big = request.args.get("big", "0" if kitchen else "1") == "1"
        dd = None; asof = day
        if not t.empty:
            if view == "mtd":
                dd = engine.mtd_summary(res, day)
                asof = dd.attrs.get("asof", day)
                dd = dd.drop(columns=["check"])
                if big:
                    dd = dd[dd.var_cum_btl.abs() >= 1]
                dd = dd.rename(columns={"mc_in": "MC in MTD", "mc_out": "MC out MTD", "mc_usage": "MC usage MTD", "sold": "POS sold MTD",
                                        "expected": f"expected {asof:%d %b}", "count": f"count {asof:%d %b}", "mc_excluded": "excluded MC (not counted)",
                                        "mc_documents": "MC documents"})
            else:
                dd = t[t.date == day][["code", "article", "overgroup", "unit", "trfrom", "trto", "usg", "sold", "expected", "count", "var_day", "var_day_btl", "var_cum_btl"]]
                dd = dd.rename(columns={"trfrom": "MC in today", "trto": "MC out today", "usg": "MC usage today", "sold": "sold today", "expected": "expected (MTD)"})
                if big:
                    dd = dd[dd.var_day_btl.abs() >= 1]
                dd = dd.sort_values("var_day_btl")
        from .views_shifts import on_shift
        shift_from, crew = on_shift(store(), sel, res)
        return render_template("dayvar.html", page_title="Day variance", dd=dd, view=view, big=big, asof=asof, empty=t.empty, kitchen=kitchen,
                               shift_from=shift_from, crew=crew)

    # ------------------------------------------------------------------ article history
    @app.route("/article")
    @login_required
    def article():
        sel = selection(); s = store()
        res = compute(); t = res["table"]
        if t.empty:
            return render_template("article.html", page_title="Article history", empty=True)
        arts = t[["code", "article"]].drop_duplicates().sort_values("article")
        try:
            code = int(request.args.get("code") or arts.code.iloc[0])
        except ValueError:
            code = int(arts.code.iloc[0])
        a = t[t.code == code][["date", "opening", "trfrom", "trto", "usg", "sold", "expected", "count", "var_day", "var_cum"]]
        daily, items, labels = cached("salesbd", (sel["bar"], str(sel["day"]), code),
                                      lambda: engine.sales_breakdown(store(), masters(), sel["bar"], sel["day"], code), size=40)
        spirit = masters().upb(code) > 1
        a_tot = engine.history_with_total(engine.history_with_sales(a, daily, labels, spirit))
        mc = res["mc"][res["mc"].code == code] if res.get("mc") is not None and len(res["mc"]) else pd.DataFrame()
        if len(mc):
            mc = mc.assign(date=mc.date.dt.strftime("%d %b"))[["date", "type", "doc", "qty"]]
        nts = s.q("SELECT date, text, author, created, edited FROM notes WHERE bar=? AND code=? ORDER BY created", sel["bar"], code)
        name = arts.set_index("code").article.get(code, str(code))
        return render_template("article.html", page_title="Article history", empty=False, arts=arts, code=code, name=name, a=a, a_tot=a_tot, items=items, labels=labels, spirit=spirit, mc=mc, nts=nts)

    # ------------------------------------------------------------------ notes
    @app.route("/notes", methods=["GET", "POST"])
    @login_required
    def notes():
        sel = selection(); s = store(); me = current_user()
        if request.method == "POST":
            need("note")
            act = request.form.get("action")
            if act == "add":
                text = (request.form.get("text") or "").strip()
                if text:
                    code = request.form.get("code")
                    s.add_note(sel["bar"], sel["day"], text, int(code) if code else None, me["username"]); ok("Saved.")
            else:
                nid = int(request.form.get("id"))
                r = s.q("SELECT author FROM notes WHERE rowid=?", nid)
                if r.empty:
                    err("Note not found.")
                elif r.author.iloc[0] != me["username"] and not can("unit"):
                    err("Only the author or the unit's admin can change this note.")
                elif act == "edit":
                    s.edit_note(nid, request.form.get("text", "")); ok("Updated.")
                elif act == "delete":
                    s.delete_note(nid); ok("Deleted.")
            return redirect(url_for("notes"))
        res = compute(); t = res["table"]
        arts = t[["code", "article"]].drop_duplicates().sort_values("article") if not t.empty else pd.DataFrame(columns=["code", "article"])
        nts = s.q("SELECT rowid AS id, date, code, text, author, created, edited FROM notes WHERE bar=? ORDER BY created DESC", sel["bar"])
        names = dict(zip(arts.code, arts.article))
        nts.insert(3, "article", nts.code.map(lambda c: names.get(c, "") if pd.notna(c) else "(whole bar)"))
        return render_template("notes.html", page_title="Notes", arts=arts, nts=nts)

    # ------------------------------------------------------------------ trend over months
    @app.route("/trend")
    @login_required
    def trend():
        sel = selection(); day = sel["day"]
        try:
            d0 = dt.date.fromisoformat(request.args.get("from", ""))
        except ValueError:
            d0 = day.replace(day=1) - dt.timedelta(days=60)
        try:
            d1 = dt.date.fromisoformat(request.args.get("to", ""))
        except ValueError:
            d1 = day
        ctx = dict(page_title="Trend", d0=d0, d1=d1, ms=pd.DataFrame())
        if d0 <= d1:
            tt, ms = cached("trend", (sel["bar"], str(d0), str(d1)), lambda: engine.compute_range(store(), masters(), sel["bar"], d0, d1), size=10)
            ctx["ms"] = ms
            if not ms.empty:
                daily = tt.groupby("date")["var_day_btl"].sum()
                last = tt.dropna(subset=["count"]).sort_values("date").groupby(["month", "code"]).tail(1)
                piv = last.pivot_table(index=["code", "article"], columns="month", values="var_cum_btl", aggfunc="sum")
                piv["Total"] = piv.sum(axis=1)
                arts = tt[["code", "article"]].drop_duplicates().sort_values("article")
                try:
                    code = int(request.args.get("code") or arts.code.iloc[0])
                except ValueError:
                    code = int(arts.code.iloc[0])
                a = tt[tt.code == code][["date", "month", "expected", "count", "var_day", "var_cum"]]
                ctx.update(daily=daily, piv=piv.sort_values("Total"), arts=arts, code=code, a=a)
        return render_template("trend.html", **ctx)

    # ------------------------------------------------------------------ data checks
    @app.route("/checks")
    @login_required
    def checks():
        sel = selection(); s = store()
        res = compute()
        fc = s.mc_checks(sel["bar"])
        um = pd.DataFrame(res["unmapped"], columns=["Date", "POS item", "Issue", "Qty"]) if res["unmapped"] else pd.DataFrame()
        return render_template("checks.html", page_title="Data checks", res=res, splits=_splits(), fc=fc,
                               changes=s.q("SELECT * FROM mc_changes WHERE bar=? ORDER BY logged_at DESC", sel["bar"]), um=um)


def register_issues(app):

    @app.route("/issues")
    @login_required
    def issues():
        sel = selection(); s = store(); day = sel["day"]
        try:
            from_day = dt.date.fromisoformat(request.args.get("from", ""))
        except ValueError:
            from_day = day.replace(day=1)
        scope = request.args.get("scope", "all")
        bars = [(r.bar_key, r.name) for r in sel["bars"].itertuples()] if scope == "all" else [(sel["bar"], sel["bar_name"])]

        def run():
            m = masters()
            pr = unit.prices(s, m, [b for b, _ in sel["bars"][["bar_key", "name"]].itertuples(index=False)], day)
            return issues_mod.run(s, m, bars, day, pr.price if len(pr) else None, from_day)
        r = cached("issues", (sel["rcode"], tuple(bars), str(day), str(from_day)), run, size=10)
        if request.args.get("download"):
            buf = io.BytesIO()
            with pd.ExcelWriter(buf) as xw:
                for k, name in (("timing", "Timing swings"), ("backdated", "Back-dated documents"), ("counting", "Count swings"), ("excluded", "Excluded documents")):
                    (r[k] if len(r[k]) else pd.DataFrame({"": ["none found"]})).to_excel(xw, sheet_name=name, index=False)
            buf.seek(0)
            s.audit("ISSUES DOWNLOADED", sel["bar"] if scope != "all" else None, day, f"{sel['rcode']} from {from_day}")
            return send_file(buf, as_attachment=True, download_name=f"issues_{sel['rcode'] if scope == 'all' else sel['bar']}_{day}.xlsx")
        ex = r["excluded"]
        ex_sum = pd.DataFrame()
        if len(ex):
            ex_sum = ex.groupby(["bar", "document"]).agg(lines=("qty", "size"), qty_left_out=("qty", "sum"),
                                                         equal_to_opening=("equals this bar's opening count", lambda x: int((x == True).sum()))).reset_index()
        tot = lambda df, c: float(df[c].sum()) if len(df) and c in df else 0.0
        r = dict(r)
        for k in ("timing", "counting"):
            if len(r[k]):
                r[k] = r[k].copy()
                for c in ("first_day", "next_day"):
                    r[k][c] = pd.to_datetime(r[k][c]).dt.strftime("%a %d %b")
        return render_template("issues.html", page_title="Issues", r=r, from_day=from_day, scope=scope, ex_sum=ex_sum,
                               timing_kes=tot(r["timing"], "kes_moved"), count_kes=tot(r["counting"], "kes_moved"))
