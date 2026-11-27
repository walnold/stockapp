"""Builds the master data of RCH – Roast by Carnivore – from its two recipe PDFs:

  * "RCH Cocktail Recipes.pdf"             – MC "Recipes Detailed" report (bar: 58 cocktails / mocktails)
  * "Roast_Food_Menu_Costing_*.pdf"        – the kitchen's menu-costing workbook (food, batches, accompaniments)

and writes data/masters_RCH.xlsx (the unit's own master data, next to the shared masters.xlsx it starts from).
Every dish sold then takes its ingredients out of the kitchen's stock through its recipe, and the daily kitchen count is
checked against what should be left (opening + MC movements − recipe usage of the POS sales).

    python tools/build_rch_masters.py --cocktails "RCH Cocktail Recipes.pdf" --food "Roast_Food_Menu_Costing_September_2026.pdf"
           [--data ../stock_data] [--force] [--setup-unit]

How the PDFs are turned into master data
  * Cocktail ingredients are MC article names: an article with exactly that name in the shared master data (the group
    uses one MC article list) is used with its MC number; any other ingredient becomes a new article.
  * Food ingredients become kitchen articles (counted). Spelling variants on the sheets are joined (Onion Red /
    Onions Red, Chicken Breast (SR) / (PA), Corn Oil / Corn Oil Chef …, see ALIAS). The quantities on the costing
    sheets are what is taken from the store (costed at purchase price), so no preparation / cooking loss is added.
  * Articles that are not in the shared master data get a PROVISIONAL number 990000001 … (marked in Note) until the
    MC number is filled in on Items & recipes → Articles (Change MC number). Numbers already in an earlier
    masters_RCH.xlsx are kept when the file is built again.
  * "(SR)" / "(PA)" lines that have a recipe on the sheets (chips, ugali, rice, creamed spinach, kachumbari, stir-fry
    sauce, ugali fritters) use that recipe; other (PA)/(SR) items (sauces, buns, marinated meats) are stock articles.
  * Batch recipes sold by weight (BBQ wings, beef ribs, pork ribs, platters) are processed articles (PA) with the batch
    yield; each size on the menu (4 pcs 320 g, Beef Ribs 300 gms …) takes its weight from the batch.
  * Platters: the meats are the batch (the sheet's cost per kilo), chips / kachumbari / sauces are added per platter
    (twice on the 1 kg platter) – exactly as the sheet costs them.
  * Selling prices are the sheet's suggested prices incl. taxes – replace them with the POS prices.
"""
import argparse, datetime as dt, os, re, shutil, statistics, sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
sys.path.insert(0, APP)
from dotenv import load_dotenv
load_dotenv(os.path.join(APP, ".env"))              # STOCK_DATA_DIR / DATABASE_URL of this installation
if "--data" in sys.argv[:-1]:
    os.environ["STOCK_DATA_DIR"] = os.path.abspath(sys.argv[sys.argv.index("--data") + 1])
import openpyxl
from klg_daily.settings import DATA
from klg_daily import recipe_pdf as rp, recipes as rcp
from klg_daily.masters import Masters, norm
from klg_daily import masters_edit as me

UNIT = "RCH"
UNIT_NAME = "Roast by Carnivore"
PROVISIONAL = 990000001
NOTE_PROV = "PROVISIONAL number – replace with the MC article number"
SRC_FOOD = "Roast Food Menu Costing Sep 2026 (PDF)"
SRC_BAR = "RCH Cocktail Recipes – MC Recipes Detailed (PDF)"

UNITS = {"kilo": "Kilogram", "kilos": "Kilogram", "kg": "Kilogram", "kgs": "Kilogram", "kilogram": "Kilogram",
         "litre": "Liter", "litres": "Liter", "ltre": "Liter", "ltr": "Liter", "ltrs": "Liter", "liter": "Liter",
         "each": "Each", "pieces": "Each", "piece": "Each", "pcs": "Each", "bunch": "Bunch", "portion": "Portion",
         "tot": "Tot", "bottle": "Bottle", "glass": "Glass", "gms": "Kilogram", "g": "Kilogram"}

