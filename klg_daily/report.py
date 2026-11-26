"""Excel report for one bar and day: Summary, Day variance, Month to date, Article by day, Notes, Data checks."""
import math
import pandas as pd
from .notes import summaries, auto_notes

def _n(v):
    """number for Excel, or None when empty / not a number"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v

def write_report(res, day, store, path, explanations=None):
    t = res["table"]; bar = res["bar"]
    s = summaries(res, day)
    notes = auto_notes(res, day)
    user = store.q("SELECT date, code, text, author, created FROM notes WHERE bar=? AND date BETWEEN ? AND ? ORDER BY date, created", bar, str(res["start"]), str(day))
    with pd.ExcelWriter(path, engine="xlsxwriter", engine_kwargs={"options": {"nan_inf_to_errors": True}}) as xw:
        wb = xw.book
        h = wb.add_format({"bold": True, "font_color": "white", "bg_color": "#1F4E5A", "border": 1, "text_wrap": True, "valign": "top", "font_name": "Arial", "font_size": 9})
        title = wb.add_format({"bold": True, "font_size": 14, "font_color": "#1F4E5A", "font_name": "Arial"})
        num = wb.add_format({"num_format": "#,##0.0;[Red]-#,##0.0;-", "font_name": "Arial", "font_size": 9})
        txt = wb.add_format({"font_name": "Arial", "font_size": 9, "text_wrap": True, "valign": "top"})
        # Summary
        ws = wb.add_worksheet("Summary"); xw.sheets["Summary"] = ws
        ws.write(0, 0, f"{bar} – daily stock variance – {day:%A %d %B %Y}", title)
        ws.write(1, 0, "Expected = opening + MC movements − POS usage; variance = count − expected. Bottle equivalents (25 tots = 1 bottle of 750ml spirit).", txt)
        if s.get("asof") and not s.get("day_counted"):
            ws.write(2, 3, f"No count for {day:%d %b}: month to date is as at the last count, {s['asof']:%d %b}.", txt)
        rows = [("Day variance (btl eq.)", s.get("day_btl", 0)), ("  shortages", s.get("short_btl", 0)), ("  overs", s.get("over_btl", 0)),
                ("Month to date (btl eq.)", s.get("cum_btl", 0)), ("Articles counted", s.get("counted", 0))]
        for i, (a, v) in enumerate(rows):
            ws.write(3 + i, 0, a, txt); ws.write(3 + i, 1, _n(v), num)
        r0 = 10
        if "by_group" in s:
            ws.write_row(r0, 0, ["Overgroup", "Day", "Month to date"], h)
            for i, (g, v) in enumerate(s["by_group"].iterrows()):
                ws.write(r0 + 1 + i, 0, g, txt); ws.write(r0 + 1 + i, 1, _n(v.var_day_btl), num); ws.write(r0 + 1 + i, 2, _n(v.var_cum_btl), num)
            r0 += len(s["by_group"]) + 3
            ws.write_row(r0, 0, ["Date", "Day variance (btl eq.)", "POS sales KES"], h)
            for i, (dd, v) in enumerate(s["daily"].iterrows()):
                ws.write(r0 + 1 + i, 0, dd.strftime("%a %d %b"), txt); ws.write(r0 + 1 + i, 1, _n(v.var_day_btl), num); ws.write(r0 + 1 + i, 2, _n(v.sales_kes), num)
            ch = wb.add_chart({"type": "column"})
            ch.add_series({"name": "Day variance (btl eq.)", "categories": ["Summary", r0 + 1, 0, r0 + len(s["daily"]), 0], "values": ["Summary", r0 + 1, 1, r0 + len(s["daily"]), 1]})
            ch.set_title({"name": "Variance by day"}); ch.set_legend({"none": True}); ws.insert_chart(3, 5, ch, {"x_scale": 1.3})
        ws.set_column(0, 0, 30); ws.set_column(1, 2, 16)
        # Article summary – month to date: every movement from the opening to this day, so each line can be checked against MC
        if not t.empty:
            from .engine import mtd_summary
            a = mtd_summary(res, day)
            at = a.attrs; a = a.drop(columns=["check"]); a.attrs.update(at)
            a.columns = ["MC Article No", "Article", "Overgroup", "Unit", f"Opening {res['start']:%d %b}", "MC in (MTD)", "MC out (MTD)", "MC usage (MTD)",
                         "POS sold (MTD)", "of which cocktails", "of which staff", f"Expected {a.attrs.get('asof', day):%d %b}", f"Count {a.attrs.get('asof', day):%d %b}", "Var MTD", "Var MTD (btl eq.)",
                         "MC lines", "Excluded MC (not in expected)", "MC documents (date, type, qty, doc)"]
            a.to_excel(xw, sheet_name="Article summary (MTD)", index=False)
            w = xw.sheets["Article summary (MTD)"]; w.set_row(0, 30, h); w.set_column(0, 0, 11); w.set_column(1, 1, 36); w.set_column(2, 3, 14)
            w.set_column(4, 16, 10, num); w.set_column(17, 17, 90, txt); w.freeze_panes(1, 2)
            w.conditional_format(1, 14, len(a), 14, {"type": "cell", "criteria": "<=", "value": -1, "format": wb.add_format({"bg_color": "#F8CBAD"})})
            w.conditional_format(1, 14, len(a), 14, {"type": "cell", "criteria": ">=", "value": 1, "format": wb.add_format({"bg_color": "#C6E0B4"})})
            ws.write(2, 0, "Expected = opening + MC in − MC out − MC usage − POS sold, month to date: see 'Article summary (MTD)'. "
                           "'Day variance' shows this day's movements only.", txt)
        # Day variance
        if not t.empty:
            d = t[t.date == day].copy()
            cols = ["code", "article", "overgroup", "subgroup", "unit", "trfrom", "trto", "usg", "sold", "sold_cocktail", "sold_staff", "expected", "count", "var_day", "var_day_btl", "var_cum", "var_cum_btl"]
            d = d[cols].sort_values("var_day_btl")
            d.columns = ["MC Article No", "Article", "Overgroup", "Subgroup", "Unit", "MC in (this day)", "MC out (this day)", "MC usage (this day)", "POS sold (this day)",
                         "of which cocktails", "of which staff", "Expected (MTD)", "Count", "Var day", "Var day (btl eq.)", "Var MTD", "Var MTD (btl eq.)"]
            d.to_excel(xw, sheet_name="Day variance", index=False)
            w = xw.sheets["Day variance"]; w.set_row(0, 30, h); w.set_column(0, 0, 11); w.set_column(1, 1, 36); w.set_column(2, 3, 16); w.set_column(4, 16, 9, num); w.freeze_panes(1, 2)
            w.conditional_format(1, 14, len(d), 14, {"type": "cell", "criteria": "<=", "value": -1, "format": wb.add_format({"bg_color": "#F8CBAD"})})
            w.conditional_format(1, 14, len(d), 14, {"type": "cell", "criteria": ">=", "value": 1, "format": wb.add_format({"bg_color": "#C6E0B4"})})
            # Article by day (day variance matrix) and counts
            for nm, col in (("Var by day (btl eq.)", "var_day_btl"), ("Counts by day", "count"), ("Expected by day", "expected"), ("Sold by day", "sold")):
                p = t.pivot_table(index=["code", "article", "overgroup"], columns="date", values=col, aggfunc="sum")
                p.columns = [c.strftime("%d %b") for c in p.columns]
                p.reset_index().to_excel(xw, sheet_name=nm, index=False)
                w = xw.sheets[nm]; w.set_row(0, 18, h); w.set_column(1, 1, 36); w.set_column(2, 2, 16); w.set_column(3, 40, 8, num); w.freeze_panes(1, 2)
        # Possible explanations
        if explanations is not None and len(explanations):
            e = explanations.copy(); e["date"] = e["date"].astype(str)
            e = e.reindex(e.var_day_btl.abs().sort_values(ascending=False).index)
            e = e[["date", "code", "article", "unit", "var_day", "var_day_btl", "cause", "confidence", "evidence", "check", "other_causes"]]
            e.columns = ["Date", "MC Article No", "Article", "Unit", "Var day", "Var day (btl eq.)", "Likely cause", "Confidence", "Evidence", "What to check", "Other possible causes"]
            e.to_excel(xw, sheet_name="Possible explanations", index=False)
            w = xw.sheets["Possible explanations"]; w.set_row(0, 30, h); w.set_column(0, 1, 11); w.set_column(2, 2, 34); w.set_column(3, 5, 9, num)
            w.set_column(6, 6, 34, txt); w.set_column(7, 7, 10); w.set_column(8, 9, 60, txt); w.set_column(10, 10, 40, txt); w.freeze_panes(1, 3)
        # Notes
        n = pd.DataFrame([(day.strftime("%d %b"), "Auto – " + c, code, x) for c, code, x in notes], columns=["Date", "Type", "MC Article No", "Note"])
        if not user.empty:
            u = user.rename(columns={"date": "Date", "code": "MC Article No", "text": "Note"}); u["Type"] = "User – " + u["author"].fillna("")
            n = pd.concat([n, u[["Date", "Type", "MC Article No", "Note"]]], ignore_index=True)
        n.to_excel(xw, sheet_name="Notes", index=False)
        w = xw.sheets["Notes"]; w.set_row(0, 18, h); w.set_column(0, 0, 10); w.set_column(1, 1, 26); w.set_column(2, 2, 12); w.set_column(3, 3, 120, txt)
        # Data checks
        mcl = res.get("mc")
        if mcl is not None and len(mcl):
            u = mcl[mcl.date <= pd.Timestamp(day)].copy(); u["article"] = u.code.map(lambda c: t.loc[t.code == c, "article"].iloc[0] if (t.code == c).any() else c)
            u = u.sort_values(["date", "doc"]); u["date"] = u.date.dt.strftime("%d %b %Y")
            u[["date", "type", "doc", "code", "article", "qty"]].to_excel(xw, sheet_name="MC lines used", index=False)
            xw.sheets["MC lines used"].set_column(2, 2, 36); xw.sheets["MC lines used"].set_column(4, 4, 36)
        oth = res.get("mc_other")
        if oth is not None and len(oth):
            oth.to_excel(xw, sheet_name="MC lines NOT used", index=False)
        fc = store.mc_checks(bar)
        if len(fc):
            fc.to_excel(xw, sheet_name="MC file check", index=False)
        chk = store.q("SELECT * FROM mc_changes WHERE bar=? ORDER BY logged_at", bar)
        chk.to_excel(xw, sheet_name="MC changes", index=False)
        ex = res.get("excluded")
        if ex is not None and len(ex):
            ex.drop(columns=["excluded"]).to_excel(xw, sheet_name="Excluded MC lines", index=False)
        um = pd.DataFrame(res["unmapped"], columns=["Date", "POS item", "Issue", "Qty"]) if res["unmapped"] else pd.DataFrame(columns=["Date", "POS item", "Issue", "Qty"])
        um.to_excel(xw, sheet_name="Unmapped POS", index=False)
        cov = res.get("coverage")
        if cov is not None and len(cov):
            cv = cov[cov.date <= day].copy(); cv["date"] = pd.to_datetime(cv.date).dt.strftime("%a %d %b")
            cv.to_excel(xw, sheet_name="Uploads by day", index=False); xw.sheets["Uploads by day"].set_column(0, 5, 22)
        store.q("SELECT * FROM uploads WHERE bar=? ORDER BY loaded_at", bar).to_excel(xw, sheet_name="Upload log", index=False)
    return path
