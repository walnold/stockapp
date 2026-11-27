"""Menu items and their recipes – cocktails, food and processed articles (PA) – turned into the stock each item sold uses.

How one recipe line becomes stock used (in the article's MC unit):

    net    = Recipe Qty x Conversion            (Conversion blank: worked out from the units, e.g. 300 g -> 0.3 Kilogram)
    yield  = (1 - prep loss) x (1 - cooking loss)
    gross  = net / yield                        (what leaves the store: 300 g shrimp at 60 % loss = 750 g)
    per portion = gross / Portions               (a recipe written for 4 portions is divided by 4)

Losses: the recipe line's "Prep Loss %" / "Cooking Loss %" when filled in, otherwise the article's defaults on
ArticleMaster (e.g. shrimp 60 % cleaning loss, beef on the bone 30 % deboning + 25 % cooking shrinkage).

Standard recipes (SR): a line marked "(SR)" (or "(PA)") with no MC article may also use a dish sold on its own
("Chips (SR)", "Rice (SR)"): by the portion (1 Portion of a recipe for 4 portions = 1/4 of it) or, when the recipe says
what one batch makes, by weight / volume.

Processed articles (PA): an ingredient written "Tomato Sauce (PA)" (or one whose name is a recipe of Type PA) is made
in-house from other articles. When the line has no MC article of its own, the PA's own recipe is used: the quantity
used is taken as a share of the PA's batch ("Makes" 2 kg -> 100 g is 1/20 of every ingredient of the batch). PAs can
contain other PAs. A PA that is itself an MC article (e.g. made by a central kitchen and transferred) is simply given
that MC article on the line, and is then taken from stock like any other article.

Cost: gross x Unit Cost (ArticleMaster, per MC unit). Menu prices are taken as charged (incl. VAT and levy)."""
import re

# ------------------------------------------------------------------ units
_UNITS = {}
for _names, _dim, _f in [
    (("mg",), "mass", 1e-6),
    (("g", "gm", "gms", "gr", "grm", "gram", "grams", "gramme", "grammes"), "mass", 1e-3),
    (("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms", "kilogramme"), "mass", 1.0),
    (("ml", "mls", "millilitre", "millilitres", "milliliter", "milliliters"), "vol", 1e-3),
    (("cl",), "vol", 1e-2),
    (("dl",), "vol", 1e-1),
    (("l", "lt", "lts", "ltr", "ltrs", "litre", "litres", "liter", "liters"), "vol", 1.0),
    (("tot", "tots", "shot", "shots"), "vol", 0.025),               # 25 ml bar measure
    (("tsp", "teaspoon", "teaspoons"), "vol", 0.005),
    (("tbsp", "tbs", "tablespoon", "tablespoons"), "vol", 0.015),
    (("each", "ea", "pc", "pcs", "pce", "pces", "piece", "pieces", "no", "nos", "unit", "units", "portion", "portions"), "each", 1.0),
    (("btl", "btle", "btls", "bottle", "bottles"), "bottle", 1.0),
    (("pkt", "pkts", "packet", "packets", "pack", "packs"), "pkt", 1.0),
    (("bunch", "bunches"), "bunch", 1.0),
    (("glass", "glasses"), "glass", 1.0),
    (("can", "cans"), "can", 1.0),
    (("tray", "trays"), "tray", 1.0),
    (("dozen", "doz"), "each", 12.0),
]:
    for _n in _names:
        _UNITS[_n] = (_dim, _f)


def unit_key(u):
    return re.sub(r"[^a-z]", "", str(u or "").lower())


def unit_factor(from_unit, to_unit):
    """How many `to_unit` one `from_unit` is (g -> Kilogram = 0.001), or None when they cannot be converted
    (bottle -> tot, litre -> kilogram: a conversion must then be typed in)."""
    a, b = _UNITS.get(unit_key(from_unit)), _UNITS.get(unit_key(to_unit))
    if not a or not b or a[0] != b[0]:
        return None
    return a[1] / b[1]


# ------------------------------------------------------------------ small readers
def norm(s):
    s = str(s or "").replace(" ", " ").replace("’", "'").replace("‘", "'")
    return " ".join(s.split()).lower()


