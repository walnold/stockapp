"""Issue finder: worked out afresh from the stored data every time it is opened (nothing is typed in by hand).

1. Excluded documents (e.g. the opening split TM2610-00260): MC lines left out on purpose (masters.xlsx -> ExcludeDocs),
   and whether each line equals the receiving bar's opening count (the sign that it was already counted).
2. Timing swings: a variance of at least one bottle (equivalent) on one counted day, followed on the next counted day by
   the opposite variance of at least half the size, with an MC document on one of the two days. The stock moved (or
   arrived) on one day but MC carries the other date, or the delivery was posted before it reached the bar/count.
3. Back-dated MC documents: MC numbers documents in the order they are posted (TM2610-01749 is posted after
   TM2610-01700). A document whose date is several days earlier than the dates of the documents numbered around it was
   posted later and dated back. A second sign is kept by the app at each upload: a line that appears with a date that
   earlier uploads already covered ("BACK-DATED" in MC changes).
4. Count swings: the same short-then-over (or over-then-short) shape with no MC movement on either day – a miscount,
   a misread line, or the item counted on another line.
"""
import datetime as dt, re
import numpy as np
import pandas as pd
from . import engine

DOC_RE = re.compile(r"^\s*([A-Za-z]+)(\d{4})-(\d+)")


def _num(doc):
    m = DOC_RE.match(str(doc or ""))
    return (m.group(1).upper(), m.group(1).upper() + m.group(2) + "-" + m.group(3), int(m.group(3))) if m else (None, None, None)


# ------------------------------------------------------------------ 1. excluded documents
def excluded_lines(store, res):
    ex = res.get("excluded")
    if ex is None or not len(ex):
        return pd.DataFrame()
    bar, start = res["bar"], res["start"]
    op = store.q("SELECT code, SUM(qty) opening FROM counts WHERE bar=? AND kind='Opening' AND date=? GROUP BY code", bar, str(start))
    d = ex.copy()
    d["date"] = pd.to_datetime(d.date).dt.date
    d["document"] = d.doc.astype(str).str.split().str[0]
    t = res["table"]
    names = dict(zip(t.code, t.article)) if len(t) else {}
    d["article"] = d.code.map(names).fillna(d.get("article", ""))
    d = d.merge(op, on="code", how="left")
    d["equals this bar's opening count"] = np.where(d.qty > 0, (d.qty - d.opening.fillna(-1e9)).abs() < 1e-6, None)
    return d[["date", "document", "type", "code", "article", "qty", "opening", "equals this bar's opening count"]].sort_values(["document", "article"])


# ------------------------------------------------------------------ 2 + 4. swings
def swings(res, prices=None, from_day=None, min_ratio=0.5):
    """Pairs of consecutive counted days with opposite variances of at least one bottle (equivalent) each."""
    t = res["table"]
    if t is None or t.empty:
        return pd.DataFrame()
    mc = res.get("mc")
    t = t[t.var_day.notna()].copy()
    if from_day:
        t = t[t.date >= from_day]
    out = []
    for code, g in t.groupby("code"):
        g = g.sort_values("date")
        v = g.var_day.astype(float).values; d = list(g.date); upb = float(g.upb.iloc[0] or 1)
        price = float(prices.get(code, np.nan)) if prices is not None else np.nan
        for i in range(1, len(v)):
            a, b = v[i - 1], v[i]
            if np.sign(a) == np.sign(b) or min(abs(a), abs(b)) < upb or min(abs(a), abs(b)) / max(abs(a), abs(b)) < min_ratio:
                continue
            first = g.iloc[i - 1]
            docs = mc[(mc.code == code) & (mc.date.dt.date.isin([d[i - 1], d[i]])) & (mc.qty.abs() > 1e-9)] if mc is not None and len(mc) else pd.DataFrame()
            doc_txt = "; ".join(f"{r.date:%d %b} {r.type} {r.qty:+g} {str(r.doc).split()[0]}" for r in docs.itertuples()) if len(docs) else ""
            recv = float(first.trfrom or 0)
            if not len(docs):
                kind, why = "count swing", "No MC movement either day: miscount, misread line, or counted on another line – check both days' count sheets."
            elif recv > 0 and a < 0:
                kind, why = "timing", "Delivery posted on the first day but not in that day's count (counted the next day)."
            elif recv > 0 and a > 0:
                kind, why = "timing", "Stock was counted before the receipt was posted, or posted twice and reversed."
            else:
                kind, why = "timing", "Stock moved on one day but the MC document carries the other date (or it moved back without a document)."
            out.append(dict(kind=kind, code=code, article=g.article.iloc[0], unit=g.unit.iloc[0], first_day=d[i - 1], variance_1=a, next_day=d[i],
                            variance_2=b, left_after_both=a + b, btl_eq=min(abs(a), abs(b)) / upb,
                            kes_moved=min(abs(a), abs(b)) * price if price == price else np.nan, mc_documents=doc_txt, likely_cause=why))
    df = pd.DataFrame(out)
    if len(df):
        df = df.sort_values(["kes_moved", "btl_eq"], ascending=False, na_position="last")
    return df