# spelling variants on the sheets that are the same store article (keys after removing (PA)/(SR)/-PK marks)
ALIAS = {
    "onion red": "onions red", "beef/pork sausage": "beef/pork sausages", "beef sausages": "beef/pork sausages",
    "eggs yellow york": "eggs yellow yolk", "lime wedges": "lime wedge", "corn oil": "corn oil chef", "tomatoes": "tomato",
    "mushroom": "mushrooms", "flour baker.s white": "flour bakers white", "cheese cheddar sliced": "cheese cheddar",
    "honey refined": "honey - refined", "samosa": "beef samosa 70gms", "basting sauce": "honey basting sauce",
}
# the unit an article is kept in when the sheets disagree (the other lines are taken 1 : 1, as the sheet costs them)
UNIT_OF = {"cream whipped": "Liter", "salt": "Kilogram", "ginger peeled": "Kilogram", "eggs yellow yolk": "Each",
           "onions red": "Kilogram", "lettuce fancy": "Each", "mayonnaise": "Kilogram", "cooking oil liquid": "Liter",
           "garlic processed with oil": "Kilogram", "chips raw": "Kilogram", "peppercorn white ground": "Kilogram",
           "bread crumbs": "Kilogram", "corn oil chef": "Liter"}
# (SR) / (PA) lines that use a recipe on the sheets instead of a stock article
LINKS = {"chips - 250gms": "Chips Accompaniment", "chips accompaniment": "Chips Accompaniment", "chips - 350gms": "Chips",
         "ugali": "Ugali", "creamed spinach": "Creamed Spinach", "rice": "Rice", "kachumbari": "Kachumbari",
         "stir fry sauce": "Stir Fry Sauce", "ugali fritters": "Ugali Fritters", "mash potatoes": "Mash Potatoes"}
NOT_STOCK = {"tea/coffee"}                      # costed on the sheet, but not a counted store article
# menu names on the summary page -> the recipe they are
SUMMARY = {"tamutura": "Muigana Mutura", "whole tilapia fish": "Whole Tilapia", "samosa": "Beef Samosa", "t- bone steak": "T - Bone Steak",
           "fully loaded burger 200gms": "Fully Loaded Burger", "cheesy dribbler burger 200gms": "Cheezy Dribbler Burger",
           "roast grilled burger 200gms": "Roast Grilled Burger", "stir fry noodles beef": "Stir Fried Beef Noodles",
           "stir fry noodles chicken": "Stir Fried Chicken Noodles", "stir fry noodles pork": "Stir Fried Pork Noodles",
           "stir fry noodles vegetables": "Stir Fried Vegetable Noodles", "plain chips": "Chips", "garden salads": "Garden Salad",
           "seasonal mixed vegetable": "Seasonal Mixed Vegetables", "beef salad": "Caesar Salad With Cashew + Beef",
           "chicken salad": "Caesar Salad With Cashew + Chicken", "pork salad": "Caesar Salad With Cashew + Pork",
           "ice cream strawberry": "Strawberry Ice Cream", "ice cream vanilla": "Vanilla Ice Cream",
           "ice cream chocolate": "Chocolate Ice Cream", "ice creams strawberry ripple": "Strawberry Ripple",
           "4 pcs 320g": "Roast BBQ Wings 4 pcs 320g", "8 pcs 640g": "Roast BBQ Wings 8 pcs 640g", "12 pcs 960g": "Roast BBQ Wings 12 pcs 960g"}
