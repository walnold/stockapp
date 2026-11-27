"""Daily stock engine. Expected(d) = opening + MC movements to d − POS usage to d; variance(d) = count(d) − expected(d);
day variance = change in variance since the previous counted day."""
import datetime as dt
import pandas as pd
from .org import is_kitchen, is_event
from .loaders import explode_usage

def month_start(d):
    return d.replace(day=1)

def pos_daily(store, bar, start, upto):
    """Month-to-date POS snapshots -> daily POS lines (each snapshot minus the previous one)."""
    p = store.q("SELECT * FROM pos_mtd WHERE bar=? AND asof BETWEEN ? AND ? ORDER BY asof", bar, str(start), str(upto))
    if p.empty:
        return pd.DataFrame(columns=["date", "item", "line_type", "over", "sub", "qty", "amount"])
    out, prev = [], None
    if "basis" not in p.columns:
        p["basis"] = "MTD"
    for asof, g in p.groupby("asof", sort=True):
        basis = (g["basis"].fillna("MTD").iloc[0] or "MTD")
        g = g.groupby(["item", "line_type", "over", "sub"], as_index=False)[["qty", "amount"]].sum()
        if basis == "DAY":                      # day-only report: it is the day's sales; month to date = previous + day
            g2 = g.copy(); g2["date"] = pd.Timestamp(asof); out.append(g2)
            if prev is not None:
                g = pd.concat([prev, g]).groupby(["item", "line_type", "over", "sub"], as_index=False)[["qty", "amount"]].sum()
            prev = g
            continue
        if prev is not None:
            m = g.merge(prev, on=["item", "line_type", "over", "sub"], how="outer", suffixes=("", "_p")).fillna(0)
            m["qty"] -= m["qty_p"]; m["amount"] -= m["amount_p"]
            g2 = m[(m["qty"].abs() > 1e-9) | (m["amount"].abs() > 1e-9)][["item", "line_type", "over", "sub", "qty", "amount"]].copy()
        else:
            g2 = g.copy()
        g2["date"] = pd.Timestamp(asof)
        out.append(g2); prev = g
    return pd.concat(out, ignore_index=True)

def _grid(codes, days, start, opening, mc, usage, ct, counted_days, on_count, full_count):
    """Vectorised article x day table (same results as the original day-by-day loop, ~100x faster)."""
    cols = ["code", "date", "opening", "trfrom", "trto", "usg", "sold", "sold_staff", "sold_cocktail", "expected", "count", "var_cum", "var_day"]
    if not codes:
        return pd.DataFrame(columns=cols)
    idx = pd.MultiIndex.from_product([codes, [pd.Timestamp(d) for d in days]], names=["code", "date"])
    g = pd.DataFrame(index=idx)
    if len(mc):
        mv = mc[mc.type.isin(["TRFROM", "TRTO", "USG"])].pivot_table(index=["code", "date"], columns="type", values="qty", aggfunc="sum")
        for k in ("TRFROM", "TRTO", "USG"):
            g[k] = mv[k].reindex(idx).fillna(0.0) if k in mv.columns else 0.0
    else:
        g["TRFROM"] = g["TRTO"] = g["USG"] = 0.0
    if len(usage):
        u = usage.copy(); u["date"] = pd.to_datetime(u["date"])
        g["sold"] = u.groupby(["code", "date"]).qty.sum().reindex(idx).fillna(0.0)
        g["sold_staff"] = u[u.source.isin(["Staff", "Staff Cocktail"])].groupby(["code", "date"]).qty.sum().reindex(idx).fillna(0.0)
        g["sold_cocktail"] = u[u.source.isin(["Cocktail", "Staff Cocktail", "Recipe"])].groupby(["code", "date"]).qty.sum().reindex(idx).fillna(0.0)
    else:
        g["sold"] = g["sold_staff"] = g["sold_cocktail"] = 0.0
    op = pd.Series([opening.get(c, 0.0) for c in idx.get_level_values(0)], index=idx)
    g["expected"] = op + (g.TRFROM + g.TRTO + g.USG - g.sold).groupby(level=0).cumsum()
    daily = ct[ct.kind == "Daily"].groupby(["code", "date"]).qty.sum() if len(ct) else pd.Series(dtype=float)
    spot = ct[ct.kind == "Spot"].groupby(["code", "date"]).qty.sum() if len(ct) else pd.Series(dtype=float)
    cnt = daily.reindex(idx)
    cnt = cnt.where(cnt.notna(), spot.reindex(idx))
    if full_count:
        cday = {pd.Timestamp(d) for d in counted_days}
        blank_zero = [(c in on_count) and (d in cday) for c, d in idx]
        cnt = cnt.where(cnt.notna() | ~pd.Series(blank_zero, index=idx), 0.0)
    g["count"] = cnt
    g["var_cum"] = g["count"] - g["expected"]
    prev = g["var_cum"].groupby(level=0).transform(lambda s: s.ffill().shift(1)).fillna(0.0)
    g["var_day"] = g["var_cum"] - prev
    g = g.reset_index()
    g["opening"] = [opening.get(c, 0.0) if d == pd.Timestamp(start) else None for c, d in zip(g.code, g.date)]
    g["trfrom"] = g.TRFROM; g["trto"] = -g.TRTO; g["usg"] = -g.USG
    g["date"] = g.date.dt.date
    g["count"] = g["count"].astype(object).where(g["count"].notna(), None)
    for c in ("var_cum", "var_day"):
        g[c] = g[c].astype(object).where(g[c].notna(), None)
    return g[cols]

