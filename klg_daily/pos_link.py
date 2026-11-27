"""Linking POS item names to recipes or MC articles with the AI.

POS names rarely equal the recipe names (POS "600g Pork Ribs (11090005)", recipe "Pork Ribs 600gms"; POS "Tot Tequila
Silver", article "Tequila Jose Cuervo Silver"). The POS items that the stock report cannot use are sent, a batch at a
time, with the unit's recipes and article list; the AI suggests for each either the recipe it is (saved as a recipe
alias) or the article and the quantity per item sold (saved in the POS map). Nothing is saved until someone ticks the
suggestion and presses Save; suggestions are kept per unit in data/work/pos_links/<unit>.json until then."""
import json, os
from .masters import norm
from . import recipe_pdf as rp

SCHEMA = {
    "type": "object",
    "properties": {"links": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "n": {"type": "integer"},
            "recipe": {"type": ["string", "null"]},
            "code": {"type": ["integer", "null"]},
            "qty": {"type": ["number", "null"]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "reason": {"type": "string"},
        },
        "required": ["n", "recipe", "code", "qty", "confidence", "reason"],
        "additionalProperties": False,
    }}},
    "required": ["links"],
    "additionalProperties": False,
}

PROMPT = """You link the items sold on a restaurant's POS (Simphony) to its stock control.
Above are the unit's RECIPES (menu items, cocktails and batches whose ingredients are taken from stock when sold) and its
store ARTICLES (MC article number | name | stock unit | group).

For every numbered POS item below say what leaves the stock when one is sold:
- recipe: the exact name of the RECIPE that is this menu item, when one fits ("600g Pork Ribs" -> "Pork Ribs 600gms",
  "Beef Kata Kata" -> "Beef Katakata", "8Pc Chicken Wings" -> a wings recipe of 8 pieces). Sizes / weights / piece
  counts must agree.
- otherwise code + qty: the ARTICLE sold as it is, and how many of its stock units one POS item takes
  ("Tot Tequila Silver" -> the tequila article in Tot, qty 1; a 750 ml bottle sold whole when stock is in Tot -> qty 30;
  a glass of wine when stock is in bottles -> qty 0.2; "Coca Cola" -> the Coca Cola bottle, qty 1).
- leave all three null when nothing fits (e.g. a dish that has no recipe yet, a service charge, a package): do not guess.
- confidence: high = certainly that item; medium = very likely; low = a guess. reason: a few words.
Answer for every POS item number."""


def _catalogue(masters):
    recs = [f"{v.get('name') or k} | {masters.book.type(k)} | {v.get('category') or ''}" for k, v in masters.menu.items()] or \
           [n for n in masters.book.names.values()]
    arts = [f"{int(c)} | {r['MC Article Name']} | {r.get('MC Unit', '')} | {r.get('Overgroup', '')}"
            for c, r in masters.am.iterrows() if str(r.get("Active", "Y")) != "N"]
    return "RECIPES (name | type | category)\n" + "\n".join(recs) + "\n\nARTICLES (number | name | stock unit | group)\n" + "\n".join(arts)


def suggest(items, masters, api_key=None, cl=None, model=None):
    """items: [dict(item, line_type, qty, outlets)] -> {norm(item): dict(item, line_type, recipe, code, qty, confidence, reason)}."""
    asks = "\n".join(f"{i}. {x['item']} [{x.get('line_type') or 'Customer'}; sold {x.get('qty') or 0:g}; {x.get('outlets') or ''}]"
                     for i, x in enumerate(items, 1))
    content = [{"type": "text", "text": _catalogue(masters), "cache_control": {"type": "ephemeral"}},
               {"type": "text", "text": PROMPT + "\n\nPOS ITEMS\n" + asks}]
    res = rp.ask(content, SCHEMA, api_key=api_key, model=model, cl=cl, max_tokens=16000)
    recipes = {norm(v.get("name") or k): (v.get("name") or k) for k, v in masters.menu.items()}
    recipes.update({k: n for k, n in masters.book.names.items()})
    out = {}
    for x in res.get("links") or []:
        n = x.get("n")
        if not isinstance(n, int) or not 1 <= n <= len(items):
            continue
        it = items[n - 1]
        rec = recipes.get(norm(x.get("recipe") or ""))
        code = x.get("code")
        code = int(code) if code is not None and int(code) in masters.am.index else None
        s = dict(item=it["item"], line_type=it.get("line_type") or "Customer", confidence=x.get("confidence") or "low",
                 reason=(x.get("reason") or "").strip(), recipe=rec, code=None if rec else code,
                 qty=(float(x["qty"]) if x.get("qty") else 1.0) if (code and not rec) else None)
        if s["code"]:
            s["article"] = str(masters.am.loc[s["code"], "MC Article Name"]); s["unit"] = str(masters.am.loc[s["code"], "MC Unit"])
        out[norm(it["item"])] = s
    return out


def _file(work, rcode):
    d = os.path.join(work, "pos_links")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{rcode}.json")


def load(work, rcode):
    try:
        with open(_file(work, rcode), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(work, rcode, data):
    p = _file(work, rcode)
    tmp = p + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, p)
