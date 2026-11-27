"""Reading recipe cards (food, cocktails, processed articles) from a PDF or an Excel workbook.

PDF and Excel files in the two known layouts (MC "Recipes Detailed", the kitchen menu-costing workbook) are read
exactly without AI. Anything else is read by the AI: a PDF a few pages at a time, a workbook one sheet (part) at a
time. After reading, the AI can also LINK every ingredient that has no sure article match to the unit's MC article
list (or to a sub-recipe) – these links are marked on the review page to be checked.

1. The PDF is cut into small pieces (STOCK_RECIPE_PAGES pages each, default 1) so that each AI call fits inside a web
   host's request time limit; the browser asks for one piece at a time (like the count-sheet scans).
2. Each piece is read by Claude (Anthropic API, model STOCK_RECIPE_MODEL) into a fixed JSON layout: item, type,
   portions / batch yield, price, and every ingredient with quantity, unit, (PA) mark and any loss written on the card.
   Without an API key the PDF's own text is read with simple rules instead (typed PDFs only – scans need the AI).
3. A recipe that runs over two pieces is joined up again by its name.
4. Every ingredient is matched to an MC article (name similarity) or to a processed-article recipe, and shown for
   review. Nothing is saved until the reviewer presses Save."""
import base64, difflib, io, json, os, re
from .recipes import norm, is_pa_name, base_name, unit_factor, num

MODEL = lambda: os.environ.get("STOCK_RECIPE_MODEL", "").strip() or "claude-opus-5-5"
PAGES_PER_STEP = lambda: max(1, int(os.environ.get("STOCK_RECIPE_PAGES", "1") or 1))
TIMEOUT = lambda: float(os.environ.get("STOCK_RECIPE_TIMEOUT", "110") or 110)

_NUM_OR_NULL = {"type": ["number", "null"]}
SCHEMA = {
    "type": "object",
    "properties": {
        "recipes": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "type": {"type": "string", "enum": ["Food", "Cocktail", "PA"]},
                "category": {"type": "string"},
                "portions": _NUM_OR_NULL,
                "yield_qty": _NUM_OR_NULL,
                "yield_unit": {"type": "string"},
                "selling_price": _NUM_OR_NULL,
                "continues_previous": {"type": "boolean"},
                "ingredients": {"type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "qty": _NUM_OR_NULL,
                        "unit": {"type": "string"},
                        "processed_article": {"type": "boolean"},
                        "prep_loss_pct": _NUM_OR_NULL,
                        "cooking_loss_pct": _NUM_OR_NULL,
                        "note": {"type": "string"},
                    },
                    "required": ["name", "qty", "unit", "processed_article", "prep_loss_pct", "cooking_loss_pct", "note"],
                    "additionalProperties": False,
                }},
            },
            "required": ["name", "type", "category", "portions", "yield_qty", "yield_unit", "selling_price", "continues_previous", "ingredients"],
            "additionalProperties": False,
        }},
    },
    "required": ["recipes"],
    "additionalProperties": False,
}

PROMPT = """These pages are recipe cards (standard recipes) from a restaurant: dishes, cocktails / drinks, and
processed articles (PA) – items prepared in-house from other ingredients and then used in other recipes
(e.g. "Tomato Sauce (PA)", "Marinade (PA)", "Sugar Syrup (PA)").

Return every recipe on these pages:
- name: the item name exactly as printed (as it would appear on the POS / menu). Keep a "(PA)" mark in the name.
- type: "PA" for a processed article / sub-recipe / batch preparation; "Cocktail" for drinks (cocktails, mocktails,
  shakes, coffees with spirits); otherwise "Food".
- category: the menu section if printed (Starters, Main Courses, Desserts, Classic Cocktails …), else "".
- portions: how many portions the quantities are for, when stated ("serves 4", "yield 10 portions"); null if not stated.
- yield_qty / yield_unit: for a PA or batch recipe, what one batch makes ("Yield: 2 kg" -> 2, "kg"); null and "" if not stated.
- selling_price: the menu price if printed on the card, else null.
- continues_previous: true only when the first recipe on these pages is clearly the continuation of a recipe started on
  an earlier page (no title of its own).
- ingredients: one entry per ingredient line, in order, with the quantity and unit AS WRITTEN (300 g -> 300, "g";
  1.5 tots -> 1.5, "tot"; 2 pcs -> 2, "pcs"; 30 ml -> 30, "ml"). Do not convert units and do not add a loss to the
  quantity yourself. processed_article = true when the ingredient is marked (PA) or is itself a prepared
  sub-recipe; keep "(PA)" in its name. prep_loss_pct / cooking_loss_pct only when the card states a loss or yield for
  that ingredient ("60% loss", "yield 40%" -> loss 60, "deboned weight", "shrinkage 25%"); otherwise null.
  note: anything else on the line (e.g. "deboned", "peeled", "garnish"), else "".
Leave out method steps, allergens and plating notes. Do not invent quantities: use null when none is written.
If the pages hold no recipe, return an empty list."""