def compute(store, masters, bar, upto, full_count=True):
    """Returns dict with per-article per-day table and helpers, for the month of `upto`."""
    start = month_start(upto)
    days = [start + dt.timedelta(i) for i in range((upto - start).days + 1)]
    # opening
    kind = store.org.bar_kind(bar)
    op = store.q("SELECT code, SUM(qty) qty FROM counts WHERE bar=? AND kind='Opening' AND date=? GROUP BY code", bar, str(start))
    opening_source = f"Opening count {start}"
    if op.empty and is_event(kind):   # outside catering: no stock is held between events, so each month starts at zero
        opening_source = "No opening stock – outside catering starts each month at zero; stock comes in only for events"
    elif op.empty:                     # no opening loaded: continue from the last closing count of the previous month
        last = store.q("SELECT MAX(date) d FROM counts WHERE bar=? AND kind='Daily' AND date < ?", bar, str(start)).d.iloc[0]
        if last:
            op = store.q("SELECT code, SUM(qty) qty FROM counts WHERE bar=? AND kind='Daily' AND date=? GROUP BY code", bar, last)
            opening_source = f"Closing count of {last} (carried forward automatically – no opening loaded)"
        else:
            opening_source = "No opening stock"
    opening = dict(zip(op.code, op.qty))
    # MC
    mc = store.q("SELECT date, type, code, qty, doc FROM mc_lines WHERE bar=? AND date BETWEEN ? AND ?", bar, str(start), str(upto))
    mc["date"] = pd.to_datetime(mc["date"])
    from .loaders import mc_type
    mc["type"] = mc["type"].map(mc_type)
    other = mc[~mc["type"].isin(["TRFROM", "TRTO", "USG"])].copy()     # kept, reported, not used (unknown movement type)
    mc["excluded"] = mc["doc"].map(lambda d: masters.excluded(d, bar)) if not mc.empty else []
    excluded = mc[mc["excluded"]].copy() if not mc.empty else mc
    mc = mc[~mc["excluded"]] if not mc.empty else mc
    # POS
    pd_ = pos_daily(store, bar, start, upto)
    pos_ignored = 0
    if kind == "Warehouse" and not pd_.empty:      # a virtual warehouse posts no sales: any POS file loaded here is not used
        pos_ignored = len(pd_); pd_ = pd_.iloc[0:0]
    usage_rows, unmapped = [], []
    for d, g in pd_.groupby("date") if not pd_.empty else []:
        u, um = explode_usage(g, masters)
        u["date"] = d; usage_rows.append(u); unmapped += [(d.date(),) + x for x in um]
    usage = pd.concat(usage_rows, ignore_index=True) if usage_rows else pd.DataFrame(columns=["code", "source", "qty", "date"])
    # counts (Daily preferred, else Spot)
    ct = store.q("SELECT date, kind, code, SUM(qty) qty FROM counts WHERE bar=? AND kind IN ('Daily','Spot') AND date BETWEEN ? AND ? GROUP BY date, kind, code",
                 bar, str(start), str(upto))
    ct["date"] = pd.to_datetime(ct["date"])
    counted_days = sorted(set(ct.loc[ct.kind == "Daily", "date"].dt.date))
    codes = set(opening) | set(mc.code) | set(usage.code) | set(ct.code)
    # a blank line on a full daily count means zero, but only for articles this bar actually counts
    # (counted at opening or on any day this month); articles never counted are reported as "not counted"
    on_count = (set(opening) | set(ct.loc[ct['qty'] > 0, 'code'])) & masters.counted_codes()
    if is_event(kind):                 # after an event every article that went out must be sold, returned or still counted
        on_count = set(codes) & masters.counted_codes()
    t = _grid(sorted(codes), days, start, opening, mc, usage, ct, counted_days, on_count, full_count)
    if not t.empty:
        info = {c: (masters.name(c), *(masters.am.loc[c, ["Overgroup", "Subgroup", "MC Unit"]].tolist() if c in masters.am.index else ["NOT IN MASTER", "", ""]),
                    masters.upb(c)) for c in t.code.unique()}          # one lookup per article, not per row
        t["article"] = t.code.map(lambda c: info[c][0])
        t["overgroup"] = t.code.map(lambda c: info[c][1])
        t["subgroup"] = t.code.map(lambda c: info[c][2])
        t["unit"] = t.code.map(lambda c: info[c][3])
        t["upb"] = t.code.map(lambda c: info[c][4])
        t["var_day_btl"] = t.var_day / t.upb
        t["var_cum_btl"] = t.var_cum / t.upb
    sales = pd_.groupby("date")["amount"].sum() if not pd_.empty else pd.Series(dtype=float)
    return dict(table=t, excluded=excluded, opening_source=opening_source, days=days, counted_days=counted_days, opening=opening, unmapped=unmapped, pos=pd_, mc=mc, sales=sales,
                bar=bar, upto=upto, start=start, mc_other=other, kind=kind, pos_ignored=pos_ignored,
                coverage=coverage(store, bar, start, upto, kind, counted_days))


