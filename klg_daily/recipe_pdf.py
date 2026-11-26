"""Reading recipe cards (food, cocktails, processed articles) from a PDF.

1. The PDF is cut into small pieces (STOCK_RECIPE_PAGES pages each, default 1) so that each AI call fits inside a web
   host's request time limit; the browser asks for one piece at a time (like the count-sheet scans).
2. Each piece is read by Claude (Anthropic API, model STOCK_RECIPE_MODEL) into a fixed JSON layout: item, type,
   portions / batch yield, price, and every ingredient with quantity, unit, (PA) mark and any loss written on the card.
   Without an API key the PDF's own text is read with simple rules instead (typed PDFs only – scans need the AI).
3. A recipe that runs over two pieces is joined up again by its name.
4. Every ingredient is matched to an MC article (name similarity) or to a processed-article recipe, and shown for
   review. Nothing is saved until the reviewer presses Save."""
import base64, difflib, json, os, re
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
    import anthropic
    cl = cl or client(api_key)
    with open(file, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode()
    req = dict(model=model or MODEL(), max_tokens=32000,
               output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
               messages=[{"role": "user", "content": [
                   {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
                   {"type": "text", "text": PROMPT}]}])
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
        raise RuntimeError("the AI declined to read these pages")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("these pages hold more than one reply can carry – set STOCK_RECIPE_PAGES=1 and read again")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    return json.loads(text).get("recipes", [])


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
    pa_names = {base_name(n) for k, n in masters.book.names.items() if masters.book.type(k) == "PA"}
    pa_names |= {base_name(r["name"]) for r in recipes if r.get("type") == "PA" or is_pa_name(r.get("name"))}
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