# ------------------------------------------------------------------ PDF pieces
def page_count(path):
    from pypdf import PdfReader
    return len(PdfReader(path).pages)


def cut(path, first, last, out):
    """Pages first..last (1-based) of the PDF as a PDF of their own."""
    from pypdf import PdfReader, PdfWriter
    r, w = PdfReader(path), PdfWriter()
    for i in range(first - 1, last):
        w.add_page(r.pages[i])
    with open(out, "wb") as f:
        w.write(f)
    return out


def page_text(path, first, last):
    from pypdf import PdfReader
    r = PdfReader(path)
    return "\n".join((r.pages[i].extract_text() or "") for i in range(first - 1, last))


# ------------------------------------------------------------------ reading with the AI
def client(api_key=None):
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("No Anthropic API key – set ANTHROPIC_API_KEY or enter it on the page, or read the PDF's text without AI.")
    import anthropic
    return anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT(), max_retries=1)


def read_piece(file, api_key=None, model=None, cl=None):
    """One PDF piece -> list of recipe dicts (SCHEMA layout)."""
    with open(file, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode()
    content = [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
               {"type": "text", "text": PROMPT}]
    return ask(content, SCHEMA, api_key=api_key, model=model, cl=cl).get("recipes", [])


def ask(content, schema, api_key=None, model=None, cl=None, max_tokens=32000):
    """One AI call whose answer must follow `schema` (structured output) -> the parsed JSON."""
    import anthropic
    cl = cl or client(api_key)
    req = dict(model=model or MODEL(), max_tokens=max_tokens,
               output_config={"format": {"type": "json_schema", "schema": schema}},
               messages=[{"role": "user", "content": content}])
    try:
        # server-side fallback: should the model decline a page, another model reads it within the same call
        with cl.beta.messages.stream(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **req) as st:
            msg = st.get_final_message()
    except anthropic.BadRequestError as e:
        if "fallback" not in str(e).lower():
            raise
        with cl.messages.stream(**req) as st:            # a proxy / account without the fallback beta
            msg = st.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("the AI declined to read this part")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("this part holds more than one reply can carry – set STOCK_RECIPE_PAGES=1 and read again")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    return json.loads(text)


# ------------------------------------------------------------------ reading the text without AI
_QTY_FIRST = re.compile(r"^\s*(?P<qty>\d+(?:[.,]\d+)?|\d+\s*/\s*\d+)\s*(?P<unit>[A-Za-z]{1,12}\.?)?\s+(?:of\s+)?(?P<name>[A-Za-z(].{1,80})$")
_QTY_LAST = re.compile(r"^\s*(?P<name>[A-Za-z(].{1,80}?)[\s.:\-–]+(?P<qty>\d+(?:[.,]\d+)?|\d+\s*/\s*\d+)\s*(?P<unit>[A-Za-z]{1,12}\.?)?\s*$")
_HEAD = re.compile(r"^\s*(recipe|item|dish|menu item|cocktail|name)\s*[:\-]\s*(?P<name>.+)$", re.I)
_SERVES = re.compile(r"(serves|portions?|yield|makes)\s*[:\-]?\s*(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>[A-Za-z]{0,12})", re.I)
_PRICE = re.compile(r"(price|selling price|menu price|kes|ksh)\s*[:\-]?\s*(?:kes|ksh)?\s*(?P<p>\d[\d,]*(?:\.\d+)?)", re.I)
_LOSS = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(loss|shrink|waste|trim)", re.I)


def _q(s):
    s = s.replace(",", ".")
    if "/" in s:
        a, b = s.split("/", 1)
        return float(a) / float(b) if float(b) else None
    return float(s)


def parse_text(text):
    """Best-effort reading of a typed recipe PDF: a title line, then 'qty unit ingredient' or 'ingredient … qty unit'
    lines. Always check the result – the AI reading is far more reliable."""
    recipes, cur, in_method = [], None, False
    for raw in text.splitlines():
        ln = " ".join(raw.split())
        if not ln:
            continue
        h = _HEAD.match(ln)
        sv = _SERVES.match(ln) or (_SERVES.search(ln) if len(ln) < 30 else None)
        pr = _PRICE.match(ln)
        m = None if (sv or pr) else (_QTY_FIRST.match(ln) or _QTY_LAST.match(ln))
        if re.match(r"^\s*(method|preparation|procedure|steps?|directions|instructions)\b", ln, re.I):
            in_method = True; continue
        if h or (not m and not sv and not pr and len(ln) <= 60 and not ln.endswith(".") and (cur is None or cur["ingredients"] or in_method)
                 and ln[:1].isupper() and not re.search(r"\b(garnish|allergens?)\b", ln, re.I)):
            cur = dict(name=(h.group("name") if h else ln).strip(" :"), type="PA" if is_pa_name(ln) else "Food", category="",
                       portions=None, yield_qty=None, yield_unit="", selling_price=None, continues_previous=False, ingredients=[])
            recipes.append(cur); in_method = False; continue
        if cur is None or in_method:
            continue
        if sv:
            q, u = _q(sv.group("qty")), sv.group("unit") or ""
            if u and (unit_factor(u, "kg") is not None or unit_factor(u, "l") is not None):
                cur["yield_qty"], cur["yield_unit"] = q, u
            else:
                cur["portions"] = q
            continue
        if pr:
            cur["selling_price"] = float(pr.group("p").replace(",", "")); continue
        if m:
            name = m.group("name").strip(" .:-–")
            loss = _LOSS.search(name)
            cur["ingredients"].append(dict(name=_LOSS.sub("", name).strip(" ,;()"), qty=_q(m.group("qty")), unit=(m.group("unit") or "").rstrip("."),
                                           processed_article=is_pa_name(name), prep_loss_pct=float(loss.group(1)) if loss else None,
                                           cooking_loss_pct=None, note=""))
    return [r for r in recipes if r["ingredients"]]


# ------------------------------------------------------------------ joining pieces, matching articles
def merge(recipes):
    """Joins recipes read from separate pieces: a recipe marked continues_previous, or one with the same name as an
    earlier one, adds its lines to that recipe."""
    out, by = [], {}
    for r in recipes:
        k = norm(r.get("name"))
        tgt = out[-1] if r.get("continues_previous") and out else by.get(k)
        if tgt is not None:
            have = {norm(i.get("name")) for i in tgt["ingredients"]}
            tgt["ingredients"] += [i for i in r.get("ingredients") or [] if norm(i.get("name")) not in have]
            for f in ("portions", "yield_qty", "selling_price"):
                tgt[f] = tgt.get(f) if tgt.get(f) is not None else r.get(f)
            for f in ("yield_unit", "category"):
                tgt[f] = tgt.get(f) or r.get(f) or ""
            continue
        r = dict(r, ingredients=list(r.get("ingredients") or []))
        out.append(r); by[k] = r
    return out


_STOP = {"fresh", "the", "of", "and", "with", "ml", "g", "kg", "ltr", "1ltr", "750ml", "700ml", "1l", "500ml", "330ml", "300ml"}


def _tokens(s):
    return [t for t in re.findall(r"[a-z0-9]+", base_name(s)) if t not in _STOP]


class Matcher:
    """Ingredient name -> (MC article code, score 0..1). Looks at article names and every name on CountNames and
    in the existing recipes, so a name used before is found again."""
    def __init__(self, masters):
        self.m = masters
        self.names = {}
        for code, a in masters.am.iterrows():
            if str(a.get("Active", "Y")) != "N":
                self.names.setdefault(norm(a["MC Article Name"]), int(code))
        for k, (code, _f) in masters.countnames.items():
            if code in masters.am.index:
                self.names.setdefault(k, int(code))
        for k, lines in masters.book.lines.items():
            for r in lines:
                if r.get("code") and r.get("ingredient") and int(r["code"]) in masters.am.index:
                    self.names.setdefault(norm(r["ingredient"]), int(r["code"]))
        self.keys = list(self.names)

    def match(self, name):
        k = norm(name)
        if not k:
            return None, 0.0
        if k in self.names:
            return self.names[k], 1.0
        t = set(_tokens(name))
        best, score = None, 0.0
        for cand in difflib.get_close_matches(k, self.keys, n=8, cutoff=0.45) + [c for c in self.keys if t and t <= set(_tokens(c))][:8]:
            ct = set(_tokens(cand))
            jac = len(t & ct) / len(t | ct) if t | ct else 0
            sc = 0.5 * difflib.SequenceMatcher(None, k, cand).ratio() + 0.5 * jac
            if sc > score:
                best, score = self.names[cand], sc
        return (best, round(score, 2)) if score >= 0.5 else (None, round(score, 2))


def draft(recipes, masters, source=""):
    """Recipes as read -> review rows: each ingredient with a suggested MC article (or PA), and the conversion
    worked out where the units allow."""
    mt = Matcher(masters)
    # (PA) / (SR) lines may use any recipe the unit has or is importing (a PA, or a dish such as chips or rice)
    pa_names = {base_name(n) for k, n in masters.book.names.items() if masters.book.type(k) == "PA" or masters.book.lines.get(k)}
    pa_names |= {base_name(r["name"]) for r in recipes}
    out = []
    for r in recipes:
        name = str(r.get("name") or "").strip()
        exists = norm(name) in masters.book.names
        lines = []
        for i in r.get("ingredients") or []:
            ing = str(i.get("name") or "").strip()
            pa = bool(i.get("processed_article")) or is_pa_name(ing)
            if pa and not is_pa_name(ing):
                ing = f"{ing} (PA)"
            code, score = (None, 0.0) if pa else mt.match(ing)
            mcu = str(masters.am.loc[code, "MC Unit"]) if code in masters.am.index else ""
            conv = unit_factor(i.get("unit"), mcu) if code and i.get("unit") else (1.0 if code else None)
            if pa:
                status = "PA – uses its own recipe" if base_name(ing) in pa_names else "PA – no recipe yet: add it, or choose its MC article"
            elif code is None:
                status = "no MC article found – choose one, or leave blank (not deducted)"
            elif conv is None:
                status = f"type the conversion: '{i.get('unit')}' to {mcu}"
            else:
                status = "check the match" if score < 0.8 else "ok"
            lines.append(dict(ingredient=ing, code=code, score=score, mc_unit=mcu, unit=i.get("unit") or "", qty=num(i.get("qty")),
                              conversion=conv, prep=i.get("prep_loss_pct"), cook=i.get("cooking_loss_pct"), note=i.get("note") or "", status=status))
        out.append(dict(name=name, type=r.get("type") if r.get("type") in ("Food", "Cocktail", "PA") else ("PA" if is_pa_name(name) else "Food"),
                        category=r.get("category") or "", portions=num(r.get("portions")), yield_qty=num(r.get("yield_qty")),
                        yield_unit=r.get("yield_unit") or "", price=num(r.get("selling_price")), exists=exists, source=source, lines=lines))
    return out


# ------------------------------------------------------------------ known report layouts (read exactly, no AI)
# Two layouts used across the group are read line by line from the PDF's text, so no AI call is needed and every
# figure is taken as printed:
#   * MICROS-Fidelio Materials Control "Recipes Detailed" (cocktail / bar recipes): ingredient names are the MC
#     article names and quantities are in the article's base unit (Tot, Liter, Kilogram, Bottle, Each ...);
#   * the kitchen "Menu Costing" workbook printed to PDF (INGREDIENTS / UNIT / QUANTITY / UNIT COST / TOTAL COST,
#     PORTION / YIELD / Portion Size, suggested and approved selling prices, size tables such as "4 pcs 320g").
# Each recipe also carries the printed unit costs and total, so the reading can be checked against the PDF.
_N = r"(?:\d[\d,]*\.?\d*|\.\d+)"


def _f(s):
    s = str(s or "").strip().replace(",", "")
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def clean_mc_name(name):
    """'Basil Smash - Rch' / 'Bloody Mary RCH' / 'Vodka Tonic RHC' -> 'Basil Smash', 'Bloody Mary', 'Vodka Tonic'."""
    s = " ".join(str(name).split())
    return re.sub(r"\s*-?\s*\b(rch|rhc)\s*$", "", s, flags=re.I).strip(" -")


_MC_HEAD = re.compile(r"^(?P<name>.+?)\s+Number of Portions:\s*(?P<p>" + _N + r")\s*$", re.I)
_MC_LINE = re.compile(r"^(?P<pos>\d+)\s+(?P<name>.+?)\s+(?P<unit>[A-Za-z.]+)\s+(?P<ave>" + _N + r")\s+(?P<cos>" + _N + r")\s+"
                      r"(?P<pot>" + _N + r")\s+(?P<base>[A-Za-z]+)\s+(?P<act>" + _N + r")\s*$")
_MC_TOTAL = re.compile(r"^\s*(?P<t>" + _N + r")\s*Total COS:", re.I)


def parse_mc_detailed(text):
    """MC 'Recipes Detailed' report -> recipes (type Cocktail). The report prints quantities rounded to 2 decimals
    (0.015 L of syrup shows as 0.02), so the quantity is worked back from cost / average price (COS / AVE), which
    the report prints exactly; lines with no cost keep the printed quantity. Lines with quantity 0 ('DO NOT USE'
    codes) are left out."""
    recipes, cur = [], None
    for raw in text.splitlines():
        ln = " ".join(raw.split())
        if not ln:
            continue
        h = _MC_HEAD.match(ln)
        if h:
            cur = dict(name=clean_mc_name(h.group("name")), printed_name=h.group("name").strip(), type="Cocktail", category="Cocktails",
                       portions=_f(h.group("p")) or 1.0, yield_qty=None, yield_unit="", selling_price=None, continues_previous=False,
                       ingredients=[], printed_total=None)
            recipes.append(cur)
            continue
        if cur is None:
            continue
        t = _MC_TOTAL.match(ln)
        if t:
            cur["printed_total"] = _f(t.group("t"))
            continue
        m = _MC_LINE.match(ln)
        if not m:
            continue
        qty, ave, cos = _f(m.group("act")), _f(m.group("ave")), _f(m.group("cos"))
        if cos and ave:
            exact = round(cos / ave, 4)
            if not qty or abs(exact - qty) <= 0.0051 + 0.01 * qty:   # the printed (rounded) figure, made exact
                qty = exact
        if not qty:
            continue
        name = m.group("name").strip()
        cur["ingredients"].append(dict(name=name, qty=qty, unit=m.group("base"), processed_article=is_pa_name(name), prep_loss_pct=None,
                                       cooking_loss_pct=None, note="", unit_cost=ave, total=cos))
    return [r for r in recipes if r["ingredients"]]


_CK_UNITS = {"kilo", "kilos", "kg", "kgs", "litre", "litres", "ltre", "ltr", "ltrs", "liter", "each", "bunch", "portion", "portions",
             "piece", "pieces", "pcs", "pc", "gram", "grams", "g", "ml", "tot", "bottle", "btl", "pkt", "packet", "glass", "tray", "can"}
_CK_LINE = re.compile(r"^(?P<name>.+?)\s+(?P<unit>[A-Za-z]+)\s+(?P<qty>-|" + _N + r")\s+(?P<cost>-|" + _N + r")\s+(?P<tot>-|" + _N + r")\s*$")
_CK_SIZE = re.compile(r"^(?P<label>.*?[A-Za-z].*?)\s+(?P<a>" + _N + r")\s+(?P<b>" + _N + r")\s+(?P<c>" + _N + r")\s*$")
_CK_SUMMARY = re.compile(r"^(?P<label>.*?[A-Za-z].*?)\s+(?P<a>" + _N + r")\s+(?P<b>" + _N + r")\s+(?P<c>" + _N + r")\s+\d+%\s*$")
_CK_FOOT = re.compile(r"^(?P<sec>.+?)\s+[—–-]+\s+Page\s+\d+\s+of\s+\d+\s*$", re.I)
_CK_QTY = re.compile(r"(?P<q>" + _N + r")\s*(?P<u>[A-Za-z]*)")
_CK_META = re.compile(r"^(total cost|cost per|suggested|approved|staff cost|selling price|excl\.?|incl\.?|price|cost|total|`|"
                      r"portion|no of portions|yield|yeild|ingredients|\d+ scoop|menu item)\b", re.I)


def _qty_unit(s):
    m = _CK_QTY.search(s or "")
    return (_f(m.group("q")), (m.group("u") or "").strip()) if m else (None, "")


def parse_costing(text):
    """Kitchen menu-costing workbook (PDF) -> (recipes, summary). Recipes are type Food (portions, batch yield, portion
    size, price, size table); summary = the menu list on the first pages: dict(name, category, cost, price)."""
    recipes, summary, cur, pending, meta = [], [], None, [], {}
    section, in_lines, sum_cat = "", False, ""
    for raw in text.splitlines():
        ln = " ".join(raw.split())
        if not ln:
            continue
        ft = _CK_FOOT.match(ln)
        if ft:
            section = ft.group("sec").strip()
            continue
        low = ln.lower()
        if section.lower() == "summary":
            s = _CK_SUMMARY.match(ln)
            if s:
                summary.append(dict(name=s.group("label").strip(), category=sum_cat, cost=_f(s.group("a")), price=_f(s.group("c"))))
            elif ln.isupper() and not re.search(r"\d", ln) and not re.search(r"MENU ITEM|SELLING|PRICE|MENU$|APPROVED|SUGGESTED|COST", ln):
                sum_cat = ln.title()
            continue
        if low.startswith("ingredients") and "unit" in low:
            name = re.sub(r"^recipe\s*:\s*", "", pending[-1], flags=re.I).strip() if pending else f"Recipe {len(recipes) + 1}"
            cur = dict(name=name, type="Food", category=meta.get("section") or section, portions=meta.get("portions"),
                       yield_qty=meta.get("yield_qty"), yield_unit=meta.get("yield_unit", ""), portion_size=meta.get("size", ""),
                       selling_price=None, suggested_incl=None, continues_previous=False, ingredients=[], printed_total=None,
                       cost_per=None, sizes=[])
            recipes.append(cur)
            pending, meta, in_lines = [], {}, True
            continue
        m = _CK_LINE.match(ln) if in_lines else None
        if m and m.group("unit").lower() in _CK_UNITS and not _CK_META.match(ln):
            qty, cost, tot = _f(m.group("qty")), _f(m.group("cost")), _f(m.group("tot"))
            if qty:
                name = m.group("name").strip()
                cur["ingredients"].append(dict(name=name, qty=qty, unit=m.group("unit"), processed_article=is_pa_name(name),
                                               prep_loss_pct=None, cooking_loss_pct=None, note="", unit_cost=cost, total=tot))
            continue
        if cur is not None and low.startswith("total cost") and not low.startswith("total cost per"):
            if in_lines:
                cur["printed_total"] = _f(ln.split()[-1])
            in_lines = False
            continue
        if cur is not None and (low.startswith("cost per") or low.startswith("total cost per")):
            in_lines = False
            if cur.get("cost_per") is None:
                cur["cost_per"] = _f(ln.split()[-1])
            continue
        if cur is not None and low.startswith("suggested selling price") and "excl" not in low:
            v = _f(ln.split()[-1])
            if v and not ln.endswith("%"):
                cur["suggested_incl"] = v
            in_lines = False
            continue
        if cur is not None and low.startswith("approved selling price"):
            v = _f(ln.split()[-1])
            in_lines = False
            if v:
                cur["selling_price"] = v
            continue
        sz = _CK_SIZE.match(ln)
        if sz and cur is not None and not _CK_META.match(ln):
            cur["sizes"].append(dict(label=sz.group("label").strip(), cost=_f(sz.group("a")), price=_f(sz.group("c"))))
            in_lines = False
            continue
        mm = re.match(r"^(portion size|no of portions|portions?|yield|yeild)\s*:?\s*(.*)$", ln, re.I)
        if mm:
            key, val = mm.group(1).lower(), mm.group(2)
            q, u = _qty_unit(val)
            if key == "portion size":
                meta["size"] = val.strip()
            elif key in ("yield", "yeild"):
                meta["yield_qty"], meta["yield_unit"] = q, u
            elif "scoop" not in val.lower():
                meta["portions"] = q
            meta.setdefault("section", section)
            in_lines = False
            continue
        if _CK_META.match(ln) or re.fullmatch(r"[\d.,%\s`-]+", ln):
            continue
        if not in_lines:
            pending.append(ln)
            meta.setdefault("section", section)
    for r in recipes:
        r["selling_price"] = r.get("selling_price") or r.get("suggested_incl")
    return [r for r in recipes if r["ingredients"]], summary


def known_layout(text):
    """'mc' (MC Recipes Detailed), 'costing' (menu-costing workbook) or None."""
    if re.search(r"Recipes Detailed", text) and re.search(r"Number of Portions:", text):
        return "mc"
    if re.search(r"INGREDIENTS\s+UNIT\s+QUANTITY\s+UNIT COST", text, re.I) and re.search(r"TOTAL COST", text):
        return "costing"
    return None


def parse_known(text):
    """Recipes from a PDF in one of the known layouts, else []."""
    k = known_layout(text)
    if k == "mc":
        return parse_mc_detailed(text)
    if k == "costing":
        return parse_costing(text)[0]
    return []



# ------------------------------------------------------------------ recipes from Excel (and CSV)
EXCEL = (".xlsx", ".xlsm", ".xls", ".csv")


def _cell(v, fmt=""):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        if v != v:
            return ""
        if "%" in str(fmt or ""):
            return f"{v * 100:.0f}%"
        return f"{v:.6f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return " ".join(str(v).split())


def sheet_rows(path):
    """Workbook -> [(sheet name, [[cell text, …] per non-empty row])]. Formulas are read as their last saved values."""
    ext = os.path.splitext(path)[1].lower()
    out = []
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows():
                vals = [_cell(c.value, getattr(c, "number_format", "")) for c in row]
                while vals and not vals[-1]:
                    vals.pop()
                if any(vals):
                    rows.append(vals)
            out.append((ws.title, rows))
        wb.close()
    elif ext == ".csv":                                  # rows of different lengths are normal on recipe sheets
        import csv
        raw = open(path, "rb").read()
        try:
            data = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            data = raw.decode("latin-1")
        try:
            dialect = csv.Sniffer().sniff(data[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = []
        for r in csv.reader(io.StringIO(data), dialect):
            vals = [_cell(v) for v in r]
            while vals and not vals[-1]:
                vals.pop()
            if any(vals):
                rows.append(vals)
        out.append((os.path.splitext(os.path.basename(path))[0], rows))
    else:
        import pandas as pd
        sheets = pd.read_excel(path, sheet_name=None, header=None)
        for name, df in sheets.items():
            rows = []
            for r in df.itertuples(index=False):
                vals = [_cell(v) for v in r]
                while vals and not vals[-1]:
                    vals.pop()
                if any(vals):
                    rows.append(vals)
            out.append((str(name), rows))
    return out


def workbook_text(rows):
    """Text of the whole workbook as the known-layout readers expect it: each sheet starts with a
    '<sheet> — Page 1 of 1' line (the sheet name is the menu section), one line per row."""
    lines = []
    for name, rr in rows:
        lines.append(f"{name} — Page 1 of 1")
        lines += [" ".join(v for v in r if v) for r in rr]
    return "\n".join(lines)


def excel_pieces(rows, max_rows=None):
    """Parts of a workbook for the AI: one sheet at a time, long sheets cut at an empty-looking break near
    `max_rows` rows (STOCK_RECIPE_ROWS, default 180) so each call stays inside the host's time limit."""
    max_rows = max_rows or int(os.environ.get("STOCK_RECIPE_ROWS", "180") or 180)
    out = []
    for name, rr in rows:
        cur = []
        for r in rr:
            cur.append(r)
            title_like = len([v for v in r if v]) == 1 and not re.search(r"\d", r[0] if r else "")
            if len(cur) >= max_rows and title_like:            # cut before a likely recipe title
                out.append((name, cur[:-1])); cur = [r]
            elif len(cur) >= max_rows * 1.5:
                out.append((name, cur)); cur = []
        if cur:
            out.append((name, cur))
    return [dict(sheet=n, text="\n".join(f"{i + 1}: " + " | ".join(r) for i, r in enumerate(rr))) for n, rr in out]


PROMPT_SHEET = PROMPT.replace("These pages are recipe cards", "This is part of a spreadsheet of recipe cards") + """
The spreadsheet is given row by row ("row number: cell | cell | …"). The sheet name is often the menu section (use it as
the category when no other is given). A recipe may continue from an earlier part: then set continues_previous."""


def read_sheet_piece(piece, api_key=None, model=None, cl=None):
    """One part of a workbook -> recipes (SCHEMA layout)."""
    content = [{"type": "text", "text": f"Sheet: {piece['sheet']}\n\n{piece['text']}"}, {"type": "text", "text": PROMPT_SHEET}]
    return ask(content, SCHEMA, api_key=api_key, model=model, cl=cl).get("recipes", [])


# ------------------------------------------------------------------ linking ingredients to articles with the AI
LINK_SCHEMA = {
    "type": "object",
    "properties": {"links": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "n": {"type": "integer"},
            "code": {"type": ["integer", "null"]},
            "recipe": {"type": ["string", "null"]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "reason": {"type": "string"},
        },
        "required": ["n", "code", "recipe", "confidence", "reason"],
        "additionalProperties": False,
    }}},
    "required": ["links"],
    "additionalProperties": False,
}

LINK_PROMPT = """You link the ingredient lines of a restaurant's recipe cards to its stock control.
Above are (1) the store ARTICLES (MC Materials Control article number | name | stock unit | group) and (2) the
RECIPES the unit already has or is importing (sub-recipes, processed articles "(PA)", standard recipes "(SR)").

For every numbered ingredient below, decide what leaves the store when the dish is made:
- code: the number of the ARTICLE it is – the same product. Wording differs between cards and the article list
  (Onion Red / Onions Red, Corn Oil / Corn Oil Chef, a pack size missing). A different product is NOT a match
  (Lime Juice 1ltr is not Lime Cordial; Chicken Wings are not Chicken Breast); a different size of the same drink is
  only a match when the article list has no better one.
- recipe: instead of an article, the exact name of a RECIPE from the list when the line is a prepared item made from
  that recipe (e.g. "Chips - 250gms (SR)" -> "Chips Accompaniment", "Kachumbari (PA)" -> "Kachumbari").
- Leave both null when nothing in the lists is that ingredient; do not guess.
- confidence: high = certainly the same item; medium = very likely; low = a guess. reason: a few words.
Answer for every ingredient number."""


def _catalogue(masters, recipe_names):
    a = masters.am
    rows = [f"{int(c)} | {r['MC Article Name']} | {r.get('MC Unit', '')} | {r.get('Overgroup', '')}"
            for c, r in a.iterrows() if str(r.get("Active", "Y")) != "N"]
    return ("ARTICLES (number | name | stock unit | group)\n" + "\n".join(rows) +
            "\n\nRECIPES\n" + "\n".join(sorted(set(recipe_names))))


def link_candidates(drafts):
    """Ingredient lines worth asking the AI about: no article found, or a name match that is not exact.
    Returns [dict(name, unit, used_in)] – one per different ingredient name."""
    seen, out = set(), []
    for d in drafts:
        for l in d["lines"]:
            if l.get("code") and (l.get("score") or 0) >= 1.0:            # exact name: no need to ask
                continue
            if not l.get("code") and str(l.get("status", "")).startswith("PA – uses its own recipe"):
                continue
            k = norm(l["ingredient"])
            if k and k not in seen:
                seen.add(k); out.append(dict(name=l["ingredient"], unit=l.get("unit") or "", used_in=d["name"]))
    return out


def link_chunks(cands, size=None):
    size = size or int(os.environ.get("STOCK_LINK_BATCH", "60") or 60)
    return [cands[i:i + size] for i in range(0, len(cands), size)]


def ai_link(chunk, masters, recipe_names, api_key=None, model=None, cl=None):
    """One AI call: ingredients -> {norm(name): dict(code, recipe, confidence, reason)}. The article list is sent as a
    cached block, so the next chunks of the same import read it from the cache."""
    asks = "\n".join(f"{i}. {c['name']} [{c['unit'] or 'no unit'}] (in {c['used_in']})" for i, c in enumerate(chunk, 1))
    content = [{"type": "text", "text": _catalogue(masters, recipe_names), "cache_control": {"type": "ephemeral"}},
               {"type": "text", "text": LINK_PROMPT + "\n\nINGREDIENTS\n" + asks}]
    res = ask(content, LINK_SCHEMA, api_key=api_key, model=model, cl=cl, max_tokens=16000)
    out = {}
    for x in res.get("links") or []:
        n = x.get("n")
        if isinstance(n, int) and 1 <= n <= len(chunk):
            out[norm(chunk[n - 1]["name"])] = x
    return out


def apply_links(drafts, links, masters, recipe_names):
    """Puts the AI's answers into the review rows. High / medium answers are filled in (and marked, to be checked);
    low ones are only shown as a suggestion. Returns how many lines were linked."""
    rnames = {norm(n): n for n in recipe_names}
    types = {norm(d["name"]): d.get("type") for d in drafts}
    n = 0
    for d in drafts:
        for l in d["lines"]:
            x = links.get(norm(l["ingredient"]))
            if not x:
                continue
            conf, why = x.get("confidence"), (x.get("reason") or "").strip()
            code = x.get("code")
            rec = rnames.get(norm(x.get("recipe") or ""))
            if code is not None and int(code) in masters.am.index:
                name = masters.am.loc[int(code), "MC Article Name"]
                if conf == "low":
                    l["status"] = f"AI suggests {int(code)} {name} (low confidence – {why}); choose the article"
                    continue
                mcu = str(masters.am.loc[int(code), "MC Unit"])
                conv = unit_factor(l.get("unit"), mcu) if l.get("unit") else 1.0
                l.update(code=int(code), mc_unit=mcu, conversion=conv, score=1.0 if conf == "high" else 0.85, ai=conf,
                         status=(f"AI match ({conf}): {why}" if conv is not None else f"AI match ({conf}) – type the conversion: '{l.get('unit')}' to {mcu}"))
                n += 1
            elif rec and conf != "low":
                t = types.get(norm(rec)) or (masters.book.type(norm(rec)) if norm(rec) in masters.book.names else "")
                pa = t == "PA"
                mark = "(PA)" if pa else "(SR)"
                note = f"as written: {l['ingredient']}" if norm(l["ingredient"]) != norm(f"{rec} {mark}") else ""
                l.update(ingredient=f"{rec} {mark}", code=None, conversion=None, mc_unit="", ai=conf,
                         note="; ".join(v for v in (l.get("note"), note) if v), status=f"uses the recipe {rec} (AI, {conf}): {why}")
                n += 1
            else:
                l["status"] = (l.get("status") or "") + (f" · AI: {why}" if why else " · AI found no article")
    return n