def as_at(res, day):
    """The day the month-to-date variance is measured on: `day` if it was counted, else the last counted day before it
    (None if nothing has been counted this month yet)."""
    day = pd.Timestamp(day).date()
    c = [d for d in res.get("counted_days", []) if d <= day]
    return c[-1] if c else None


def coverage(store, bar, start, upto, kind, counted_days):
    """One line per day: what was uploaded (count, MC lines dated that day, POS report) and what is missing.
    Outside catering works only on event days, so a day with nothing at all is normal there; a warehouse has no POS."""
    days = [start + dt.timedelta(i) for i in range((upto - start).days + 1)]
    c = store.q("SELECT date, GROUP_CONCAT(DISTINCT kind) k FROM counts WHERE bar=? AND date BETWEEN ? AND ? GROUP BY date", bar, str(start), str(upto))
    mcd = store.q("SELECT date, COUNT(*) n FROM mc_lines WHERE bar=? AND date BETWEEN ? AND ? GROUP BY date", bar, str(start), str(upto))
    pos = store.q("SELECT asof, MAX(COALESCE(basis,'MTD')) b FROM pos_mtd WHERE bar=? AND asof BETWEEN ? AND ? GROUP BY asof", bar, str(start), str(upto))
    c = dict(zip(c["date"], c["k"])); mcd = dict(zip(mcd["date"], mcd["n"])); pos = dict(zip(pos["asof"], pos["b"]))
    # MC is a month-to-date export: a day is covered if a line is dated that day or later, or an MC file was loaded after the day ended
    up = store.q("SELECT MAX(loaded_at) l FROM uploads WHERE bar=? AND kind='MC' AND date LIKE ?", bar, f"{start:%Y-%m}%")["l"].iloc[0]
    mc_last = max([x for x in [max(mcd) if mcd else None, (str((pd.Timestamp(up).date() - dt.timedelta(days=1))) if up else None)] if x] or [None])
    pos_mtd_days = sorted(d for d, b in pos.items() if b != "DAY")
    rows = []
    for d in days:
        k = str(d); miss = []
        has_count = "Daily" in str(c.get(k, "")) or "Spot" in str(c.get(k, ""))
        active = has_count or k in mcd or k in pos
        if is_event(kind) and not active:
            rows.append(dict(date=d, count="", mc_lines=0, pos="", missing="", status="no event")); continue
        if not has_count:
            miss.append("count")
        if kind != "Warehouse" and k not in pos:
            later_mtd = any(x > k for x in pos_mtd_days)
            miss.append("sales (covered by a later month-to-date POS report)" if later_mtd else "sales")
        if mc_last is None or k > mc_last:
            miss.append("MC (no MC export covering this day yet)")
        if not miss:
            status = "complete"
        elif not has_count:
            last = [x for x in counted_days if x < d]
            status = f"variance shown as at {last[-1]:%d %b}" if last else "no count yet this month"
        else:
            status = "check"
        rows.append(dict(date=d, count=c.get(k, ""), mc_lines=int(mcd.get(k, 0)),
                         pos=("" if kind == "Warehouse" else {"DAY": "day only", "MTD": "month to date"}.get(pos.get(k), "")),
                         missing=", ".join(miss), status=status))
    return pd.DataFrame(rows)


