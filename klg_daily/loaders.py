"""Readers for the three daily inputs: stock count, MC movement export (month to date) and Symphony POS sales (month to date, end of day)."""
import datetime as dt
import re
import pandas as pd
from .masters import norm, clean_pos_name

DAY_SHEETS = {d: s for d, s in enumerate(
    ["1st","2nd","3rd"]+[f"{i}th" for i in range(4,21)]+["21st","22nd","23rd"]+[f"{i}th" for i in range(24,31)]+["31st"], start=1)}

# ---------------------------------------------------------------- counts
def _num(v):
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() in ("", "-"):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None

def read_count(path, masters, date=None, column="close", bar=None):
    """Returns (DataFrame[code, qty, name, note], list_of_unmatched_names).
    Accepts: (a) the KLG count sheet (columns 'MC Article No' ... 'Qty'), (b) the bar daily stock-take template
    (.xls/.xlsx with sheets 1st..31st; column C.Stock (Actual), or O. Stock with column='open'), (c) any sheet with
    'Article' and 'Qty'/'Count' columns. Quantities are converted to MC units."""
    xl = pd.ExcelFile(path)
    rows, unmatched = [], []
    if date is not None and DAY_SHEETS.get(date.day) in xl.sheet_names:          # bar daily template
        raw = xl.parse(DAY_SHEETS[date.day], header=None)
        hdr = next(i for i in range(10) if "article" in [norm(v) for v in raw.iloc[i].tolist()])
        cols = [norm(v) for v in raw.iloc[hdr].tolist()]
        ca = cols.index("article")
        cq = next(i for i, c in enumerate(cols) if c.startswith("c.stock")) if column == "close" else cols.index("o. stock")
        for r in raw.iloc[hdr + 1:].itertuples(index=False):
            name, unit, q = r[ca], r[ca + 1], _num(r[cq])
            if pd.isna(name) or pd.isna(unit) or q is None:
                continue
            rows.append((str(name), q))
    else:
        sheet = next((sn for sn in xl.sheet_names if bar and bar.lower() in sn.lower()), xl.sheet_names[0])
        raw = xl.parse(sheet, header=None)
        hdr = next((i for i in range(min(15, len(raw))) if any(norm(v) in ("mc article no", "article", "article name") for v in raw.iloc[i].tolist())), None)
        if hdr is None:
            raise ValueError("this is not a count sheet: no header row with 'MC Article No' or 'Article' was found "
                             "(an MC movement export goes in the MC box, a POS report in the POS box).")
        cols = [norm(v) for v in raw.iloc[hdr].tolist()]
        cno = cols.index("mc article no") if "mc article no" in cols else None
        cart = next((i for i, c in enumerate(cols) if c in ("article", "article name", "mc article")), None)
        cq = next(i for i, c in enumerate(cols) if c in ("qty", "quantity", "count", "o. stock", "c.stock", "c.stock (actual)", "closing", "qty (mc units)"))
        for r in raw.iloc[hdr + 1:].itertuples(index=False):
            q = _num(r[cq])
            if q is None:
                continue
            key = r[cno] if cno is not None and _num(r[cno]) is not None else (r[cart] if cart is not None else None)
            if key is None or (isinstance(key, float) and pd.isna(key)):
                continue
            if cno is not None and _num(r[cno]) is not None:
                rows.append((str(int(float(r[cno]))), q, True))       # count sheet: Qty already in MC units
            else:
                rows.append((str(key), q))
    out = {}
    for row in rows:
        key, q = row[0], row[1]
        mc_units = len(row) == 3
        code, fac = masters.resolve_count_name(key)
        if code is None:
            if norm(key) not in ("total",) and q:
                unmatched.append((key, q))
            continue
        out[code] = out.get(code, 0.0) + (q if mc_units else q / fac)
    df = pd.DataFrame([(c, q, masters.name(c)) for c, q in out.items()], columns=["code", "qty", "article"])
    return df, unmatched

# ---------------------------------------------------------------- MC movements
MC_TYPES = {  # every spelling seen or likely in MC exports -> the three movement types the engine uses
    "TRFROM": "TRFROM", "TRANSFERFROM": "TRFROM", "TRFFROM": "TRFROM", "TRIN": "TRFROM", "TRANSFERIN": "TRFROM",
    "RECEIPT": "TRFROM", "RECEIVING": "TRFROM", "REC": "TRFROM", "RCV": "TRFROM", "GRN": "TRFROM", "DIRECT": "TRFROM",
    "TRTO": "TRTO", "TRANSFERTO": "TRTO", "TRFTO": "TRTO", "TROUT": "TRTO", "TRANSFEROUT": "TRTO",
    "USG": "USG", "USAGE": "USG", "ISSUE": "USG", "CONSUMPTION": "USG", "WASTE": "USG", "WASTAGE": "USG", "BREAKAGE": "USG",
}

