"""Possible explanations for each variance – evidence-based pointers to where to look, not conclusions.

For every article with a day variance of at least `threshold` bottle equivalents, the evidence in the data is tested
against known variance sources, each test giving a likely cause, a confidence and the evidence behind it:

  receipt not at bar     MC received stock today but the count did not move
  receipt posted late    over today, MC receipt for the same quantity posted on a later day
  receipt posted early   short on the receipt day, back the next day
  moved between bars     the opposite variance at another bar of the same restaurant the same day
  left without a sale    count fell with nothing sold, received or transferred
  sold beyond record     sales without stock on record (receipt missing or late)
  count error / swing    reverses on the next (or previous) count
  whole bottle           a tot variance equal to whole bottles
  matches an MC document variance equal to an MC document quantity on another day
  recipe                 most usage comes from cocktail recipes
  unmapped POS item      a POS item with a similar name was sold but not deducted
  keg not read           draught with no reading
  over-pouring / unrung  short against normal sales with no other explanation
"""
import re
import pandas as pd
from .masters import norm

CONF = {"high": 3, "medium": 2, "low": 1}

def _near(a, b, tol_abs=1.0, tol_rel=0.25):
    return abs(a - b) <= max(tol_abs, tol_rel * max(abs(a), abs(b)))

def _counted(t, code):
    s = t[(t.code == code)].dropna(subset=["count"]).sort_values("date")
    return s

