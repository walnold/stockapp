"""Changes to masters.xlsx from the web app: inventory articles, POS map, count-sheet names, cocktail recipes.

Every change first copies masters.xlsx to data/masters_backup/, then writes the workbook to a temporary file and
swaps it in, so a failed save never leaves a half-written file. Formatting and the other sheets are kept.
If the file is open in Excel on Windows the save fails with a clear message."""
import datetime as dt, os, shutil, tempfile
import openpyxl
import pandas as pd
from .masters import norm
from . import recipes as rcp

ARTICLE_COLS = ["MC Article No", "MC Article Name", "MC Unit", "Overgroup", "Subgroup", "Counted", "Units per Bottle", "Active", "Note", "Report As"]
POSMAP_COLS = ["MC Article No", "POS Name", "Source", "Qty per Item Sold", "Note"]
RECIPE_COLS = ["Cocktail", "Ingredient (as in recipe)", "MC Article No", "Recipe Unit", "Recipe Qty", "Conversion",
               "Prep Loss %", "Cooking Loss %", "Note"]          # "Cocktail" = the menu item (cocktail, dish or PA)
MENU_COLS = rcp.MENU_COLS
ARTICLE_EXTRA = ["Selling Price", "Unit Cost", "Prep Loss %", "Cooking Loss %"]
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
    """rec: dict with ARTICLE_COLS keys (and optionally Selling Price, Unit Cost, Prep Loss %, Cooking Loss %).
    A blank optional value leaves what the sheet has. Returns 'added' or 'updated'."""
    code = _num(rec.get("MC Article No"))
    if not code or not str(rec.get("MC Article Name") or "").strip():
        raise ValueError("MC Article No and MC Article Name are required")
    rec = dict(rec); rec["MC Article No"] = int(code)
    for k in ("Units per Bottle", "Report As", "Selling Price", "Unit Cost"):
        if k in rec:
            rec[k] = _num(rec[k])
    for k in ("Prep Loss %", "Cooking Loss %"):
        if k in rec:
            rec[k] = rcp.pct(rec[k])
    backup(path)
    wb = _open(path); ws = wb["ArticleMaster"]
    h = _headers(ws, ARTICLE_COLS + [k for k in ARTICLE_EXTRA if rec.get(k) not in (None, "")])
    hit = next((r for r, d in _rows(ws, h) if _same_code(d.get("MC Article No"), code)), None)
    row = hit or ws.max_row + 1
    for k, v in rec.items():
        if k in h and (hit is None or v is not None):
            ws.cell(row, h[k], v)
    _save(wb, path)
    return "updated" if hit else "added"


PROVISIONAL_FROM = 990000001          # numbers given to articles before their MC number is known (tools/build_rch_masters.py)


def renumber_article(path, old, new):
    """Gives an article its (real) MC number: ArticleMaster, Recipes, POSMap, CountNames and Report As all move from
    `old` to `new`; a 'PROVISIONAL number' note is cleared. Refused when `new` is already an article.
    Returns {sheet: lines changed}."""
    old, new = int(_num(old) or 0), int(_num(new) or 0)
    if not old or not new or old == new:
        raise ValueError("give the article's current and new MC numbers")
    if not 1000 <= new < 10 ** 10:
        raise ValueError(f"{new} is not an MC article number")
    backup(path)
    wb = _open(path)
    ws = wb["ArticleMaster"]; h = _headers(ws)
    rows = _rows(ws, h)
    if any(_same_code(d.get("MC Article No"), new) for _, d in rows):
        raise ValueError(f"{new} is already an article in {os.path.basename(path)} – use 'Report as' to join two articles")
    if not any(_same_code(d.get("MC Article No"), old) for _, d in rows):
        raise ValueError(f"article {old} is not in {os.path.basename(path)}")
    done = {}
    for sheet, cols in (("ArticleMaster", ("MC Article No", "Report As")), ("Recipes", ("MC Article No",)),
                        ("POSMap", ("MC Article No",)), ("CountNames", ("MC Article No",))):
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]; h = _headers(ws); n = 0
        for r, d in _rows(ws, h):
            for c in cols:
                if c in h and _same_code(d.get(c), old):
                    ws.cell(r, h[c], new); n += 1
                    if sheet == "ArticleMaster" and c == "MC Article No" and "Note" in h and "PROVISIONAL" in str(d.get("Note") or ""):
                        ws.cell(r, h["Note"], None)
        done[sheet] = n
    _save(wb, path)
    return done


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


