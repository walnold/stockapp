"""Automatic observations for a bar and day, written as short notes (the user's own notes are stored separately)."""
import pandas as pd

def fmt(x, unit=""):
    return f"{x:+,.1f}{unit}" if abs(x - round(x)) > 1e-9 else f"{x:+,.0f}{unit}"

def summaries(res, day):
    t = res["table"]
    if t.empty:
        return {}
    from .engine import as_at
    asof = as_at(res, day)                       # the day asked if counted, else the last counted day before it
    d = t[t.date == day]
    m = t[t.date == asof] if asof else d.iloc[0:0]
    out = {"asof": asof, "day_counted": day in res["counted_days"]}
    out["day_btl"] = d["var_day_btl"].sum(skipna=True) if out["day_counted"] else 0.0
    out["cum_btl"] = m["var_cum_btl"].sum(skipna=True)
    out["short_btl"] = d.loc[d.var_day_btl < 0, "var_day_btl"].sum() if out["day_counted"] else 0.0
    out["over_btl"] = d.loc[d.var_day_btl > 0, "var_day_btl"].sum() if out["day_counted"] else 0.0
    out["counted"] = int(d["count"].notna().sum())
    g = m.groupby("overgroup")[["var_cum_btl"]].sum()
    g.insert(0, "var_day_btl", d.groupby("overgroup")["var_day_btl"].sum() if out["day_counted"] else 0.0)
    out["by_group"] = g.fillna(0.0).round(1)
    daily = t.groupby("date")[["var_day_btl"]].sum()
    daily["sales_kes"] = pd.Series({k.date(): v for k, v in res["sales"].items()})
    out["daily"] = daily
    return out