# names on the RCH POS (Simphony Menu Engineering report, Nov 2026) -> the recipe they are
POS_ALIASES = {
    "Rib Eye Steak on Bone 375g": "Beef Rib-eye on bone", "600g Pork Ribs": "Pork Ribs 600gms", "300g Pork Ribs": "Pork Ribs 300gms",
    "Half Chicken Chips": "Half Chicken & Chips", "T Bone Steak 500g": "T - Bone Steak", "Grilled Whole Tilapia": "Whole Tilapia",
    "Beef Kata Kata": "Beef Katakata", "Kienyeji Chicken": "Kuku Kienyeji", "600g Beef Ribs": "Beef Ribs 600gms",
    "300g Beef Ribs": "Beef Ribs 300gms", "Chicken Noodles": "Stir Fried Chicken Noodles", "Beef Noodles": "Stir Fried Beef Noodles",
    "Pork Noodles": "Stir Fried Pork Noodles", "Vegetable Noodles": "Stir Fried Vegetable Noodles",
    "1Kg Meat Platter": "Nyama Choma Platter 1kg", "500g Meat Platter": "Nyama Choma Platter 500gms",
    "500g Mbuzi Platter": "Mbuzi Platter 500gms", "1Kg Mbuzi Platter": "Mbuzi Platter 1kg", "Cheezy Dribbler": "Cheezy Dribbler Burger",
    "Grilled Burger": "Roast Grilled Burger", "Seasonal Vegetables": "Seasonal Mixed Vegetables",
    "8Pc Chicken Wings": "Roast BBQ Wings 8 pcs 640g", "4Pc Chicken Wings": "Roast BBQ Wings 4 pcs 320g",
    "12Pc Chicken Wings": "Roast BBQ Wings 12 pcs 960g", "Tamatura": "Muigana Mutura", "Chicken Caesar Salad": "Caesar Salad With Cashew + Chicken",
    "Nyama Breakfast": "Roast Nyama Breakfast",
    "Long Island Classic CSS": "Long Island Classic", "RCH Dawa": "Dawa Classic", "Carnivore Dawa": "Dawa Classic",
    "Cosmopolitan RCH": "Cosmopolitan Classic", "Old Fashioned RCH": "Old Fashion", "Margarita Classic": "Margarita", "Green Detox": "Detox Drink",
}
SUMMARY_BY_CAT = {("nyama choma platters with kachumbari", "500gms"): "Nyama Choma Platter 500gms",
                  ("nyama choma platters with kachumbari", "1kg"): "Nyama Choma Platter 1kg",
                  ("mbuzi platter", "500gms"): "Mbuzi Platter 500gms", ("mbuzi platter", "1kg"): "Mbuzi Platter 1kg"}
BAR_GROUP = {"omen whiskey 750ml": "WHISKY", "bacardi rum spiced 700ml": "RUM", "cap. morgan black": "RUM",
             "blue curacao": "LIQUEURS & SHOTS", "white grape juice 1ltr": "MINERALS & JUICES", "grenadine syrup 750ml": "BAR CONSUMABLES"}
FOOD_GROUPS = [
    ("FOOD – DRY STORE", r"paste|sauce|powder|noodle|flour|\boil\b"),
    ("FOOD – BAKERY", r"\bbun\b|bread|pitta|chapati|focc?accia|samosa|crouton"),
    ("FOOD – DAIRY & EGGS", r"\beggs?\b|cheese|milk|cream|butter|margarine|ripple|yogh?urt"),
    ("FOOD – MEAT & POULTRY", r"bacon|sausage|beef|pork|chicken|capon|kuku|lamb|matumbo|mahuri|t- bone|\bribs?\b|wings|mutton"),
    ("FOOD – FISH & SEAFOOD", r"fish|tilapia|perch|prawn|shrimp|calamari"),
    ("FOOD – FRUIT & VEGETABLES", r"lettuce|carrot|potato|onion|tomato|^pepper (red|green|yellow)|pepper red/|cabbage|chill?ies|chives|"
                                  r"garlic peeled|ginger|spinach|managu|corr?iander|dhania|rosemary|thyme|lime|lemon|avocado|cucumber|"
                                  r"mushroom|celery|leek|marrow|brocc?oll?i|cauliflower|french beans|bean sprout|pineapple|strawberr|"
                                  r"raspberr|coconut|basil|orange|mint"),
]


def key(name, side=None, shared_names=()):
    """The article an ingredient line is: (PA)/(SR)/-PK marks and spelling variants removed. A kitchen-made (PA)
    item whose plain name is a bar article (Lime Juice (PA) vs the bar's Lime Juice) stays a separate article."""
    s = re.sub(r"\(\s*(pa|sr)\s*\)", " ", str(name), flags=re.I)
    s = re.sub(r"\(\s*\d+\s*pc\s*\)", " ", s, flags=re.I)
    s = re.sub(r"\s*-\s*(sr|pk)\s*$", " ", s, flags=re.I)
    s = re.sub(r"-pk\b", " ", s, flags=re.I)
    k = ALIAS.get(norm(s).strip(" -"), norm(s).strip(" -"))
    if side == "food" and rcp.is_pa_name(name) and k in shared_names:
        k += " (pa)"
    return k


def mc_unit(u):
    return UNITS.get(str(u or "").strip().lower().rstrip("."), str(u or "").strip().title())