def _clean_lines(cocktail, lines, units=None, pa_names=()):
    """Form lines -> sheet rows. A line needs an MC article, or it names a processed article (PA) with its own recipe,
    or it is kept as 'not deducted' (e.g. a garnish nobody issues). A blank conversion is worked out from the recipe
    unit and the article's MC unit (300 g -> 0.3 Kilogram) and written to the sheet, so the sheet always says what is
    deducted. Returns (rows, notes)."""
    units = units or {}
    pa_keys = {rcp.base_name(n) for n in pa_names}
    clean, notes = [], []
    for ln in lines:
        ing = str(ln.get("ingredient") or "").strip()
        code, qty, conv = _num(ln.get("code")), _num(ln.get("qty")), _num(ln.get("conversion"))
        unit = str(ln.get("unit") or "").strip()
        if not code and not ing:
            continue                                   # empty line in the form
        if qty is None or qty <= 0:
            raise ValueError(f"{cocktail} – {ing or code}: quantity must be more than 0")
        prep, cook = rcp.pct(ln.get("prep")), rcp.pct(ln.get("cook"))
        if code and conv is None:
            mcu = units.get(int(code), "")
            conv = rcp.unit_factor(unit, mcu) if unit else 1.0
            if conv is None:
                raise ValueError(f"{cocktail} – {ing or code}: '{unit}' cannot be converted to the article's MC unit ({mcu or '?'}) – "
                                 f"type the conversion (how many {mcu or 'MC units'} one {unit} is)")
        if not code:
            if rcp.is_pa_name(ing) or rcp.base_name(ing) in pa_keys:
                if rcp.base_name(ing) not in pa_keys:
                    notes.append(f"{cocktail} – {ing}: no PA recipe of that name yet – add it (Type PA) or it is not deducted")
            else:
                notes.append(f"{cocktail} – {ing}: no MC article – kept, not deducted")
        clean.append({"Cocktail": cocktail, "Ingredient (as in recipe)": ing or None, "MC Article No": int(code) if code else None,
                      "Recipe Unit": unit or None, "Recipe Qty": qty, "Conversion": conv, "Prep Loss %": prep, "Cooking Loss %": cook,
                      "Note": str(ln.get("note") or "").strip() or None})
    if not clean:
        raise ValueError(f"{cocktail}: a recipe needs at least one ingredient")
    return clean, notes


def _menu_sheet(wb):
    if "Menu" not in wb.sheetnames:
        ws = wb.create_sheet("Menu")
        for i, c in enumerate(MENU_COLS, 1):
            ws.cell(1, i, c)
    return wb["Menu"]


def _apply_menu(wb, name, menu, old_name=None):
    vals = {"Menu Item": name, "Type": menu.get("type") or None, "Category": menu.get("category") or None,
            "Selling Price": _num(menu.get("price")), "Portions": _num(menu.get("portions")),
            "Makes (batch qty)": _num(menu.get("yield_qty")), "Makes (unit)": menu.get("yield_unit") or None,
            "Active": menu.get("active") or "Y", "Source": menu.get("source") or None, "Note": menu.get("note") or None}
    if vals["Type"] and vals["Type"] not in rcp.TYPES:
        raise ValueError(f"{name}: type must be one of {', '.join(rcp.TYPES)}")
    if vals["Portions"] is not None and vals["Portions"] <= 0:
        raise ValueError(f"{name}: portions must be more than 0")
    if vals["Type"] == "PA" and not vals["Makes (batch qty)"]:
        raise ValueError(f"{name}: a processed article needs what one batch makes (e.g. 2 kg) so its ingredients can be shared out")
    ws = _menu_sheet(wb); h = _headers(ws, MENU_COLS)
    names = {norm(name)} | ({norm(old_name)} if old_name else set())
    hits = [r for r, d in _rows(ws, h) if norm(d.get("Menu Item")) in names]
    for r in sorted(hits[1:], reverse=True):
        ws.delete_rows(r)
    row = hits[0] if hits else ws.max_row + 1
    for k, v in vals.items():
        ws.cell(row, h[k], v)