def mtd_summary(res, day):
    """One line per article for the month to date up to `day`: opening + MC in − MC out − MC usage − POS sold = expected,
    against the count of `day`. Every MC document behind the movements is listed, so each figure can be traced to MC."""
    t = res["table"]
    if t is None or t.empty:
        return pd.DataFrame()
    asked = pd.Timestamp(day).date()
    day = as_at(res, asked) or asked              # no count on the day asked: the last counted day (month to date stays visible)
    p = t[t.date <= day]
    g = p.groupby("code").agg(mc_in=("trfrom", "sum"), mc_out=("trto", "sum"), mc_usage=("usg", "sum"), sold=("sold", "sum"),
                              sold_cocktail=("sold_cocktail", "sum"), sold_staff=("sold_staff", "sum"))
    last = t[t.date == day].set_index("code")
    g = g.join(last[["article", "overgroup", "unit", "upb", "expected", "count", "var_day", "var_cum", "var_cum_btl"]])
    g.insert(0, "opening", [res["opening"].get(c, 0.0) for c in g.index])
    g["check"] = (g.opening + g.mc_in - g.mc_out - g.mc_usage - g.sold - g.expected).round(6)
    mc = res["mc"]
    mc = mc[(mc.date <= pd.Timestamp(day)) & mc.type.isin(["TRFROM", "TRTO", "USG"])] if mc is not None and len(mc) else mc
    docs = {}
    if mc is not None and len(mc):
        for code, grp in mc.sort_values("date").groupby("code"):
            docs[code] = "; ".join(f"{r.date:%d %b} {r.type} {r.qty:+g} {str(r.doc).split()[0]}" for r in grp.itertuples())
    g["mc_documents"] = [docs.get(c, "") for c in g.index]
    g["mc_lines"] = [len(docs.get(c, "").split("; ")) if docs.get(c) else 0 for c in g.index]
    # MC lines left out on purpose (masters.xlsx -> ExcludeDocs, e.g. the opening split): shown, not counted
    ex = res.get("excluded")
    ex = ex[pd.to_datetime(ex.date) <= pd.Timestamp(day)] if ex is not None and len(ex) else None
    exq, exd = {}, {}
    if ex is not None and len(ex):
        for code, grp in ex.sort_values("date").groupby("code"):
            exq[code] = float(grp.qty.sum())
            exd[code] = "; ".join(f"{pd.Timestamp(r.date):%d %b} {r.type} {r.qty:+g} {str(r.doc).split()[0]} (EXCLUDED)" for r in grp.itertuples())
    g["mc_excluded"] = [exq.get(c, 0.0) for c in g.index]
    g["mc_documents"] = [("; ".join(x for x in (docs.get(c, ""), exd.get(c, "")) if x)) for c in g.index]
    g = g.reset_index()
    cols = ["code", "article", "overgroup", "unit", "opening", "mc_in", "mc_out", "mc_usage", "sold", "sold_cocktail", "sold_staff",
            "expected", "count", "var_cum", "var_cum_btl", "mc_lines", "mc_excluded", "mc_documents", "check"]
    g = g[cols].sort_values("var_cum_btl", na_position="last")
    g.attrs["asof"] = day; g.attrs["asked"] = asked
    return g


def month_end(d):
    nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return nxt - dt.timedelta(days=1)