def mc_type(v):
    k = re.sub(r"[^A-Z]", "", str(v or "").upper())
    return MC_TYPES.get(k, k or "?")

def _doc_month(doc):
    """TM2610-00830 -> (2026, 10). MC document numbers carry the year and month they were posted in."""
    m = re.match(r"^\s*[A-Za-z]{1,4}(\d{2})(\d{2})-", str(doc))
    if m and 1 <= int(m.group(2)) <= 12:
        return 2000 + int(m.group(1)), int(m.group(2))
    return None

def _pdate(v):
    """MC dates come as 02-10-2026, 02/10/2026, 02.10.2026, 2026-10-02, real Excel dates or Excel serial numbers.
    Day/month dates are always read day first (02/10/2026 = 2 October)."""
    if v is None or (isinstance(v, float) and pd.isna(v)) or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (dt.datetime, dt.date, pd.Timestamp)):
        return pd.Timestamp(v).normalize()
    if isinstance(v, (int, float)):
        return (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(v))).normalize()   # Excel serial number
    t = str(v).strip().split(" ")[0].split("T")[0]
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%Y/%m/%d", "%d-%m-%y", "%d/%m/%y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return pd.Timestamp(dt.datetime.strptime(t, fmt))
        except ValueError:
            pass
    try:
        return pd.to_datetime(t, dayfirst=True).normalize()
    except Exception:
        raise ValueError(f"MC file: cannot read the date '{v}' – expected day/month/year")

