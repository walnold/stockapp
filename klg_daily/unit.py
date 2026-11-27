"""Unit summary: all bars of a restaurant together, in KES.

Variances are valued at SELLING PRICE (as on the spot-check reports). The price of each article comes from
masters.xlsx -> ArticleMaster -> "Selling Price" (per MC unit) if filled in; otherwise from what the article actually
sold for on POS (customer sales, all bars of the restaurant, this month and the two before), grossed up from the POS
net amount by TAX_FACTOR (VAT 16% + catering levy 2% = 1.18, so a Tusker at KES 338.98 net shows at KES 400).
Ingredients that are never sold on their own (kitchen stock, garnishes) have neither, and are valued at their
"Unit Cost" (purchase cost per MC unit) instead."""
import datetime as dt
import pandas as pd
from . import engine
from .masters import norm

TAX_FACTOR = 1.18


def _months_back(day, n):
    m = day.replace(day=1); out = []
    for _ in range(n):
        out.append(m); m = (m - dt.timedelta(days=1)).replace(day=1)
    return out


def prices(store, masters, bars, day, lookback=3):
    """Selling price per MC unit, by article: DataFrame code, price, source."""
    amt, units = {}, {}
    for m0 in _months_back(day, lookback):
        upto = min(engine.month_end(m0), day)
        for b in bars:
            p = engine.pos_daily(store, b, m0, upto)
            if p.empty:
                continue
            p = p[p.line_type == "Customer"].groupby("item", as_index=False)[["qty", "amount"]].sum()
            for r in p.itertuples(index=False):
                hit = masters.posmap.get(("Customer", norm(r.item))) or masters.posmap.get(("Staff", norm(r.item)))
                if not hit or hit[0] is None or not hit[1] or r.qty <= 0 or r.amount <= 0:
                    continue
                c = masters.roll(hit[0])
                amt[c] = amt.get(c, 0.0) + r.amount; units[c] = units.get(c, 0.0) + r.qty * hit[1]
    pos = {c: amt[c] / units[c] * TAX_FACTOR for c in amt if units[c] > 0}
    rows = [(c, v, "POS sales") for c, v in pos.items()]
    col = "Selling Price" if "Selling Price" in masters.am.columns else None
    if col:
        for c, v in pd.to_numeric(masters.am[col], errors="coerce").dropna().items():
            rows = [r for r in rows if r[0] != c] + [(int(c), float(v), "masters.xlsx")]
    # ingredients that are never sold on their own (kitchen stock, cocktail garnishes): valued at their Unit Cost
    if "Unit Cost" in masters.am.columns:
        have = {r[0] for r in rows}
        for c, v in pd.to_numeric(masters.am["Unit Cost"], errors="coerce").dropna().items():
            if int(c) not in have and v > 0:
                rows.append((int(c), float(v), "unit cost (not sold on its own)"))
    return pd.DataFrame(rows, columns=["code", "price", "price_source"]).drop_duplicates("code", keep="last").set_index("code")


def unit_month(store, masters, bars, day, price):
    """Month of `day`, all bars. Returns dict:
       outlets  – one line per bar (as-at day, net / shortages / overs KES, sales, % of sales)
       articles – one line per bar and article (as-at variance, qty, KES, days short / over)
       daily    – per bar and counted day: day variance KES and month-to-date KES
       weekly   – per bar and week: variance KES (sum of day variances in the week)."""
    outs, arts, days = [], [], []
    for b, label, kind in bars:
        res = engine.compute(store, masters, b, day)
        t = res["table"]
        asof = engine.as_at(res, day)
        sales = float(res["sales"].sum()) * TAX_FACTOR if len(res["sales"]) else 0.0
        if t.empty or asof is None:
            outs.append(dict(outlet=label, type=kind, as_at=asof, net_kes=0.0, shortages_kes=0.0, overs_kes=0.0, sales_kes=sales,
                             counted_days=len(res["counted_days"]), unpriced=0)); continue
        t = t[t.date <= asof].copy()
        t["price"] = t.code.map(price["price"]) if len(price) else float("nan")
        t["day_kes"] = t.var_day.astype(float) * t.price
        t["cum_kes"] = t.var_cum.astype(float) * t.price
        a = t[t.date == asof].copy()
        a = a[a.var_cum.notna()]
        g = t[t.var_day.notna()].groupby("code").agg(days_short=("var_day", lambda s: int((s.astype(float) < -0.5).sum())),
                                                       days_over=("var_day", lambda s: int((s.astype(float) > 0.5).sum())))
        a = a.join(g, on="code")
        a["outlet"] = label
        arts.append(a[["outlet", "code", "article", "overgroup", "unit", "upb", "var_cum", "var_cum_btl", "price", "cum_kes", "days_short", "days_over"]])
        priced = a[a.price.notna()]
        outs.append(dict(outlet=label, type=kind, as_at=asof, net_kes=priced.cum_kes.sum(), shortages_kes=priced.loc[priced.cum_kes < 0, "cum_kes"].sum(),
                         overs_kes=priced.loc[priced.cum_kes > 0, "cum_kes"].sum(), sales_kes=sales, counted_days=len(res["counted_days"]),
                         unpriced=int((a.price.isna() & (a.var_cum.astype(float).abs() > 0.01)).sum())))
        cd = t[t.date.isin(res["counted_days"])].groupby("date").agg(day_kes=("day_kes", "sum"), mtd_kes=("cum_kes", "sum")).reset_index()
        cd["outlet"] = label
        days.append(cd)
    outlets = pd.DataFrame(outs)
    if len(outlets):
        tot = dict(outlet="Unit total", type="", as_at=None, net_kes=outlets.net_kes.sum(), shortages_kes=outlets.shortages_kes.sum(),
                   overs_kes=outlets.overs_kes.sum(), sales_kes=outlets.sales_kes.sum(), counted_days=None, unpriced=int(outlets.unpriced.sum()))
        outlets = pd.concat([outlets, pd.DataFrame([tot])], ignore_index=True)
        outlets["net_pct_sales"] = (outlets.net_kes / outlets.sales_kes.where(outlets.sales_kes > 0) * 100)
    articles = pd.concat(arts, ignore_index=True) if arts else pd.DataFrame()
    daily = pd.concat(days, ignore_index=True) if days else pd.DataFrame(columns=["date", "day_kes", "mtd_kes", "outlet"])
    weekly = pd.DataFrame()
    if len(daily):
        d = daily.copy(); d["date"] = pd.to_datetime(d.date)
        d["week_start"] = d.date - pd.to_timedelta(d.date.dt.weekday, unit="D")
        ms, me = pd.Timestamp(day.replace(day=1)), pd.Timestamp(engine.month_end(day))
        d["week"] = d.week_start.map(lambda w: f"{max(w, ms):%d %b} – {min(w + pd.Timedelta(days=6), me):%d %b}")
        weekly = d.pivot_table(index=["week_start", "week"], columns="outlet", values="day_kes", aggfunc="sum").fillna(0.0)
        weekly["Unit total"] = weekly.sum(axis=1)
        weekly = weekly.reset_index().sort_values("week_start").drop(columns="week_start").set_index("week")
        weekly["Unit cumulative"] = weekly["Unit total"].cumsum()
    return dict(outlets=outlets, articles=articles, daily=daily, weekly=weekly)