def compute_range(store, masters, bar, start, end):
    """Continuous tracking over several months. Each month is calculated from its own opening (the previous month's
    closing count), so the months join up; returns the daily table for all days and a month summary."""
    tables, months = [], []
    m = start.replace(day=1)
    while m <= end:
        upto = min(month_end(m), end)
        res = compute(store, masters, bar, upto)
        t = res["table"]
        if not t.empty:
            t = t[t.date >= max(start, m)].copy()
            t["month"] = m.strftime("%Y-%m")
            tables.append(t)
            last_counted = max(res["counted_days"]) if res["counted_days"] else None
            cum = t[t.date == last_counted]["var_cum_btl"].sum() if last_counted else float("nan")
            months.append(dict(month=m.strftime("%b %Y"), opening=res["opening_source"], counted_days=len(res["counted_days"]),
                               last_count=last_counted, variance_btl=cum, sales_kes=float(res["sales"].sum()) if len(res["sales"]) else 0.0))
        m = month_end(m) + dt.timedelta(days=1)
    t = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
    ms = pd.DataFrame(months)
    if not ms.empty:
        ms["running_total_btl"] = ms["variance_btl"].fillna(0).cumsum()
    return t, ms


def opening_split_check(store, masters, bar, day, first_days=5, min_articles=5, min_share=0.8):
    """MC documents early in the month whose quantities equal a bar's OPENING COUNT, article for article.
    That is the pattern of a stock split / opening transfer posted on MC after the physical move: the opening count
    already holds the stock, so counting the document again doubles it (one bar over, the other short).
    Returns one row per suspicious document that is not yet excluded."""
    start = pd.Timestamp(day).date().replace(day=1)
    end = start + dt.timedelta(days=first_days - 1)
    mc = store.q("SELECT bar, date, type, doc, code, qty FROM mc_lines WHERE date BETWEEN ? AND ?", str(start), str(end))
    if mc.empty:
        return pd.DataFrame()
    mc["num"] = mc.doc.astype(str).str.split().str[0]
    rows = []
    for (b, num), g in mc.groupby(["bar", "num"]):
        if masters.excluded(num, bar) or len(g.code.unique()) < min_articles:
            continue
        op = store.q("SELECT code, SUM(qty) qty FROM counts WHERE bar=? AND kind='Opening' AND date=? GROUP BY code", b, str(start))
        if op.empty:
            continue
        o = dict(zip(op.code, op.qty))
        q = g.groupby("code").qty.sum()
        same = sum(1 for c, v in q.items() if c in o and abs(abs(v) - o[c]) < 1e-6)
        if same / len(q) >= min_share:
            rows.append(dict(doc=num, bar_with_matching_opening=b, posted=str(g.date.min()), articles=len(q), equal_to_opening=same,
                             share=round(same / len(q), 2), type=", ".join(sorted(g.type.unique())), qty=float(q.abs().sum())))
    return pd.DataFrame(rows)


def history_with_total(a):
    """Article history rows (date, opening, trfrom, trto, usg, sold, expected, count, var_day, var_cum) plus a TOTAL row:
    opening, the month's movements added up, and the closing figures (expected and count of the last day shown,
    the day variances added up = the month-to-date variance at the last count)."""
    if a is None or a.empty:
        return a
    a = a.copy()
    num = lambda c: pd.to_numeric(a[c], errors="coerce")
    op = num("opening").dropna()
    cnt = num("count").dropna()
    cum = num("var_cum").dropna()
    tot = {"date": "TOTAL", "opening": float(op.iloc[0]) if len(op) else 0.0}
    closing = {"date", "opening", "expected", "count", "var_day", "var_cum"}
    for c in a.columns:                       # every movement / sales column is added up
        if c not in closing:
            tot[c] = float(num(c).fillna(0).sum())
    tot["expected"] = float(num("expected").iloc[-1]) if len(a) else None
    tot["count"] = float(cnt.iloc[-1]) if len(cnt) else None
    tot["var_day"] = float(num("var_day").dropna().sum()) if num("var_day").notna().any() else None
    tot["var_cum"] = float(cum.iloc[-1]) if len(cum) else None
    out = pd.concat([a.astype(object), pd.DataFrame([tot])], ignore_index=True)
    return out