def weight_kg(label):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(kg|g|gms|grams?)\b", label, re.I)
    if not m:
        return None
    q = float(m.group(1))
    return q if m.group(2).lower() == "kg" else q / 1000


def yield_of(r):
    """(qty, MC unit) of what one batch makes, from YIELD: '8.1kgs', '200gms', '2Ltrs', '18.14' (kg)."""
    q, u = r.get("yield_qty"), str(r.get("yield_unit") or "").lower()
    if not q:
        return None, None
    if u in ("gms", "g", "grams"):
        return q / 1000, "Kilogram"
    return q, mc_unit(u) if u else "Kilogram"


class Articles:
    """Every ingredient of both PDFs, joined into store articles."""
    def __init__(self, shared, old):
        self.shared = shared                       # Masters of the shared masters.xlsx (group MC numbers)
        self.by_name = {norm(a["MC Article Name"]): int(c) for c, a in shared.am.iterrows()}
        self.old = old                             # key -> code from an earlier masters_RCH.xlsx
        self.seen = defaultdict(lambda: dict(names=Counter(), units=Counter(), costs=[], pa=False, bar=False, food=False))

    def key(self, name, side):
        return key(name, side, self.by_name)

    def add(self, name, unit, cost, side):
        k = self.key(name, side)
        s = self.seen[k]
        s["names"][" ".join(str(name).replace("( SR)", "(SR)").split())] += 1
        s["units"][mc_unit(unit)] += 1
        if cost:
            s["costs"].append(cost)
        s["pa"] |= rcp.is_pa_name(name) or bool(re.search(r"-\s*pk\b", name, re.I))
        s[side] = True
        return k

    def finish(self):
        self.code, self.rows, nxt = {}, [], max([PROVISIONAL - 1] + [c for c in self.old.values() if c >= PROVISIONAL]) + 1
        for k in sorted(self.seen):
            s = self.seen[k]
            names = [n for n, _ in s["names"].most_common()]
            hit = next((self.by_name[norm(n)] for n in names if norm(n) in self.by_name), None)
            if hit is not None:
                self.code[k] = hit
                continue
            name = next((n for n in names if re.search(r"\(PA\)", n, re.I)), None) or \
                   next((n for n in names if norm(n) == k), None) or max(names, key=lambda n: (s["names"][n], len(n)))
            if s["pa"] and not rcp.is_pa_name(name) and s["food"]:
                name = re.sub(r"\s*-\s*(SR|PK)\s*$", "", name, flags=re.I) + " (PA)"
            code = self.old.get(k)
            if code is None:
                code, nxt = nxt, nxt + 1
            self.code[k] = code
            unit = UNIT_OF.get(k) or s["units"].most_common(1)[0][0]
            if s["food"]:
                grp = "FOOD – KITCHEN PREPARED (PA / SR)" if s["pa"] else \
                      next((g for g, rx in FOOD_GROUPS if re.search(rx, k)), "FOOD – DRY STORE")
                sub = "Kitchen"
            else:
                grp, sub = BAR_GROUP.get(k, "BAR CONSUMABLES"), "Bar"
            self.rows.append({"MC Article No": code, "MC Article Name": name, "MC Unit": unit, "Overgroup": grp, "Subgroup": sub,
                              "Counted": "N" if k in NOT_STOCK else "Y", "Units per Bottle": 1, "Active": "Y",
                              "Note": NOTE_PROV if code >= PROVISIONAL else None, "Report As": None,
                              "Unit Cost": round(statistics.median(s["costs"]), 2) if s["costs"] else None})
        self.unit_of = {r["MC Article No"]: r["MC Unit"] for r in self.rows}
        for c, a in self.shared.am.iterrows():
            self.unit_of.setdefault(int(c), str(a["MC Unit"]))
        self.cost_of = {}
        for k, s in self.seen.items():
            if s["costs"] and self.code[k] in self.shared.am.index:
                self.cost_of[self.code[k]] = round(statistics.median(s["costs"]), 2)


LINK_UNIT = {"Stir Fry Sauce": "Liter"}          # batch made by volume: a line in kilo is taken 1 kg = 1 litre, as costed