def read_mc_checked(path, masters):
    """MC 'stock movement' export (sheet Data). Nothing is dropped silently.
    Returns (lines, unknown_articles, issues). lines: date, type, doc, counterparty, mc_code, code (rolled), article, qty.
    issues: one row per file line that was corrected or could not be used, with the reason and what was done."""
    xl = pd.ExcelFile(path)
    sheet = "Data" if "Data" in xl.sheet_names else xl.sheet_names[0]
    d = xl.parse(sheet)
    d.columns = [str(c).strip() for c in d.columns]
    need = ["Type", "Date", "Doc No.", "Article No.", "Article", "QTY"]
    miss = [c for c in need if c not in d.columns]
    if miss:
        raise ValueError(f"MC file: sheet '{sheet}' has no column(s) {', '.join(miss)}. Use the MC stock movement export.")
    issues, rows = [], []
    by_name = {norm(n): int(c) for c, n in masters.am["MC Article Name"].items()}
    raw_dates = d["Date"].map(_pdate)
    # the month the file is about: the month most document numbers carry, else the most common parsed month
    dm = d["Doc No."].map(_doc_month).dropna()
    file_month = dm.mode().iloc[0] if len(dm) else None
    if file_month is None and raw_dates.notna().any():
        mm = raw_dates.dropna().map(lambda x: (x.year, x.month))
        file_month = mm.mode().iloc[0]
    for i, r in d.iterrows():
        xlrow = i + 2                       # Excel row number (header is row 1)
        qty = pd.to_numeric(r.get("QTY"), errors="coerce")
        art = "" if pd.isna(r.get("Article")) else str(r.get("Article")).strip()
        doc = "" if pd.isna(r.get("Doc No.")) else str(r.get("Doc No.")).strip()
        typ_raw = r.get("Type")
        base = dict(row=xlrow, date=str(r.get("Date")), type=str(typ_raw).strip(), doc=doc, article=art, qty=None if pd.isna(qty) else float(qty))
        if pd.isna(qty) or (not art and pd.isna(r.get("Article No."))):
            if not pd.isna(qty) and qty != 0 and "total" not in (art + doc + str(typ_raw)).lower():
                issues.append({**base, "issue": "No article on the line", "action": "NOT USED"})
            continue                        # blank or total row
        # article number
        code_raw = pd.to_numeric(r.get("Article No."), errors="coerce")
        if pd.isna(code_raw):
            if norm(art) in by_name:
                code_raw = by_name[norm(art)]
                issues.append({**base, "issue": "Article No. blank", "action": f"Matched by name to {code_raw}"})
            else:
                issues.append({**base, "issue": "Article No. blank and name not in ArticleMaster", "action": "NOT USED"})
                continue
        mc_code = int(code_raw)
        if mc_code not in masters.am.index and norm(art) in by_name and by_name[norm(art)] != mc_code:
            issues.append({**base, "issue": f"Article No. {mc_code} not in ArticleMaster", "action": f"Matched by name to {by_name[norm(art)]}"})
            mc_code = by_name[norm(art)]
        # type
        typ = mc_type(typ_raw)
        if typ not in ("TRFROM", "TRTO", "USG"):
            issues.append({**base, "issue": f"Movement type '{str(typ_raw).strip()}' not recognised", "action": "Kept, NOT in expected stock – add it to MC_TYPES or tell the analyst"})
        elif norm(typ_raw).replace(" ", "") != typ.lower():
            pass                            # just a spelling variant (e.g. ' TRFROM ') – nothing to report
        # date
        dte = raw_dates.iloc[i]
        if dte is None or pd.isna(dte):
            dte = None
            for j in range(i - 1, -1, -1):  # continuation line of the same document: take the date from the line above
                if str(d.at[j, "Doc No."]).strip() == doc and raw_dates.iloc[j] is not None and not pd.isna(raw_dates.iloc[j]):
                    dte = raw_dates.iloc[j]; break
            if dte is None:
                issues.append({**base, "issue": "Date blank", "action": "NOT USED"}); continue
            issues.append({**base, "issue": "Date blank", "action": "Took the date of the line above (same document)"})
        want = _doc_month(doc) or file_month
        if want and (dte.year, dte.month) != tuple(want) and dte.day <= 12:
            try:
                sw = pd.Timestamp(year=dte.year, month=dte.day, day=dte.month)
            except ValueError:
                sw = None
            if sw is not None and (sw.year, sw.month) == tuple(want):
                issues.append({**base, "issue": f"Date read as {dte:%d %b %Y} – day and month swapped (Excel saved it month-first)", "action": f"Corrected to {sw:%d %b %Y}"})
                dte = sw
        if want and (dte.year, dte.month) != tuple(want):
            issues.append({**base, "issue": f"Date {dte:%d %b %Y} is outside {dt.date(want[0], want[1], 1):%B %Y}", "action": "Kept under its own date – it will not show in this month's report"})
        q = float(qty)
        if typ in ("TRTO", "USG") and q > 0:
            issues.append({**base, "issue": f"{typ} with a positive quantity", "action": f"Taken as {-q:g} (stock leaving the bar)"})
            q = -q
        rows.append((dte, typ, doc, str(r.get("Cost Center/Store", "") if not pd.isna(r.get("Cost Center/Store", "")) else "").strip(), mc_code, art, q))
    out = pd.DataFrame(rows, columns=["date", "type", "doc", "counterparty", "mc_code", "article", "qty"])
    out["date"] = pd.to_datetime(out["date"])
    out["code"] = out["mc_code"].map(masters.roll) if len(out) else pd.Series(dtype=int)
    unknown = sorted(set(out.loc[~out["mc_code"].isin(masters.am.index), "article"]))
    for a in unknown:
        issues.append(dict(row=None, date="", type="", doc="", article=a, qty=float(out.loc[out.article == a, "qty"].sum()),
                           issue="Article not in ArticleMaster", action="Kept and reported as NOT IN MASTER – add it to ArticleMaster"))
    iss = pd.DataFrame(issues, columns=["row", "date", "type", "doc", "article", "qty", "issue", "action"])
    sw = iss.issue.str.contains("day and month swapped", regex=False)
    if sw.sum() > 5:                        # many swapped dates: one summary line per date instead of one per line
        grp = iss[sw].groupby(["issue", "action"]).agg(row=("row", "min"), qty=("qty", "size")).reset_index()
        summ = pd.DataFrame(dict(row=grp.row, date="", type="", doc="", article=grp.qty.map(lambda n: f"{n} lines"), qty=None, issue=grp.issue, action=grp.action))
        iss = pd.concat([summ, iss[~sw]], ignore_index=True)
    out = out[["date", "type", "doc", "counterparty", "mc_code", "code", "article", "qty"]]
    out.attrs["file_lines"] = int(d["QTY"].notna().sum())
    return out, unknown, iss

def read_mc(path, masters):
    """Backwards-compatible: (lines, unknown_articles)."""
    lines, unknown, _ = read_mc_checked(path, masters)
    return lines, unknown