def sales_breakdown(store, masters, bar, upto, code):
    """How POS sales took stock of one article, month to `upto`.
    Returns (daily, items, labels):
      daily  – per date: singles (tots, glasses or bottles sold one by one), bottles (whole bottles of a spirit sold, count),
               bottle_units (the same in MC units), cocktails, staff (staff drinks and staff cocktails), sold (= the report's sold)
      items  – per POS item: type, how sold, items sold, MC units per item, MC units
      labels – column titles suited to the article's unit (tots / bottles / glasses)."""
    from .loaders import usage_detail
    start = month_start(upto)
    upb = masters.upb(code)
    unit = str(masters.am.loc[code, "MC Unit"]) if code in masters.am.index else ""
    if store.org.bar_kind(bar) == "Warehouse":
        p = pd.DataFrame()
    else:
        p = pos_daily(store, bar, start, upto)
    rows = []
    for d, g in (p.groupby("date") if not p.empty else []):
        det, _ = usage_detail(g, masters)
        det = det[det.code == code]
        if len(det):
            det = det.assign(date=pd.Timestamp(d).date())
            rows.append(det)
    det = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["item", "line_type", "code", "source", "items", "per_item", "qty", "date"])

    spirit = upb > 1

    def how(r):
        if r.source in ("Cocktail", "Recipe"):
            return "cocktail"
        if r.source == "Staff Cocktail":
            return "staff cocktail"
        if r.source == "Staff":
            return "staff"
        if spirit:                                     # tots: a whole bottle (750ml, 1 litre…) or single tots
            return "bottle" if r.per_item >= upb * 0.9 else "single"
        return "single" if r.per_item < 1 - 1e-9 else "bottle"     # wines: glasses vs bottles; beers: bottles
    det["how"] = [how(r) for r in det.itertuples()] if len(det) else []
    labels = {"singles": "tots sold" if spirit else f"by the glass (in {unit.lower() or 'unit'}s)",
              "bottles": "bottles sold", "bottle_units": "tots in bottles sold" if spirit else f"{unit.lower() or 'unit'}s sold whole",
              "cocktails": "in recipes" if is_kitchen(store.org.bar_kind(bar)) else "in cocktails", "staff": "staff"}
    daily = pd.DataFrame()
    if len(det):
        f = lambda m_, col="qty": det[m_].groupby("date")[col].sum()
        daily = pd.DataFrame({"singles": f(det.how == "single"), "bottle_units": f(det.how == "bottle"),
                              "bottles": f(det.how == "bottle", "items"),                  # bottles actually sold, whatever their size
                              "cocktails": f(det.how == "cocktail"),
                              "staff": f(det.how.isin(["staff", "staff cocktail"]))}).fillna(0.0)
        daily["sold"] = daily[["singles", "bottle_units", "cocktails", "staff"]].sum(axis=1)
    labels["has_glass"] = (not spirit) and bool(len(det)) and bool((det.how == "single").any())
    if not spirit and not labels["has_glass"]:
        labels["bottle_units"] = f"{unit.lower() or 'unit'}s sold"          # beers etc.: just "bottles sold"
    items = pd.DataFrame()
    if len(det):
        items = det.groupby(["item", "line_type", "how"], as_index=False).agg(items_sold=("items", "sum"), per_item=("per_item", "first"), mc_units=("qty", "sum"))
        items = items.sort_values("mc_units", ascending=False)
        items.columns = ["POS item", "POS type", "how sold", "items sold", f"{unit or 'MC units'} per item", f"{unit or 'MC units'} total"]
    return daily, items, labels


def history_with_sales(a, daily, labels, spirit):
    """Article-history rows with the sold column split into tots / bottles / cocktails / staff (columns placed before 'sold')."""
    a = a.copy()
    if spirit:
        cols = ["singles", "bottles", "bottle_units", "cocktails", "staff"]
    else:                                              # wines: glasses (only when any were sold) and whole bottles; beers: bottles
        cols = (["singles"] if labels.get("has_glass") else []) + ["bottle_units", "cocktails", "staff"]
    for c in cols:
        a[c] = a["date"].map(daily[c]).fillna(0.0) if len(daily) and c in daily else 0.0
    pos = list(a.columns).index("sold")
    order = list(a.columns[:pos]) + cols + [c for c in a.columns[pos:] if c not in cols]
    a = a[order]
    return a.rename(columns={c: labels[c] for c in cols})
