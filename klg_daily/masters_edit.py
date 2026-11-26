"""Changes to masters.xlsx from the web app: inventory articles, POS map, count-sheet names, cocktail recipes.

Every change first copies masters.xlsx to data/masters_backup/, then writes the workbook to a temporary file and
swaps it in, so a failed save never leaves a half-written file. Formatting and the other sheets are kept.
If the file is open in Excel on Windows the save fails with a clear message."""
import datetime as dt, os, shutil, tempfile
import openpyxl
import pandas as pd
from .masters import norm

ARTICLE_COLS = ["MC Article No", "MC Article Name", "MC Unit", "Overgroup", "Subgroup", "Counted", "Units per Bottle", "Active", "Note", "Report As"]
POSMAP_COLS = ["MC Article No", "POS Name", "Source", "Qty per Item Sold", "Note"]
RECIPE_COLS = ["Cocktail", "Ingredient (as in recipe)", "MC Article No", "Recipe Unit", "Recipe Qty", "Conversion"]
COUNTNAME_COLS = ["Count Sheet Name", "MC Article No", "Count units per MC unit", "Count Unit"]
ALIAS_COLS = ["POS Name", "Use Recipe"]


class MastersLocked(RuntimeError):
    pass


def backup(path):
    folder = os.path.join(os.path.dirname(path), "masters_backup")
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, f"{os.path.splitext(os.path.basename(path))[0]}_{dt.datetime.now():%Y%m%d_%H%M%S_%f}.xlsx")
    shutil.copy2(path, dst)
    return dst


def _open(path):
    return openpyxl.load_workbook(path)


def _save(wb, path):
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=os.path.dirname(path)); os.close(fd)
    try:
        wb.save(tmp)
        try:
            os.replace(tmp, path)
        except PermissionError:
            raise MastersLocked(f"{os.path.basename(path)} is open in another program (Excel?). Close it and try again.")
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _headers(ws, wanted=None):
    """{header: column index (1-based)}; adds any wanted header that is missing at the end of row 1."""
    h = {}
    for c in range(1, ws.max_column + 1):
        v = ws.cell(1, c).value
        if v is not None and str(v).strip():
            h[str(v).strip()] = c
    for w in wanted or []:
        if w not in h:
            c = max(h.values(), default=0) + 1
            ws.cell(1, c, w); h[w] = c
    return h


def _rows(ws, h):
    """[(row number, {header: value})] for every non-empty data row."""
    out = []
    for r in range(2, ws.max_row + 1):
        d = {k: ws.cell(r, c).value for k, c in h.items()}
        if any(v is not None and str(v).strip() != "" for v in d.values()):
            out.append((r, d))
    return out


def _num(v):
    if v is None or str(v).strip() == "":
        return None
    f = float(str(v).replace(",", ""))
    return int(f) if f.is_integer() else f


def _same_code(a, b):
    try:
        return int(float(a)) == int(float(b))
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ articles
def upsert_article(path, rec):
    """rec: dict with ARTICLE_COLS keys (and optionally 'Selling Price'). Returns 'added' or 'updated'."""
    code = _num(rec.get("MC Article No"))
    if not code or not str(rec.get("MC Article Name") or "").strip():
        raise ValueError("MC Article No and MC Article Name are required")
    rec = dict(rec); rec["MC Article No"] = int(code)
    for k in ("Units per Bottle", "Report As", "Selling Price"):
        if k in rec:
            rec[k] = _num(rec[k])
    backup(path)
    wb = _open(path); ws = wb["ArticleMaster"]
    h = _headers(ws, ARTICLE_COLS + (["Selling Price"] if rec.get("Selling Price") not in (None, "") else []))
    hit = next((r for r, d in _rows(ws, h) if _same_code(d.get("MC Article No"), code)), None)
    row = hit or ws.max_row + 1
    for k, v in rec.items():
        if k in h and (hit is None or v is not None):
            ws.cell(row, h[k], v)
    _save(wb, path)
    return "updated" if hit else "added"


# ------------------------------------------------------------------ POS map
def upsert_posmap(path, pos_name, code, qty, sources=("Customer", "Staff"), note=""):
    """Maps a POS item to an MC article for each source (Customer / Staff). Returns the number of lines added/updated."""
    if not str(pos_name or "").strip():
        raise ValueError("POS name is required")
    code = _num(code); qty = _num(qty)
    if not code or not qty:
        raise ValueError("MC Article No and Qty per item sold are required")
    backup(path)
    wb = _open(path); ws = wb["POSMap"]
    h = _headers(ws, POSMAP_COLS)
    rows = _rows(ws, h); n = 0
    for src in sources:
        hit = next((r for r, d in rows if norm(d.get("POS Name")) == norm(pos_name) and str(d.get("Source") or "").strip() == src), None)
        row = hit or ws.max_row + 1
        for k, v in {"MC Article No": int(code), "POS Name": pos_name.strip(), "Source": src, "Qty per Item Sold": qty, "Note": note or None}.items():
            ws.cell(row, h[k], v)
        n += 1
    _save(wb, path)
    return n