def auto_notes(res, day, top=6, threshold=1.0):
    """List of (category, code or None, text)."""
    t = res["table"]
    if t.empty:
        return [("Data", None, "No data loaded for this bar and month.")]
    d = t[t.date == day].copy()
    notes = []
    counted = res["counted_days"]
    if day not in counted:
        prev = [c for c in counted if c < day]
        if prev:
            s = summaries(res, day)
            notes.append(("Data", None, f"No count loaded for {day:%d %b}, so the day's own variance cannot be measured. "
                          f"Month to date as at the last count ({prev[-1]:%a %d %b}): {fmt(s['cum_btl'])} bottle equivalents. "
                          "Movements and sales after that count are picked up by the next count."))
        else:
            notes.append(("Data", None, f"No count loaded yet this month (up to {day:%d %b}); expected stock is shown, the variance starts with the first count."))
        cov = res.get("coverage")
        if cov is not None and len(cov):
            gaps = cov[(cov.date <= day) & (cov.missing != "")]
            if len(gaps):
                notes.append(("Data", None, "Days with uploads missing: " + "; ".join(f"{r.date:%d %b} ({r.missing})" for r in gaps.itertuples())[:900]))
        return notes
    prev_days = [c for c in counted if c < day]
    prev = prev_days[-1] if prev_days else None
    s = summaries(res, day)
    sales = res["sales"].get(pd.Timestamp(day), 0.0)
    if "automatically" in str(res.get("opening_source", "")):
        notes.append(("Opening", None, res["opening_source"] + "."))
    ex = res.get("excluded")
    if ex is not None and len(ex):
        notes.append(("Excluded", None, f"{len(ex)} MC lines left out ({', '.join(sorted(set(ex['doc'])))}) – see masters.xlsx → ExcludeDocs."))
    notes.append(("Headline", None, f"{res['bar']} {day:%a %d %b}: day variance {fmt(s['day_btl'])} bottle equivalents "
                  f"(shortages {fmt(s['short_btl'])}, overs {fmt(s['over_btl'])}); month to date {fmt(s['cum_btl'])}. POS sales KES {sales:,.0f}."))
    if res.get("kind") == "Warehouse":
        notes.append(("Warehouse", None, "Virtual warehouse – no POS sales: expected = opening + MC movements, so any variance is stock not posted on MC."
                      + (f" {res['pos_ignored']} POS lines loaded for this bar were not used." if res.get("pos_ignored") else "")))
    elif res.get("kind") in ("Event", "Event Kitchen"):
        notes.append(("Outside catering", None, "Each event must close back to zero: stock out = event sales + returns to stores. Anything left uncounted is treated as zero."))
    if sales < 10000 and res.get("kind") == "Standard":
        notes.append(("Trading", None, f"Very little was sold (KES {sales:,.0f}). Any stock that falls today is a direct loss – see 'stock fell with no sales'."))
    big = d[d.var_day_btl.abs() >= threshold]
    for r in big[big.var_day_btl < 0].sort_values("var_day_btl").head(top).itertuples():
        notes.append(("Shortage", r.code, f"{r.article}: {fmt(r.var_day)} {r.unit} today ({fmt(r.var_day_btl)} btl eq.); counted {r.count:g}, expected {r.expected:g}, sold {r.sold:g}."))
    for r in big.sort_values("var_day_btl", ascending=False).head(max(3, top // 2)).itertuples():
        if r.var_day_btl > 0:
            notes.append(("Over", r.code, f"{r.article}: {fmt(r.var_day)} {r.unit} today; counted {r.count:g} against expected {r.expected:g} – stock arrived without an MC receipt, or the previous count was short."))
    # MC receipt not at the bar
    for r in d[(d.trfrom >= 5) & (d.var_day <= -0.8 * d.trfrom)].itertuples():
        notes.append(("Receipt not at bar", r.code, f"{r.article}: MC received {r.trfrom:g} today but the count moved by only {r.var_day + r.trfrom:+g} – goods booked in MC are not at the bar."))
    # stock fell with no sales and no MC out
    if prev:
        p = t[t.date == pd.Timestamp(prev).date()].set_index("code")
        for r in d.itertuples():
            if r.code in p.index and r.count is not None and p.loc[r.code, "count"] is not None and not pd.isna(p.loc[r.code, "count"]):
                fell = p.loc[r.code, "count"] - r.count
                if fell / r.upb >= threshold and fell >= 2 and r.sold == 0 and r.trto == 0 and r.usg == 0 and r.trfrom == 0:
                    notes.append(("Stock fell with no sales", r.code, f"{r.article}: {p.loc[r.code,'count']:g} → {r.count:g} with nothing sold or transferred."))
        # recurring / swings
        for r in big.itertuples():
            if r.code in p.index and not pd.isna(p.loc[r.code, "var_day_btl"]) and abs(p.loc[r.code, "var_day_btl"]) >= threshold \
                    and abs(p.loc[r.code, "var_day_btl"]) + abs(r.var_day_btl) >= 3 * threshold:
                pv = p.loc[r.code, "var_day_btl"]
                if (pv < 0) == (r.var_day_btl < 0):
                    notes.append(("Recurring", r.code, f"{r.article}: {'short' if r.var_day_btl < 0 else 'over'} again ({fmt(pv)} on {prev:%d %b}, {fmt(r.var_day_btl)} today, btl eq.)."))
                else:
                    notes.append(("Swing", r.code, f"{r.article}: {fmt(pv)} on {prev:%d %b} then {fmt(r.var_day_btl)} today (btl eq.) – likely a counting or posting-date difference, recount."))
    # sold beyond record
    for r in d[d.expected < -0.5].itertuples():
        notes.append(("Sold beyond record", r.code, f"{r.article}: expected stock is {r.expected:g} – the bar has sold more than it received in MC (receipt missing or posted late)."))
    # expected stock not counted
    nc = d[d["count"].isna() & (d.expected > 0.5)]
    if len(nc):
        notes.append(("Not counted", None, "Expected stock but no count: " + ", ".join(f"{a} ({e:g})" for a, e in zip(nc.article, nc.expected))[:900]))
    # keep each category short
    capped, seen = [], {}
    for n in notes:
        seen[n[0]] = seen.get(n[0], 0) + 1
        if seen[n[0]] <= 10:
            capped.append(n)
    notes = capped
    if res["unmapped"]:
        um = [u for u in res["unmapped"] if u[0] == day]
        if um:
            notes.append(("Mapping", None, "POS items not mapped: " + ", ".join(f"{u[1]} ({u[2]})" for u in um)))
    return notes