# "(PA)" processed article, "(SR)" standard recipe (a sub-recipe such as chips, ugali, a sauce): both are made in-house
_PA = re.compile(r"\(\s*(?:p\.?\s*a|s\.?\s*r)\.?\s*\)|\s+-\s*sr\s*$", re.I)


def is_pa_name(name):
    return bool(_PA.search(str(name or "")))


def base_name(name):
    """'Tomato Sauce (PA)' -> 'tomato sauce' (the key a PA is found under, with or without the mark)."""
    return norm(_PA.sub(" ", str(name or "")))


def num(v):
    """Number from a cell or a form field; None for blank / not a number."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if v != v else float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def pct(v):
    """A loss as a percentage 0–99.9. '60', '60%' and 0.6 (an Excel % cell) all mean 60 %. Blank -> None."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    pc = isinstance(v, str) and v.strip().endswith("%")
    f = num(str(v).strip().rstrip("%") if isinstance(v, str) else v)
    if f is None:
        return None
    if not pc and 0 < f < 1:
        f *= 100
    if f < 0 or f >= 100:
        raise ValueError(f"a loss must be between 0 and 99.9 % (got {v})")
    return f


TYPES = ("Cocktail", "Food", "PA")


# ------------------------------------------------------------------ the recipe book
class Book:
    """All recipes of one master-data file.

    rows      – recipe lines: dicts item, ingredient, code, unit, qty, conversion, prep, cook, note
    menu      – {norm(item): dict(name, type, category, price, portions, yield_qty, yield_unit, active, source, note)}
    articles  – {code: dict(name, unit, cost, prep, cook)}"""

    def __init__(self, rows, menu, articles, roll=lambda c: c):
        self.menu, self.articles, self.roll = menu, articles, roll
        self.lines, self.names = {}, {}
        for r in rows:
            k = norm(r.get("item"))
            if not k:
                continue
            self.names.setdefault(k, str(r.get("item")).strip())
            self.lines.setdefault(k, [])
            if any(v not in (None, "") for k2, v in r.items() if k2 not in ("item",)):
                self.lines[k].append(r)
        for k, m in menu.items():                      # a menu item can exist before its recipe lines are typed in
            self.names.setdefault(k, m.get("name") or k)
        self.pa_index, self.sub_index = {}, {}
        for k in self.names:
            if self.type(k) == "PA":
                self.pa_index.setdefault(base_name(self.names[k]), k)
            elif self.lines.get(k):
                self.sub_index.setdefault(base_name(self.names[k]), k)
        self._memo = {}

    # -------------------------------------------------------------- item details
    def info(self, k):
        return self.menu.get(k) or {}

    def type(self, k):
        t = str(self.info(k).get("type") or "").strip()
        if t.lower() in ("pa", "processed", "processed article"):
            return "PA"
        if t.lower() == "food":
            return "Food"
        if t.lower() == "cocktail":
            return "Cocktail"
        return "PA" if is_pa_name(self.names.get(k, k)) else "Cocktail"     # sheets from before the Menu sheet: cocktails

    def portions(self, k):
        p = num(self.info(k).get("portions"))
        return p if p and p > 0 else 1.0

    def find_pa(self, ingredient):
        """The PA recipe an ingredient line refers to, or None."""
        k = norm(ingredient)
        if k in self.lines and self.type(k) == "PA":
            return k
        hit = self.pa_index.get(base_name(ingredient))
        if hit is None and is_pa_name(ingredient):
            # a line marked (PA) / (SR) may also use a dish that is sold on its own (chips, rice, ugali, creamed spinach)
            hit = self.sub_index.get(base_name(ingredient))
        return hit

    def _article(self, code):
        if code is None:
            return {}
        return self.articles.get(code) or self.articles.get(self.roll(code)) or {}

    # -------------------------------------------------------------- one line
    def _line(self, r, stack):
        """-> list of detail rows (one for a plain article, several for a PA that is exploded), each with the
        quantity per BATCH of the recipe the line belongs to."""
        ing = str(r.get("ingredient") or "").strip()
        code = r.get("code")
        qty = num(r.get("qty"))
        conv = num(r.get("conversion"))
        unit = str(r.get("unit") or "").strip()
        base = dict(ingredient=ing, code=code, recipe_unit=unit, qty=qty, via="", status="ok")
        if code is not None:
            a = self._article(code)
            mcu = a.get("unit") or ""
            if conv is None:
                if r.get("legacy"):                    # sheets from before this version: blank Conversion = not deducted
                    return [dict(base, article=a.get("name", ""), mc_unit=mcu, status="not deducted (no conversion)")]
                conv = unit_factor(unit, mcu) if unit else (1.0 if not unit else None)
                if conv is None:
                    return [dict(base, article=a.get("name", ""), mc_unit=mcu,
                                 status=f"not deducted – '{unit}' cannot be converted to {mcu or 'the MC unit'}: enter a conversion")]
            if qty is None:
                return [dict(base, article=a.get("name", ""), mc_unit=mcu, status="not deducted (no quantity)")]
            prep = r.get("prep") if r.get("prep") is not None else a.get("prep")
            cook = r.get("cook") if r.get("cook") is not None else a.get("cook")
            y = (1 - (prep or 0) / 100) * (1 - (cook or 0) / 100)
            net = qty * conv
            gross = net / y if y > 0 else net
            cost = a.get("cost")
            return [dict(base, article=a.get("name", "" if a else "NOT IN MASTER"), mc_unit=mcu, conversion=conv, net=net,
                         prep=prep, cook=cook, yield_pct=y * 100, gross=gross, unit_cost=cost,
                         cost=gross * cost if cost is not None else None)]
        pa = self.find_pa(ing) if ing else None
        if pa is None:
            st = "processed article (PA) with no recipe – add the PA recipe or choose its MC article" if is_pa_name(ing) else \
                 "not deducted (no MC article)"
            return [dict(base, article="", mc_unit="", status=st)]
        if pa in stack:
            return [dict(base, article="", mc_unit="", status=f"not deducted – {self.names[pa]} uses itself")]
        info = self.info(pa)
        yq, yu = num(info.get("yield_qty")), str(info.get("yield_unit") or "").strip()
        pp = num(info.get("portions"))
        # used by the portion ("Chips 250 g (SR) – 1 Portion"): the sub-recipe's batch is its number of portions
        if pp and pp > 0 and (not yq or yq <= 0 or (unit and unit_factor(unit, yu) is None and unit_factor(unit, "portion") is not None)):
            yq, yu = pp, "portion"
        if not yq or yq <= 0:
            return [dict(base, article="", mc_unit="", status=f"not deducted – set what one batch of {self.names[pa]} makes (Makes / unit)")]
        if qty is None:
            return [dict(base, article="", mc_unit="", status="not deducted (no quantity)")]
        if conv is None:
            conv = unit_factor(unit, yu) if unit and yu else (1.0 if unit_key(unit) == unit_key(yu) else None)
            if conv is None:
                return [dict(base, article="", mc_unit="", status=f"not deducted – '{unit}' cannot be converted to the PA's unit '{yu}': enter a conversion")]
        prep, cook = r.get("prep"), r.get("cook")
        y = (1 - (prep or 0) / 100) * (1 - (cook or 0) / 100)
        share = qty * conv / (y if y > 0 else 1) / yq            # part of one PA batch used by one batch of this recipe
        out = []
        for d in self.explode(pa, stack + (pa,)):
            d = dict(d)
            for f in ("net", "gross", "cost"):
                if d.get(f) is not None:
                    d[f] = d[f] * share
            d["via"] = self.names[pa] + (" › " + d["via"] if d.get("via") else "")
            out.append(d)
        if not out:
            out = [dict(base, article="", mc_unit="", status=f"not deducted – {self.names[pa]} has no ingredient lines")]
        return out

    def explode(self, k, stack=()):
        """Every article of recipe k (PAs opened up), quantities per BATCH."""
        if not stack and k in self._memo:
            return self._memo[k]
        rows = []
        for r in self.lines.get(k, []):
            rows += self._line(r, stack or (k,))
        if not stack:
            self._memo[k] = rows
        return rows

    # -------------------------------------------------------------- what the engine uses
    def per_serve(self):
        """{norm(item): [(MC code, MC units per item sold)]} – the format the POS usage has always used."""
        out = {}
        for k in self.names:
            p = self.portions(k)
            out[k] = [(int(d["code"]), d["gross"] / p) for d in self.explode(k) if d.get("gross") is not None and d.get("code") is not None]
        return out

    def costing(self, k, tax_factor=1.18):
        """Cost of one portion of item k: dict(name, type, category, portions, price, cost, cost_pct, gp, lines, issues, uncosted)."""
        p = self.portions(k)
        det = [dict(d, per_portion=(d["gross"] / p if d.get("gross") is not None else None),
                    cost_portion=(d["cost"] / p if d.get("cost") is not None else None)) for d in self.explode(k)]
        used = [d for d in det if d.get("gross") is not None]
        cost = sum(d["cost_portion"] for d in used if d.get("cost_portion") is not None)
        uncosted = [d for d in used if d.get("cost_portion") is None]
        issues = [d for d in det if d.get("status") != "ok"]
        info = self.info(k)
        price = num(info.get("price"))
        net = price / tax_factor if price else None
        return dict(name=self.names.get(k, k), type=self.type(k), category=info.get("category") or "", portions=p, price=price,
                    price_net=net, cost=cost if used else None, cost_pct=(cost / net * 100) if net and used else None,
                    gp=(net - cost) if net and used else None, lines=det, issues=issues, uncosted=uncosted,
                    yield_qty=num(info.get("yield_qty")), yield_unit=info.get("yield_unit") or "")