def delete_posmap(path, pos_name, source=None):
    backup(path)
    wb = _open(path); ws = wb["POSMap"]; h = _headers(ws)
    gone = [r for r, d in _rows(ws, h) if norm(d.get("POS Name")) == norm(pos_name) and (source is None or str(d.get("Source")).strip() == source)]
    for r in sorted(gone, reverse=True):
        ws.delete_rows(r)
    _save(wb, path)
    return len(gone)


# ------------------------------------------------------------------ count-sheet names
def upsert_countname(path, name, code, per_unit=1, unit=""):
    if not str(name or "").strip():
        raise ValueError("count-sheet name is required")
    code = _num(code)
    if not code:
        raise ValueError("MC Article No is required")
    backup(path)
    wb = _open(path); ws = wb["CountNames"]; h = _headers(ws, COUNTNAME_COLS)
    hit = next((r for r, d in _rows(ws, h) if norm(d.get("Count Sheet Name")) == norm(name)), None)
    row = hit or ws.max_row + 1
    for k, v in {"Count Sheet Name": name.strip(), "MC Article No": int(code), "Count units per MC unit": _num(per_unit) or 1, "Count Unit": unit or None}.items():
        ws.cell(row, h[k], v)
    _save(wb, path)
    return "updated" if hit else "added"


# ------------------------------------------------------------------ recipes
def recipes(path):
    """DataFrame of every recipe line (with the sheet row number)."""
    wb = openpyxl.load_workbook(path, read_only=True)
    ws = wb["Recipes"]
    it = ws.iter_rows(values_only=True)
    head = [str(x).strip() if x is not None else "" for x in next(it)]
    df = pd.DataFrame([r for r in it if any(v is not None and str(v).strip() for v in r)], columns=head)
    wb.close()
    return df


def save_recipe(path, cocktail, lines, old_name=None):
    """Replaces every line of `cocktail` (or `old_name` when it is being renamed) with `lines`
    (list of dicts: ingredient, code, unit, qty, conversion). Returns (removed, added)."""
    cocktail = str(cocktail or "").strip()
    if not cocktail:
        raise ValueError("cocktail name is required")
    clean = []
    for ln in lines:
        code, qty, conv = _num(ln.get("code")), _num(ln.get("qty")), _num(ln.get("conversion"))
        if not code and not str(ln.get("ingredient") or "").strip():
            continue                                   # empty line in the form
        if not code:
            raise ValueError(f"{ln.get('ingredient')}: choose the MC article")
        if qty is None or qty <= 0:
            raise ValueError(f"{ln.get('ingredient') or code}: quantity must be more than 0")
        clean.append({"Cocktail": cocktail, "Ingredient (as in recipe)": str(ln.get("ingredient") or "").strip() or None,
                      "MC Article No": int(code), "Recipe Unit": str(ln.get("unit") or "").strip() or None,
                      "Recipe Qty": qty, "Conversion": conv if conv is not None else 1})
    if not clean:
        raise ValueError("a recipe needs at least one ingredient")
    backup(path)
    wb = _open(path); ws = wb["Recipes"]; h = _headers(ws, RECIPE_COLS)
    names = {norm(cocktail)} | ({norm(old_name)} if old_name else set())
    gone = [r for r, d in _rows(ws, h) if norm(d.get("Cocktail")) in names]
    for r in sorted(gone, reverse=True):
        ws.delete_rows(r)
    for rec in clean:
        row = ws.max_row + 1
        for k, v in rec.items():
            ws.cell(row, h[k], v)
    _save(wb, path)
    return len(gone), len(clean)


def delete_recipe(path, cocktail):
    backup(path)
    wb = _open(path); ws = wb["Recipes"]; h = _headers(ws)
    gone = [r for r, d in _rows(ws, h) if norm(d.get("Cocktail")) == norm(cocktail)]
    for r in sorted(gone, reverse=True):
        ws.delete_rows(r)
    _save(wb, path)
    return len(gone)


def upsert_alias(path, pos_name, recipe):
    """A POS cocktail name that uses an existing recipe (e.g. 'Mojito Classic KLG' -> 'Mojito Classic')."""
    if not str(pos_name or "").strip() or not str(recipe or "").strip():
        raise ValueError("POS name and recipe are required")
    backup(path)
    wb = _open(path); ws = wb["RecipeAliases"]; h = _headers(ws, ALIAS_COLS)
    hit = next((r for r, d in _rows(ws, h) if norm(d.get("POS Name")) == norm(pos_name)), None)
    row = hit or ws.max_row + 1
    ws.cell(row, h["POS Name"], pos_name.strip()); ws.cell(row, h["Use Recipe"], recipe.strip())
    _save(wb, path)
    return "updated" if hit else "added"