def line_rows(item, ingredients, arts, side, mult=1.0):
    out = []
    for i in ingredients:
        k = arts.key(i["name"], side)
        if k.startswith("water"):
            continue
        unit = i["unit"]
        if k in LINKS and LINKS[k] != item:
            lu = LINK_UNIT.get(LINKS[k])
            conv = 1.0 if lu and rcp.unit_factor(unit, lu) is None else None
            note = "; ".join(x for x in [f"as printed: {i['name']}" if norm(i["name"]) != norm(LINKS[k] + " (SR)") else "",
                                         f"'{unit}' taken as 1 {lu}" if conv else ""] if x) or None
            out.append(dict(Cocktail=item, ing=f"{LINKS[k]} (SR)", code=None, unit=unit, qty=round(i["qty"] * mult, 6), conv=conv,
                            note=note, sub=LINKS[k]))
            continue
        code = arts.code[k]
        au = arts.unit_of.get(code, "")
        conv = rcp.unit_factor(unit, au)
        note = None
        if conv is None:
            conv, note = 1.0, f"printed unit '{unit}' taken as 1 {au} (as costed on the sheet)"
        out.append(dict(Cocktail=item, ing=i["name"], code=code, unit=unit, qty=round(i["qty"] * mult, 6), conv=conv, note=note))
    return out