def explain_bar(res, sibling=None, threshold=1.0, days=None, entered=None):
    """res: engine.compute(...) result for the month (ideally up to the last date with data, so the next day is visible).
    sibling: {bar_label: res} for the other bars of the same restaurant.
    Returns DataFrame: date, code, article, unit, var_day, var_day_btl, cause, confidence, evidence, check, other_causes."""
    t = res["table"]
    if t is None or t.empty:
        return pd.DataFrame()
    mc = res["mc"].copy()
    counted = res["counted_days"]
    sales = res["sales"]
    unmapped = res.get("unmapped", [])
    sib = sibling or {}
    entered = entered or {}          # {date: set of codes actually written on that day's count}
    out = []
    kitchen = res.get("kind") in ("Kitchen", "Event Kitchen")        # food store: no kegs; usage comes from dish recipes
    want = set(days) if days else set(counted)
    for day in [d for d in counted if d in want]:
        i = counted.index(day)
        prev_day = counted[i - 1] if i > 0 else None
        next_day = counted[i + 1] if i + 1 < len(counted) else None
        d = t[(t.date == day) & t.var_day_btl.notna() & (t.var_day_btl.abs() >= threshold)]
        day_sales = float(sales.get(pd.Timestamp(day), 0.0)) if len(sales) else 0.0
        for r in d.itertuples():
            cands = []
            v, vb, unit, upb = float(r.var_day), float(r.var_day_btl), r.unit, float(r.upb or 1)
            def add(cause, conf, evidence, check):
                cands.append(dict(cause=cause, confidence=conf, evidence=evidence, check=check))
            hist = t[t.code == r.code].set_index("date")
            pv = hist.loc[prev_day, "var_day"] if prev_day in hist.index else None
            nv = hist.loc[next_day, "var_day"] if next_day in hist.index else None
            prev_count = hist.loc[prev_day, "count"] if prev_day in hist.index else None
            m_code = mc[mc.code == r.code]
            m_today = m_code[m_code.date == pd.Timestamp(day)]
            # 1 keg not read
            if not kitchen and str(unit).lower().startswith(("lit", "liter", "litre")) and (hist["count"].fillna(0) == 0).all():
                add("Keg not read", "high", f"No keg reading on any day; expected {r.expected:g} {unit}.",
                    "Take daily keg readings (dipstick or weight) – this is a missing reading, not a loss.")
            # 1b blank on today's count sheet (a blank line is read as zero)
            if r.count == 0 and day in entered and r.code not in entered[day] and prev_count is not None and pd.notna(prev_count) and prev_count > 0:
                add("Blank on today's count sheet (read as zero)", "high",
                    f"{prev_count:g} on {prev_day:%d %b}; no line for it on today's count, so it is taken as 0.",
                    "Was it counted? If the stock is there, add it to the count and re-upload the day; if not, it is a real shortage.")
            # 2 receipt not at bar
            if r.trfrom >= 5 and v <= -0.8 * r.trfrom:
                docs = ", ".join(sorted(set(m_today.loc[m_today.type == "TRFROM", "doc"].str.split().str[0])))
                add("MC receipt not at the bar", "high", f"MC received {r.trfrom:g} today ({docs}) but the count moved by {v + r.trfrom:+g}.",
                    "Check the delivery: did the goods reach this bar? If they arrived later or went elsewhere, correct the MC transfer.")
            # 3 receipt posted early (short on receipt day, back next day)
            if r.trfrom > 0 and v < 0 and nv is not None and nv > 0 and _near(-v, nv):
                add("MC receipt posted before the goods arrived", "high",
                    f"Short {v:+g} on the day MC received {r.trfrom:g}; {nv:+g} on the next count ({next_day:%d %b}).",
                    "Post MC receipts on the day the bar signs for the goods.")
            # 4 receipt posted late (over today, MC receipt later)
            if v > 0:
                later = m_code[(m_code.type == "TRFROM") & (m_code.date > pd.Timestamp(day))]
                for q_date, grp in later.groupby("date"):
                    q = grp.qty.sum()
                    if q >= 1 and _near(v, q, tol_abs=0.5, tol_rel=0.3):
                        gap = (q_date.date() - day).days
                        add("Goods arrived before the MC receipt", "high" if gap <= 3 else "medium",
                            f"Over {v:+g} today; MC receipt of {q:g} posted {gap} day{'s' if gap > 1 else ''} later, on {q_date:%d %b} ({', '.join(sorted(set(grp.doc.str.split().str[0])))}).",
                            "Post the receipt on the day the goods arrive.")
                        break
            # 5 moved between bars (mirror at a sibling bar)
            for sname, sres in sib.items():
                st_ = sres["table"]
                if st_ is None or st_.empty:
                    continue
                srow = st_[(st_.code == r.code) & (st_.date == day)]
                if len(srow) and pd.notna(srow.var_day.iloc[0]):
                    sv = float(srow.var_day.iloc[0])
                    if sv * v < 0 and _near(abs(v), abs(sv), tol_abs=1.0, tol_rel=0.35):
                        add("Moved between bars without an MC transfer", "high",
                            f"{sname} is {sv:+g} on the same article the same day (net {v + sv:+g}).",
                            "Raise an MC transfer for every crate or bottle passed between the bars, the same day.")
            # 6 left the bar without a sale
            blank = r.count == 0 and day in entered and r.code not in entered[day]
            if v < 0 and not blank and r.sold == 0 and r.trfrom == 0 and r.trto == 0 and r.usg == 0 and prev_count is not None and pd.notna(prev_count):
                conf = "high" if day_sales < 10000 else "medium"
                add("Stock left the bar without a sale or transfer", conf,
                    f"Count {prev_count:g} → {r.count:g} with nothing sold, received or transferred" + (f"; bar sales only KES {day_sales:,.0f}" if day_sales < 10000 else "") + ".",
                    "Ask who removed it (breakage, staff drinks not rung, moved to another bar, theft); check the store lock-up.")
            # 7 sold beyond record
            if r.expected < -0.5:
                add("Sold more than the stock on record", "medium",
                    f"Expected stock is {r.expected:g}: sales exceed opening plus MC receipts.",
                    "Find the missing or late MC receipt (supplier drop or transfer from the other bar).")
            # 8a the previous or next count left this line blank (read as zero) – that day is the error, not today
            prev_blank = prev_day in entered and r.code not in entered[prev_day] and prev_count is not None and pd.notna(prev_count) and prev_count == 0
            if prev_blank and v > 0:
                add(f"Blank on the {prev_day:%d %b} count (read as zero)", "high",
                    f"No line on the {prev_day:%d %b} count, so {prev_day:%d %b} showed {pv:+g}; today's count restores it ({v:+g}).",
                    f"Nothing missing – complete the {prev_day:%d %b} count (re-upload the day) to clear both variances.")
            # 8b far from expected – a misread or shifted line on the count sheet
            if abs(v) >= 10 and r.expected > 0 and abs(v) >= 0.5 * max(r.expected, r.count or 0) and r.trfrom == 0 and not prev_blank:
                near_rcpt = m_code[(m_code.type == "TRFROM") & ((m_code.date - pd.Timestamp(day)).abs() <= pd.Timedelta(days=2))]
                if near_rcpt.empty:
                    add("Count far from expected – possible misread or shifted line", "medium",
                        f"Counted {r.count:g} against expected {r.expected:g} with no receipt within two days.",
                        "Check this line on the count sheet (and the OCR reading): a figure written on the neighbouring line, or a misread digit.")
            # 8 swing / count error
            if prev_blank:
                pass
            elif pv is not None and pd.notna(pv) and pv * v < 0 and _near(abs(v), abs(pv), tol_abs=1.0, tol_rel=0.3):
                add("Counting error on one of the two days", "medium", f"{pv:+g} on {prev_day:%d %b}, then {v:+g} today – the two cancel.",
                    "Recount; agree one storage point and count order for this item.")
            elif nv is not None and pd.notna(nv) and nv * v < 0 and _near(abs(v), abs(nv), tol_abs=1.0, tol_rel=0.3):
                add("Counting error (reverses on the next count)", "medium", f"{v:+g} today, then {nv:+g} on {next_day:%d %b}.",
                    "Recount; check the sheet for a misread or overwritten figure.")
            # 9 whole bottle(s)
            if str(unit).lower() == "tot" and upb > 1:
                nb = round(abs(v) / upb)
                if nb >= 1 and abs(abs(v) - nb * upb) <= 1:
                    add(f"{nb} whole bottle{'s' if nb > 1 else ''}", "medium",
                        f"{v:+g} tots ≈ {'+' if v > 0 else '-'}{nb} × {upb:g}-tot bottle.",
                        "A full bottle counted in the wrong place, moved between bars, or missing – check the shelf and back store.")
            # 10 equals an MC document quantity on another day
            for doc, grp in m_code[m_code.date != pd.Timestamp(day)].groupby("doc"):
                q = grp.qty.sum()
                if abs(q) >= 2 and abs(abs(v) - abs(q)) < 0.01:
                    add("Matches an MC document", "medium", f"Variance equals {doc.split()[0]} ({q:+g}, {grp.date.iloc[0]:%d %b}).",
                        "Check that document – posted twice, to the wrong bar, or for goods that did not move.")
                    break
            # 11 recipe-driven
            if r.sold > 0 and r.sold_cocktail / r.sold >= 0.5:
                add("Recipe quantity" if kitchen else "Cocktail recipe quantity", "low" if abs(vb) < 2 else "medium",
                    f"{r.sold_cocktail / r.sold:.0%} of today's usage comes from {'dish' if kitchen else 'cocktail'} recipes ({r.sold_cocktail:g} of {r.sold:g}).",
                    "Check the recipe quantity for this ingredient " + ("(overstated)" if v > 0 else "(understated or over-pouring)") + ".")
            # 12 unmapped POS item with a similar name
            if v > 0 and unmapped:
                words = [w for w in norm(r.article).split() if len(w) > 3 and not w.endswith("ml")][:2]
                hits = [u for u in unmapped if u[0] == day and words and all(w in norm(u[1]) for w in words[:1])]
                if hits:
                    add("POS item not mapped – sales not deducted", "medium", "Unmapped today: " + ", ".join(f"{h[1]} ({h[3]:g})" for h in hits[:3]) + ".",
                        "Map the POS item on masters.xlsx → POSMap.")
            # 13 fallback
            if not cands:
                if v < 0 and r.sold > 0:
                    add("Short against sales", "low", f"Sold {r.sold:g} today; counted {r.count:g} against expected {r.expected:g}.",
                        "Over-pouring, drinks not rung up, free drinks, or theft – check voids and the shift on duty.")
                elif v > 0:
                    add("Stock found without a receipt", "low", f"Counted {r.count:g} against expected {r.expected:g}; no MC receipt today.",
                        "A supplier drop or transfer not posted in MC, or yesterday's count was short.")
                else:
                    add("Not explained by the data", "low", "", "Recount and check the sheet.")
            cands.sort(key=lambda c: -CONF[c["confidence"]])
            top = cands[0]
            rec = ""
            if pv is not None and pd.notna(pv) and pv * v > 0 and abs(pv / upb) >= threshold:
                rec = f" Also {'short' if v < 0 else 'over'} on {prev_day:%d %b} ({pv:+g})."
            out.append(dict(date=day, code=r.code, article=r.article, unit=unit, var_day=round(v, 2), var_day_btl=round(vb, 2),
                            cause=top["cause"], confidence=top["confidence"], evidence=top["evidence"] + rec, check=top["check"],
                            other_causes="; ".join(f"{c['cause']} ({c['confidence']})" for c in cands[1:])))
    return pd.DataFrame(out)

def explain_for_day(store, masters_for, bar, day, threshold=1.0):
    """Convenience: computes this bar (month up to its last data, so the next day is visible) and its sibling bars."""
    from . import engine
    org = store.org
    rest = org.restaurant_of(bar)
    last = store.q("SELECT MAX(d) d FROM (SELECT MAX(date) d FROM counts WHERE bar=? UNION SELECT MAX(asof) FROM pos_mtd WHERE bar=?) AS x", bar, bar).d.iloc[0]
    end = engine.month_end(day)
    upto = min(end, pd.Timestamp(last).date()) if last else day
    upto = max(upto, day)
    m = masters_for(rest)
    res = engine.compute(store, m, bar, upto)
    sib = {}
    for k in org.bars(rest).bar_key:
        if k != bar:
            sib[org.bar_name(k)] = engine.compute(store, m, k, upto)
    ent = store.q("SELECT date, code FROM counts WHERE bar=? AND kind IN ('Daily','Spot') AND date BETWEEN ? AND ?", bar, str(day.replace(day=1)), str(upto))
    entered = {pd.Timestamp(d).date(): set(g.code.astype(int)) for d, g in ent.groupby("date")}
    return explain_bar(res, sib, threshold, days=[day], entered=entered), res, sib