# ------------------------------------------------------------------ reading the sheets
def read_recipe_rows(df):
    """Recipes sheet -> list of line dicts. Columns are found by name; a sheet from an older version (only
    Cocktail / Ingredient / MC Article No / Recipe Unit / Recipe Qty / Conversion) reads as before."""
    if df is None or not len(df):
        return []
    cols = {norm(c): c for c in df.columns}

    def col(*names, pos=None):
        for n in names:
            if norm(n) in cols:
                return cols[norm(n)]
        return df.columns[pos] if pos is not None and pos < len(df.columns) else None

    c_item = col("Cocktail", "Menu Item", "Item", pos=0)
    c_ing = col("Ingredient (as in recipe)", "Ingredient", pos=1)
    c_code = col("MC Article No", pos=2)
    c_unit = col("Recipe Unit", pos=3)
    c_qty = col("Recipe Qty", pos=4)
    c_conv = col("Conversion", pos=5)
    c_prep, c_cook, c_note = col("Prep Loss %"), col("Cooking Loss %"), col("Note")
    legacy = c_prep is None and c_cook is None           # an untouched older sheet: blank conversion keeps meaning "not deducted"
    out = []
    for _, r in df.iterrows():
        item = r.get(c_item)
        if item is None or (isinstance(item, float) and item != item) or not str(item).strip():
            continue
        code = num(r.get(c_code)) if c_code is not None else None
        g = lambda c: (None if c is None or r.get(c) is None or (isinstance(r.get(c), float) and r.get(c) != r.get(c)) else r.get(c))
        out.append(dict(item=str(item).strip(), ingredient=str(g(c_ing) or "").strip(), code=int(code) if code is not None else None,
                        unit=str(g(c_unit) or "").strip(), qty=num(g(c_qty)), conversion=num(g(c_conv)),
                        prep=pct(g(c_prep)), cook=pct(g(c_cook)), note=str(g(c_note) or "").strip(),
                        legacy=legacy and num(g(c_conv)) is None))
    return out


MENU_COLS = ["Menu Item", "Type", "Category", "Selling Price", "Portions", "Makes (batch qty)", "Makes (unit)", "Active", "Source", "Note"]


def read_menu(df):
    if df is None or not len(df):
        return {}
    cols = {norm(c): c for c in df.columns}
    g = lambda r, n: (lambda v: None if v is None or (isinstance(v, float) and v != v) else v)(r.get(cols[norm(n)])) if norm(n) in cols else None
    out = {}
    for _, r in df.iterrows():
        name = g(r, "Menu Item")
        if not name or not str(name).strip():
            continue
        out[norm(name)] = dict(name=str(name).strip(), type=g(r, "Type") or "", category=g(r, "Category") or "",
                               price=num(g(r, "Selling Price")), portions=num(g(r, "Portions")),
                               yield_qty=num(g(r, "Makes (batch qty)")), yield_unit=str(g(r, "Makes (unit)") or "").strip(),
                               active=str(g(r, "Active") or "Y").strip() or "Y", source=g(r, "Source") or "", note=g(r, "Note") or "")
    return out