def build(cocktail_pdf, food_pdf, shared_path, out_path, force=False):
    ct = rp.page_text(cocktail_pdf, 1, rp.page_count(cocktail_pdf))
    ft = rp.page_text(food_pdf, 1, rp.page_count(food_pdf))
    assert rp.known_layout(ct) == "mc", "the cocktail PDF is not an MC 'Recipes Detailed' report"
    assert rp.known_layout(ft) == "costing", "the food PDF is not a menu-costing workbook"
    cocktails = rp.parse_mc_detailed(ct)
    food, summary = rp.parse_costing(ft)
    shared = Masters(shared_path)
    old = {}
    if os.path.exists(out_path):
        if not force:
            raise SystemExit(f"{out_path} exists – add --force to build it again (a backup is kept; MC numbers in it are kept)")
        om = Masters(out_path)
        names = {norm(a["MC Article Name"]) for c, a in shared.am.iterrows()}
        for c, a in om.am.iterrows():
            if int(c) not in shared.am.index:
                old[key(a["MC Article Name"], "food" if a.get("Subgroup") == "Kitchen" else "bar", names)] = int(c)
    arts = Articles(shared, old)
    for r in cocktails:
        for i in r["ingredients"]:
            arts.add(i["name"], i["unit"], i.get("unit_cost"), "bar")
    for r in food:
        for i in r["ingredients"]:
            k = arts.key(i["name"], "food")
            if not k.startswith("water") and not (k in LINKS and LINKS[k] != r["name"]):
                arts.add(i["name"], i["unit"], i.get("unit_cost"), "food")
    arts.finish()

    menu, lines, aliases, checks = [], [], [], []
    summ = {}
    for s in summary:
        nm = SUMMARY_BY_CAT.get((norm(s["category"]), norm(s["name"]))) or SUMMARY.get(norm(s["name"])) or s["name"]
        summ[norm(nm)] = s
        if norm(nm) != norm(s["name"]) and (norm(s["category"]), norm(s["name"])) not in SUMMARY_BY_CAT:
            aliases.append({"POS Name": s["name"], "Use Recipe": nm})

    def add_menu(name, typ, cat, portions=None, makes=None, makes_unit=None, price=None, active="Y", source=SRC_FOOD, note=None, pdf_cost=None, src=None):
        s = summ.get(norm(name))
        if s and s.get("price"):
            price = s["price"]
        menu.append({"Menu Item": name, "Type": typ, "Category": cat, "Selling Price": round(price, 2) if price else None,
                     "Portions": portions, "Makes (batch qty)": makes, "Makes (unit)": makes_unit, "Active": active, "Source": source,
                     "Note": note or ("suggested price from the costing sheet – check against the POS" if price and typ != "PA" else None)})
        checks.append((name, pdf_cost if pdf_cost is not None else (s["cost"] if s else None), src))

    # ---------------------------------------------------------------- bar
    for r in cocktails:
        est = "estimate" in r["name"].lower()
        add_menu(r["name"], "PA" if est else "Cocktail", "Cocktails", portions=r["portions"], source=SRC_BAR, active="N" if est else "Y",
                 note="estimate on the MC report – not on the menu" if est else None, pdf_cost=r["printed_total"], src=r)
        lines += line_rows(r["name"], r["ingredients"], arts, "bar")
        if norm(r["printed_name"]) != norm(r["name"]):
            aliases.append({"POS Name": r["printed_name"], "Use Recipe": r["name"]})

    # ---------------------------------------------------------------- kitchen
    done = set()
    for r in food:
        name, cat = r["name"], r["category"]
        if norm(name) in done:                     # Beef Meat Ribs is printed twice (300 g and 600 g portions)
            continue
        done.add(norm(name))
        yq, yu = yield_of(r)
        # a size table ("4 pcs 320g", "Pork Ribs 300gms") sells a batch by weight; a dish of one portion only repeats its own cost
        sizes = [z for z in r.get("sizes") or [] if weight_kg(z["label"])] if not r.get("portions") else []
        tot = r.get("printed_total")
        if r.get("sizes") and tot and abs(sum(i["total"] or 0 for i in r["ingredients"]) - tot) > 0.05 and r.get("cost_per"):
            # platter: the printed total is the meats only; chips, kachumbari and sauces are added per platter
            cum, cut = 0.0, None
            for n, i in enumerate(r["ingredients"]):
                cum += i["total"] or 0
                if abs(cum - tot) < 0.05:
                    cut = n + 1
                    break
            batch, extra = r["ingredients"][:cut], r["ingredients"][cut:]
            makes = round(tot / r["cost_per"], 3)
            add_menu(name, "PA", cat, makes=makes, makes_unit="Kilogram",
                     note=f"meats of the platter; the sheet costs {makes} kg (printed YIELD {r['yield_qty']} kg)")
            lines += line_rows(name, batch, arts, "food")
            title = "Nyama Choma Platter" if name.lower().startswith("meat") else name
            for z in r["sizes"]:
                kg = weight_kg(z["label"]) or 1.0
                mult = 2 if kg >= 1 else 1
                nm = f"{title} {z['label'].replace('500g', '500gms')}"
                add_menu(nm, "Food", cat, portions=1, price=z.get("price"), pdf_cost=z["cost"])
                lines.append(dict(Cocktail=nm, ing=f"{name} (PA)", code=None, unit="Kilo", qty=kg, conv=None, note=None, sub=name))
                lines += line_rows(nm, extra, arts, "food", mult)
            continue
        if sizes or (yq and not r.get("portions")) or norm(name) in ("beef meat ribs", "stir fry sauce", "chips accompaniment"):
            if norm(name) == "beef meat ribs":
                sizes = [dict(label="Beef Ribs 300gms", cost=318.07, price=None), dict(label="Beef Ribs 600gms", cost=636.15, price=None)]
            typ_portions = r.get("portions") if norm(name) == "chips accompaniment" else None
            mq, mu = (yq, yu) if yq else (1.0, "Kilogram")
            add_menu(name, "PA", cat, portions=typ_portions, makes=mq, makes_unit=mu, note="batch – used by the items below" if sizes else None,
                     pdf_cost=None)
            lines += line_rows(name, r["ingredients"], arts, "food")
            for z in sizes:
                lab = z["label"]
                nm = lab if re.match(r"^(beef|pork) ribs", lab, re.I) else f"{name} {lab}"
                add_menu(nm, "Food", cat, portions=1, price=z.get("price"), pdf_cost=z["cost"])
                lines.append(dict(Cocktail=nm, ing=f"{name} (PA)", code=None, unit="Kilo", qty=weight_kg(lab), conv=None, note=None, sub=name))
            continue
        price = r.get("selling_price") or next((z["price"] for z in r.get("sizes") or [] if z.get("price")), None)
        add_menu(name, "Food", cat, portions=r.get("portions") or 1, makes=yq, makes_unit=yu, price=price,
                 pdf_cost=r.get("cost_per") if (r.get("portions") or 1) != 1 else (r.get("printed_total") or r.get("cost_per")), src=r)
        lines += line_rows(name, r["ingredients"], arts, "food")
    # the summary's "Mashed Potatoes" is a 350 g portion of the Mash Potatoes batch (0.6 kg)
    add_menu("Mashed Potatoes", "Food", "Accompaniments", portions=1, note="350 g portion of Mash Potatoes")
    lines.append(dict(Cocktail="Mashed Potatoes", ing="Mash Potatoes (SR)", code=None, unit="Kilo", qty=0.35, conv=None, note=None, sub="Mash Potatoes"))

    write(shared_path, out_path, arts, menu, lines, aliases)
    return arts, menu, lines, aliases, checks, summary