# ---------------------------------------------------------------- POS
def read_pos(path, masters, kind="Standard"):
    """Symphony sales report (month to date). Returns item lines: item, line type (Customer/Staff/Cocktail), over, sub, qty, amount.
    A bar reads the bar over-groups (Spirits, Beers …); a Kitchen outlet reads the food over-groups (POSConfig)."""
    groups = masters.kitchen_over if kind == "Kitchen" else masters.bar_over
    raw = pd.read_excel(path, header=None)
    hdr = next(i for i in range(5) if "name" in [norm(v) for v in raw.iloc[i].tolist()])
    cols = [norm(v) for v in raw.iloc[hdr].tolist()]
    cn, cq = cols.index("name"), cols.index("quantity sold")
    ca = cols.index("sales net vat") if "sales net vat" in cols else None
    cur_o = cur_s = ""
    agg = {}
    for r in raw.iloc[hdr + 1:].itertuples(index=False):
        nm = " ".join(str(r[cn]).split()) if not pd.isna(r[cn]) else ""
        k = norm(nm)
        if not k or k == "total":
            continue
        if k in masters.all_over:
            if k == norm(cur_o) and cur_s == "":
                cur_s = nm
            else:
                cur_o, cur_s = nm, ""
            continue
        if k in masters.subs:
            cur_s = nm
            continue
        if norm(cur_o) not in groups or _num(r[cq]) is None:
            continue
        if any(k.startswith(e) for e in masters.skip):
            continue
        item = clean_pos_name(nm)
        typ = masters.subs.get(norm(cur_s), "Customer")
        key = (item, typ, cur_o, cur_s)
        a = agg.setdefault(key, [0.0, 0.0])
        a[0] += _num(r[cq]) or 0
        a[1] += (_num(r[ca]) or 0) if ca is not None else 0
    return pd.DataFrame([(i, t, o, s, q, amt) for (i, t, o, s), (q, amt) in agg.items()],
                        columns=["item", "line_type", "over", "sub", "qty", "amount"])

def usage_detail(lines, masters):
    """POS item lines -> one row per POS item and MC article it uses: item, line_type, code (rolled), source
    (Customer / Staff / Cocktail / Staff Cocktail / Recipe – a menu item such as a dish, sold on a customer line), items (POS quantity), per_item (MC units per item), qty (MC units).
    Returns (detail DataFrame, unmapped list). explode_usage adds these rows up, so the two always agree."""
    rows, unmapped = [], []
    for r in lines.itertuples(index=False):
        rn = masters.aliases.get(norm(r.item), r.item)
        has_recipe = norm(rn) in masters.recipes
        if r.line_type == "Cocktail" or (r.line_type == "Staff" and has_recipe):
            src = "Cocktail" if r.line_type == "Cocktail" else "Staff Cocktail"
            if not has_recipe:
                unmapped.append((r.item, "no recipe", r.qty)); continue
            for code, q in masters.recipes[norm(rn)]:
                rows.append((r.item, r.line_type, masters.roll(code), src, r.qty, q, r.qty * q))
        else:
            who = "Staff" if r.line_type == "Staff" else "Customer"
            hit = masters.posmap.get((who, norm(r.item))) or masters.posmap.get(("Customer" if who == "Staff" else "Staff", norm(r.item)))
            if (not hit or hit[0] is None) and has_recipe:          # a menu item (food) sold on a customer line: its recipe
                if not masters.recipes[norm(rn)]:
                    unmapped.append((r.item, "recipe has no usable ingredient lines", r.qty)); continue
                for code, q in masters.recipes[norm(rn)]:
                    rows.append((r.item, r.line_type, masters.roll(code), "Recipe", r.qty, q, r.qty * q))
                continue
            if not hit or hit[0] is None:
                unmapped.append((r.item, "no POS map", r.qty)); continue
            rows.append((r.item, r.line_type, masters.roll(hit[0]), who, r.qty, hit[1], r.qty * hit[1]))
    df = pd.DataFrame(rows, columns=["item", "line_type", "code", "source", "items", "per_item", "qty"])
    return df, unmapped


def explode_usage(lines, masters):
    """POS item lines -> usage per MC code (rolled). Returns (usage DataFrame, unmapped list)."""
    d, unmapped = usage_detail(lines, masters)
    if d.empty:
        return pd.DataFrame(columns=["code", "source", "qty"]), unmapped
    df = d.groupby(["code", "source"], as_index=False, sort=False)["qty"].sum()
    return df[["code", "source", "qty"]], unmapped