def _apply_recipe(wb, cocktail, clean, old_name=None):
    ws = wb["Recipes"]; h = _headers(ws, RECIPE_COLS)
    names = {norm(cocktail)} | ({norm(old_name)} if old_name else set())
    gone = [r for r, d in _rows(ws, h) if norm(d.get("Cocktail")) in names]
    for r in sorted(gone, reverse=True):
        ws.delete_rows(r)
    for rec in clean:
        row = ws.max_row + 1
        for k, v in rec.items():
            ws.cell(row, h[k], v)
    return len(gone)


def save_recipe(path, cocktail, lines, old_name=None, menu=None, units=None, pa_names=()):
    """Replaces every line of `cocktail` (or `old_name` when it is being renamed) with `lines`
    (dicts: ingredient, code, unit, qty, conversion, prep, cook, note) and, with `menu`, its Menu row
    (type, category, price, portions, yield_qty, yield_unit, …). Returns (removed, added, notes)."""
    cocktail = str(cocktail or "").strip()
    if not cocktail:
        raise ValueError("the item name is required")
    pa = set(pa_names) | ({cocktail} if (menu or {}).get("type") == "PA" else set())
    clean, notes = _clean_lines(cocktail, lines, units, pa)
    backup(path)
    wb = _open(path)
    gone = _apply_recipe(wb, cocktail, clean, old_name)
    if menu is not None:
        _apply_menu(wb, cocktail, menu, old_name)
    _save(wb, path)
    return gone, len(clean), notes


def save_recipes(path, items, units=None, pa_names=()):
    """Several recipes in one go (PDF import): items = [dict(name, lines, menu)]. One backup, one save; nothing is
    written when any recipe has an error. Returns (saved names, replaced line count, notes)."""
    pa = set(pa_names) | {it["name"] for it in items if (it.get("menu") or {}).get("type") == "PA"}
    prepared = []
    for it in items:
        name = str(it.get("name") or "").strip()
        if not name:
            raise ValueError("every recipe needs a name")
        clean, notes = _clean_lines(name, it.get("lines") or [], units, pa)
        prepared.append((name, clean, it.get("menu"), notes))
    if not prepared:
        raise ValueError("no recipe chosen")
    backup(path)
    wb = _open(path); gone = 0; notes = []
    for name, clean, menu, n in prepared:
        gone += _apply_recipe(wb, name, clean)
        if menu is not None:
            _apply_menu(wb, name, menu)
        notes += n
    _save(wb, path)
    return [p[0] for p in prepared], gone, notes


def delete_recipe(path, cocktail):
    backup(path)
    wb = _open(path); ws = wb["Recipes"]; h = _headers(ws)
    gone = [r for r, d in _rows(ws, h) if norm(d.get("Cocktail")) == norm(cocktail)]
    for r in sorted(gone, reverse=True):
        ws.delete_rows(r)
    if "Menu" in wb.sheetnames:
        wm = wb["Menu"]; hm = _headers(wm)
        for r in sorted([r for r, d in _rows(wm, hm) if norm(d.get("Menu Item")) == norm(cocktail)], reverse=True):
            wm.delete_rows(r)
    _save(wb, path)
    return len(gone)


def own_copy(shared, dst):
    """Gives a unit its own master data: copies the shared masters.xlsx to masters_<CODE>.xlsx (never overwrites)."""
    if os.path.exists(dst):
        raise ValueError(f"{os.path.basename(dst)} already exists")
    shutil.copy2(shared, dst)
    return dst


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