def write(shared_path, out_path, arts, menu, lines, aliases):
    tmp = out_path + ".building.xlsx"
    if os.path.exists(out_path):
        print("previous file kept in", me.backup(out_path))
    shutil.copy2(shared_path, tmp)                 # always rebuilt from the shared file; numbers carried over in build()
    wb = openpyxl.load_workbook(tmp)

    def rewrite(title, cols, rows):
        if title in wb.sheetnames:
            del wb[title]
        ws = wb.create_sheet(title)
        for j, c in enumerate(cols, 1):
            ws.cell(1, j, c)
        for i, r in enumerate(rows, 2):
            for j, c in enumerate(cols, 1):
                ws.cell(i, j, r.get(c))
        return ws

    # articles: the shared list (group MC numbers) with the RCH costs, then the new kitchen / bar articles
    ws = wb["ArticleMaster"]
    h = me._headers(ws, me.ARTICLE_COLS + ["Unit Cost", "Prep Loss %", "Cooking Loss %"])
    for row, d in me._rows(ws, h):
        c = me._num(d.get("MC Article No"))
        if c and int(c) in arts.cost_of:
            ws.cell(row, h["Unit Cost"], arts.cost_of[int(c)])
    for r in arts.rows:
        row = ws.max_row + 1
        for k, v in r.items():
            ws.cell(row, h[k], v)
    rewrite("Recipes", me.RECIPE_COLS, [{"Cocktail": l["Cocktail"], "Ingredient (as in recipe)": l["ing"], "MC Article No": l["code"],
                                         "Recipe Unit": l["unit"], "Recipe Qty": l["qty"], "Conversion": l["conv"], "Note": l.get("note")}
                                        for l in lines])
    rewrite("Menu", me.MENU_COLS, menu)
    have = {norm(a["POS Name"]) for a in aliases}
    recipes_ = {norm(x["Menu Item"]) for x in menu}
    for pos, rec in POS_ALIASES.items():
        assert norm(rec) in recipes_, f"POS alias {pos} -> unknown recipe {rec}"
        if norm(pos) not in have:
            aliases.append({"POS Name": pos, "Use Recipe": rec})
    rewrite("RecipeAliases", me.ALIAS_COLS, aliases)
    ex = wb["ExcludeDocs"]                         # KLG's excluded MC documents do not apply here
    if ex.max_row > 1:
        ex.delete_rows(2, ex.max_row - 1)
    cs = wb["CountSheet"]
    hc = me._headers(cs)
    sections = {norm(v).replace("liqueurs", "liquers"): v for v in [cs.cell(i, hc["Section"]).value for i in range(2, cs.max_row + 1)] if v}
    for r in sorted([r for r in arts.rows if r["Counted"] == "Y"], key=lambda r: (r["Subgroup"], r["Overgroup"], r["MC Article Name"])):
        row = cs.max_row + 1
        sec = r["Overgroup"].replace("FOOD – ", "KITCHEN – ") if r["Subgroup"] == "Kitchen" else \
              sections.get(norm(r["Overgroup"]).replace("liqueurs", "liquers"), r["Overgroup"])
        cs.cell(row, hc["Section"], sec)
        cs.cell(row, hc["Printed name"], r["MC Article Name"])
    rd = wb["README"]
    rd.cell(rd.max_row + 2, 1, f"{UNIT} – {UNIT_NAME}: built {dt.date.today():%d %b %Y} by tools/build_rch_masters.py from the cocktail "
                               f"(MC Recipes Detailed) and food (menu costing) PDFs. Articles numbered 99000xxxx are PROVISIONAL: "
                               f"enter the MC article number on Items & recipes → Articles. Recipe quantities are as taken from "
                               f"the store, so no preparation / cooking loss is added.")
    wb.save(tmp)
    os.replace(tmp, out_path)