def major_articles(articles, threshold=2000.0, top=25):
    """Unit view of each article: KES by outlet, total, and whether outlets offset each other."""
    if articles is None or articles.empty:
        return pd.DataFrame()
    a = articles[articles.price.notna()]
    if a.empty:
        return pd.DataFrame()
    piv = a.pivot_table(index=["code", "article", "overgroup", "unit"], columns="outlet", values="cum_kes", aggfunc="sum").fillna(0.0)
    outlets = list(piv.columns)
    piv["Unit total"] = piv[outlets].sum(axis=1)
    piv["gross"] = piv[outlets].abs().sum(axis=1)
    q = a.pivot_table(index="code", values="var_cum_btl", aggfunc="sum")
    piv = piv.join(q.rename(columns={"var_cum_btl": "btl_eq"}), on="code")
    ds = a.groupby("code")[["days_short", "days_over"]].sum()
    piv = piv.join(ds, on="code")
    price = a.groupby("code").price.first()
    piv = piv.join(price, on="code")

    def why(r):
        neg = [o for o in outlets if r[o] <= -500]; pos = [o for o in outlets if r[o] >= 500]
        if neg and pos:
            return f"short at {', '.join(neg)}, over at {', '.join(pos)} – check transfers / postings between outlets"
        if r["days_short"] >= 3 and r["Unit total"] < 0:
            return f"short on {int(r['days_short'])} counted days – recurring"
        if r["days_over"] >= 3 and r["Unit total"] > 0:
            return f"over on {int(r['days_over'])} counted days – recurring"
        return ""
    piv["pattern"] = piv.apply(why, axis=1)
    piv = piv.reset_index()
    big = piv[(piv["Unit total"].abs() >= threshold) | (piv["gross"] >= 2 * threshold)]
    big = big.reindex(big["Unit total"].abs().sort_values(ascending=False).index).head(top)
    return big[["code", "article", "overgroup", "unit", "price"] + outlets + ["Unit total", "gross", "btl_eq", "days_short", "days_over", "pattern"]]


def trend(store, masters, bars, start, end, price):
    """One line per month and outlet: net, shortages, overs (KES) at the month's last count, sales KES; plus a per-article
    month pivot (KES)."""
    rows, arts = [], []
    m = start.replace(day=1)
    while m <= end:
        upto = min(engine.month_end(m), end)
        u = unit_month(store, masters, bars, upto, price)
        o = u["outlets"]
        if len(o):
            o = o.assign(month=m.strftime("%Y-%m")); rows.append(o)
        if len(u["articles"]):
            arts.append(u["articles"].assign(month=m.strftime("%Y-%m")))
        m = engine.month_end(m) + dt.timedelta(days=1)
    months = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    art = pd.concat(arts, ignore_index=True) if arts else pd.DataFrame()
    return months, art


def article_trend(art, top=15):
    if art is None or art.empty:
        return pd.DataFrame()
    a = art[art.price.notna()]
    piv = a.pivot_table(index=["code", "article"], columns="month", values="cum_kes", aggfunc="sum").fillna(0.0)
    piv["Total"] = piv.sum(axis=1)
    piv["months short"] = (piv.drop(columns="Total") < -500).sum(axis=1)
    return piv.reindex(piv["Total"].abs().sort_values(ascending=False).index).head(top)