# ------------------------------------------------------------------ 3. back-dated documents
def backdated(store, bars, month_start, month_end, min_days=3, window=80, masters=None):
    """Documents dated earlier than the documents numbered around them. Uses every MC line of the restaurant's bars for
    the month (and the month before, so documents at the start of the month have neighbours)."""
    if not bars:
        return pd.DataFrame()
    ph = ",".join("?" * len(bars))
    lo = (month_start - dt.timedelta(days=20))
    mc = store.q(f"SELECT bar, date, type, doc, code, article, qty FROM mc_lines WHERE bar IN ({ph}) AND date BETWEEN ? AND ?", *bars, str(lo), str(month_end))
    if mc.empty:
        return pd.DataFrame()
    p = mc.doc.map(_num)
    mc["series"] = [x[0] for x in p]; mc["document"] = [x[1] for x in p]; mc["serial"] = [x[2] for x in p]
    mc = mc.dropna(subset=["serial"])
    mc["date"] = pd.to_datetime(mc.date)
    docs = mc.groupby(["series", "document"]).agg(serial=("serial", "first"), dated=("date", "min"), bars=("bar", lambda x: ", ".join(sorted(set(x)))),
                                                   lines=("qty", "size")).reset_index()
    rows = []
    for ser, d in docs.groupby("series"):
        d = d.sort_values("serial")
        for r in d.itertuples():
            near = d[(d.serial >= r.serial - window) & (d.serial <= r.serial + window) & (d.document != r.document)]
            if len(near) < 3:
                continue
            posted = near.dated.median()
            lag = (posted - r.dated).days
            if lag >= min_days and month_start <= r.dated.date() <= month_end:
                rows.append(dict(document=r.document, dated=r.dated.date(), posted_about=posted.date(), days_late=lag, bars=r.bars, lines=r.lines, evidence="serial number"))
    out = pd.DataFrame(rows)
    # second sign: lines that appeared in an upload with a date that earlier uploads already covered. The delay is taken
    # from the serial numbers when they show it (an upload may be done days after the posting, so its date is not used
    # as the posting date); documents caught only this way are listed with the upload date as an upper limit.
    ch = store.q(f"SELECT bar, logged_at, date, doc, article FROM mc_changes WHERE change='BACK-DATED' AND bar IN ({ph}) AND date BETWEEN ? AND ?",
                 *bars, str(month_start), str(month_end))
    if len(ch):
        ch["document"] = ch.doc.map(lambda x: _num(x)[1])
        ch = ch[ch.document.isin(set(mc.document))]                     # still in MC (not a date-repair artefact)
        seen = set(ch.document)
        if len(out):
            out.loc[out.document.isin(seen), "evidence"] = "serial number + appeared in a later upload"
        only = ch[~ch.document.isin(set(out.document) if len(out) else set())]
        if len(only):
            late = only.groupby("document").agg(dated=("date", "min"), first_seen=("logged_at", "min"),
                                                bars=("bar", lambda x: ", ".join(sorted(set(x)))), lines=("article", "size")).reset_index()
            late["dated"] = pd.to_datetime(late.dated).dt.date
            late["posted_about"] = pd.to_datetime(late.first_seen).dt.date
            late["days_late"] = [(p - d).days for p, d in zip(late.posted_about, late.dated)]
            late = late[late.days_late >= min_days]
            late["evidence"] = "appeared in a later upload (posted by the upload date at the latest)"
            out = pd.concat([out, late[["document", "dated", "posted_about", "days_late", "bars", "lines", "evidence"]]], ignore_index=True)
    if out.empty:
        return out
    arts = mc.groupby("document").apply(lambda g: "; ".join(f"{a} {q:+g}" for a, q in zip(g.code.map(masters.name) if masters is not None else g.article, g.qty)
                                                                  if abs(q) > 1e-9)[:700], include_groups=False).rename("articles (qty)")
    out = out.merge(arts, left_on="document", right_index=True, how="left")
    return out.sort_values("days_late", ascending=False)


def run(store, masters, sel_bars, day, prices=None, from_day=None):
    """Everything for the restaurant's bars, month to date. sel_bars: [(bar_key, label)]."""
    start = day.replace(day=1)
    excl, sw = [], []
    for bar, label in sel_bars:
        res = engine.compute(store, masters, bar, day)
        e = excluded_lines(store, res)
        if len(e):
            e.insert(0, "bar", label); excl.append(e)
        s = swings(res, prices, from_day)
        if len(s):
            s.insert(0, "bar", label); sw.append(s)
    excl = pd.concat(excl, ignore_index=True) if excl else pd.DataFrame()
    sw = pd.concat(sw, ignore_index=True) if sw else pd.DataFrame()
    if len(sw):
        sw = sw.sort_values(["kes_moved", "btl_eq"], ascending=False, na_position="last")
    timing = sw[sw.kind == "timing"].drop(columns=["kind"]) if len(sw) else sw
    counting = sw[sw.kind == "count swing"].drop(columns=["kind", "mc_documents"]) if len(sw) else sw
    bd = backdated(store, [b for b, _ in sel_bars], start, day, masters=masters)
    return dict(excluded=excl, timing=timing, counting=counting, backdated=bd)