def setup_unit(data_dir):
    """Creates unit RCH with its outlets Bar (bar) and Kitchen (kitchen) in the app's database, if missing."""
    from klg_daily.store import Store
    s = Store()
    if UNIT not in set(s.org.restaurants(active_only=False).code):
        s.org.add_restaurant(UNIT, UNIT_NAME, "setup")
        print(f"unit {UNIT} – {UNIT_NAME} created")
    have = set(s.org.bars(UNIT, active_only=False).name)
    for name, kind in (("Bar", "Standard"), ("Kitchen", "Kitchen")):
        if name not in have:
            print("outlet", s.org.add_bar(UNIT, name, "setup", kind=kind), f"({kind}) created")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cocktails", required=True)
    ap.add_argument("--food", required=True)
    ap.add_argument("--data", default=DATA, help=f"the app's data folder holding masters.xlsx (default: STOCK_DATA_DIR = {DATA})")
    ap.add_argument("--force", action="store_true", help="build masters_RCH.xlsx again (backup kept, MC numbers kept)")
    ap.add_argument("--setup-unit", action="store_true", help="also create unit RCH with outlets Bar and Kitchen in the database")
    a = ap.parse_args()
    shared, out = os.path.join(a.data, "masters.xlsx"), os.path.join(a.data, f"masters_{UNIT}.xlsx")
    arts, menu, lines, aliases, checks, summary = build(a.cocktails, a.food, shared, out, a.force)
    m = Masters(out)
    bad, priced = [], []
    for name, pdf, src in checks:
        c = m.book.costing(norm(name))
        if c["issues"]:
            bad.append(f"  {name}: " + "; ".join(f"{d['ingredient']}: {d['status']}" for d in c["issues"]))
        if src:
            # quantity check: what this recipe takes from stock, priced at the card's own prices, must give the card's cost
            p = src.get("portions") or 1
            parsed = [i for i in src["ingredients"] if not key(i["name"]).startswith("water")]
            side = "bar" if src.get("type") == "Cocktail" else "food"
            linked = [arts.key(i["name"], side) in LINKS for i in parsed]
            direct = [d for d in c["lines"] if not d.get("via")]
            plain = [i for i, l in zip(parsed, linked) if not l]
            card = sum(i["total"] or 0 for i in parsed) / p
            if len(direct) != len(plain):
                bad.append(f"  {name}: {len(direct)} article lines here, {len(plain)} on the card")
                continue
            here = sum((d.get("per_portion") or 0) / (d.get("conversion") or 1) * (i["unit_cost"] or 0) for d, i in zip(direct, plain)) \
                + sum(i["total"] or 0 for i, l in zip(parsed, linked) if l) / p
            if abs(here - card) > max(0.05, 0.002 * card):
                bad.append(f"  {name}: quantities give {here:.2f} at the card's prices, the card {card:.2f}")
            elif pdf and c["cost"] is not None and abs(c["cost"] - pdf) > max(0.5, 0.01 * pdf):
                priced.append(f"  {name}: {c['cost']:.2f} at one cost per article, {pdf:.2f} on the card")
        elif pdf and c["cost"] is not None and abs(c["cost"] - pdf) > max(0.5, 0.01 * pdf):
            priced.append(f"  {name}: {c['cost']:.2f} at one cost per article, {pdf:.2f} on the sheet")
    new = [r for r in arts.rows if r["MC Article No"] >= PROVISIONAL]
    print(f"{out}\n  {sum(1 for x in menu if x['Type'] == 'Cocktail')} cocktails, {sum(1 for x in menu if x['Type'] == 'Food')} food items, "
          f"{sum(1 for x in menu if x['Type'] == 'PA')} batches (PA); {len(lines)} recipe lines; {len(aliases)} POS aliases")
    print(f"  articles: {len(arts.code) - len(arts.rows)} found in the shared MC list, {len(arts.rows)} added "
          f"({len(new)} with a provisional number)")
    print(f"  quantities checked against the PDFs: {len(checks) - len(bad)} of {len(checks)} items agree" + (":" if bad else ""))
    for b in bad:
        print(b)
    if priced:
        print(f"  {len(priced)} item(s) cost differently only because the sheets price the same article differently on "
              f"different cards (the app keeps one cost per article – the median):")
        for b in priced:
            print(b)
    if a.setup_unit:
        setup_unit(a.data)


if __name__ == "__main__":
    main()
