"""Items & recipes: what is missing from the inventory master, and editing articles, the POS map, count-sheet names,
recipes (cocktails, food, processed articles) and the menu in masters.xlsx (backed up before every change, every change
audited). Recipes can also be read from a PDF (recipe_pdf.py) and reviewed before they are saved."""
import datetime as dt, os, re, shutil, time
import pandas as pd
from flask import render_template, request, redirect, url_for, jsonify, abort
from klg_daily import engine, masters_edit as me_, recipe_pdf, recipes as rcp
from klg_daily.cli import masters_path, DATA
from klg_daily.masters import norm
from klg_daily.unit import TAX_FACTOR
from klg_daily.store import sha256
from .core import (store, selection, masters, login_required, need, cached, ok, err, warn, info, current_user, is_admin, can,
                   save_upload, new_job, job_read, job_write, job_lock, WORK, log)

TABS = [("missing", "Not in inventory"), ("articles", "Articles"), ("posmap", "POS map"), ("food", "Food recipes"),
        ("cocktails", "Cocktail recipes"), ("costing", "Menu costing"), ("import", "Import recipes (PDF)"), ("countnames", "Count-sheet names")]


# recipe tabs and the recipe types each shows ("recipes" = all, kept for old links); processed articles are kitchen food
RTAB = {"food": ("Food", "PA"), "cocktails": ("Cocktail",), "recipes": rcp.TYPES}


def rtab(rtype):
    """The tab a recipe of this type is shown in."""
    return "cocktails" if rtype == "Cocktail" else "food"


def _units(m):
    return {int(c): str(r["MC Unit"]) for c, r in m.am.iterrows()}


def _pa_names(m):
    """Recipes an ingredient line can use instead of an MC article: processed articles (PA) and dishes that are also
    sub-recipes ("Chips (SR)", "Rice (SR)")."""
    pa = [n for k, n in m.book.names.items() if m.book.type(k) == "PA"]
    return pa + sorted(n for k, n in m.book.names.items() if m.book.type(k) != "PA" and m.book.lines.get(k))


def _lines_from(f, prefix):
    """Recipe lines from a form: <prefix>ingredient[], article[], unit[], qty[], conv[], prep[], cook[], note[]."""
    g = lambda k: f.getlist(f"{prefix}{k}[]")
    cols = [g(k) for k in ("ingredient", "article", "unit", "qty", "conv", "prep", "cook", "note")]
    n = max((len(c) for c in cols), default=0)
    at = lambda c, i: c[i] if i < len(c) else ""
    return [dict(ingredient=at(cols[0], i).strip(), code=_code(at(cols[1], i)), unit=at(cols[2], i).strip(), qty=at(cols[3], i),
                 conversion=at(cols[4], i), prep=at(cols[5], i), cook=at(cols[6], i), note=at(cols[7], i)) for i in range(n)]


def costing_table(m, kind=None):
    """One line per menu item / PA: cost of one portion (a PA: one batch), menu price, cost %, gross profit."""
    rows = []
    r2 = lambda v, n=2: None if v is None else round(v, n)
    for k in sorted(m.book.names, key=lambda x: m.book.names[x].lower()):
        c = m.book.costing(k, TAX_FACTOR)
        if kind and c["type"] != kind:
            continue
        pa = c["type"] == "PA"
        rows.append({"Item": c["name"], "Type": c["type"], "Category": c["category"],
                     "Portions / makes": (f"{rcp.num(c['yield_qty']) or '?'} {c['yield_unit']}".strip() if pa else c["portions"]),
                     ("Cost / portion (KES)"): r2(c["cost"]), "Menu price (KES)": None if pa else c["price"],
                     "Price excl. VAT & levy": None if pa else r2(c["price_net"]),
                     "Cost %": None if pa else r2(c["cost_pct"], 1), "GP / portion (KES)": None if pa else r2(c["gp"]),
                     "Lines not deducted": len(c["issues"]) or None, "Lines without a cost": len(c["uncosted"]) or None})
    return pd.DataFrame(rows)


def recipe_detail(m, name):
    c = m.book.costing(norm(name), TAX_FACTOR)
    r = lambda v, n=4: None if v is None else round(v, n)
    rows = [{"Ingredient": d.get("ingredient"), "Through PA": d.get("via") or "",
             "MC article": f"{d['code']} {d.get('article') or ''}" if d.get("code") else "",
             "Recipe qty": d.get("qty"), "Recipe unit": d.get("recipe_unit"), "Net (MC units)": r(d.get("net")),
             "Prep loss %": d.get("prep"), "Cooking loss %": d.get("cook"), "Yield %": r(d.get("yield_pct"), 1),
             "Issued per portion": r(d.get("per_portion")), "MC unit": d.get("mc_unit"), "Unit cost": d.get("unit_cost"),
             "Cost / portion": r(d.get("cost_portion"), 2), "Status": d.get("status")} for d in c["lines"]]
    return c, pd.DataFrame(rows)


def _code(v):
    """'2150013 – Mura Tatu 330ml (Bottle)' or '2150013' -> 2150013"""
    m = re.match(r"\s*(\d{5,9})", str(v or ""))
    return int(m.group(1)) if m else None


def _article_options(m):
    a = m.am.reset_index()
    return [f"{int(r['MC Article No'])} – {r['MC Article Name']} ({r['MC Unit']})" for _, r in a.sort_values("MC Article Name").iterrows()]


def mc_not_in_master(s, m, bars):
    if not bars:
        return pd.DataFrame()
    ph = ",".join("?" * len(bars))
    d = s.q(f"SELECT mc_code, code, article, bar, COUNT(*) lines, MIN(date) first, MAX(date) last, SUM(qty) qty FROM mc_lines WHERE bar IN ({ph}) "
            "GROUP BY mc_code, code, article, bar", *bars)
    if d.empty:
        return d
    d = d[~d.mc_code.isin(m.am.index) & ~d.code.isin(m.am.index)]
    if d.empty:
        return d
    g = d.groupby(["mc_code", "article"], as_index=False).agg(bars=("bar", lambda x: ", ".join(sorted(set(x)))), lines=("lines", "sum"),
                                                              first=("first", "min"), last=("last", "max"), qty=("qty", "sum"))
    return g.sort_values("last", ascending=False)


def pos_not_mapped(s, m, bars, day):
    """POS items sold this month (all outlets) that the report cannot turn into stock: no POS map, or a cocktail with no recipe."""
    start = day.replace(day=1)
    rows = []
    for b in bars:
        p = engine.pos_daily(s, b, start, day)
        if p.empty:
            continue
        g = p.groupby(["item", "line_type"], as_index=False)[["qty", "amount"]].sum()
        for r in g.itertuples(index=False):
            rn = m.aliases.get(norm(r.item), r.item)
            has_recipe = norm(rn) in m.recipes
            if r.line_type == "Cocktail" or (r.line_type == "Staff" and has_recipe):
                if not has_recipe or not m.recipes.get(norm(rn)):
                    rows.append(dict(item=r.item, line_type=r.line_type, outlet=b, qty=r.qty, amount=r.amount,
                                     issue="cocktail with no recipe" if not has_recipe else "recipe has no usable ingredient lines"))
                continue
            who = "Staff" if r.line_type == "Staff" else "Customer"
            hit = m.posmap.get((who, norm(r.item))) or m.posmap.get(("Customer" if who == "Staff" else "Staff", norm(r.item)))
            if (not hit or hit[0] is None) and has_recipe:             # a dish (or drink) sold through its recipe
                if not m.recipes.get(norm(rn)):
                    rows.append(dict(item=r.item, line_type=r.line_type, outlet=b, qty=r.qty, amount=r.amount, issue="recipe has no usable ingredient lines"))
                continue
            if not hit or hit[0] is None:
                rows.append(dict(item=r.item, line_type=r.line_type, outlet=b, qty=r.qty, amount=r.amount,
                                 issue="no POS map or recipe" if s.org.bar_kind(b) in ("Kitchen", "Event Kitchen") else "no POS map"))
            elif hit[0] not in m.am.index and m.roll(hit[0]) not in m.am.index:
                rows.append(dict(item=r.item, line_type=r.line_type, outlet=b, qty=r.qty, amount=r.amount, issue=f"mapped to {hit[0]}, which is not in the inventory"))
    if not rows:
        return pd.DataFrame()
    d = pd.DataFrame(rows)
    return d.groupby(["item", "line_type", "issue"], as_index=False).agg(outlets=("outlet", lambda x: ", ".join(sorted(set(x)))),
                                                                         qty=("qty", "sum"), amount=("amount", "sum")).sort_values("amount", ascending=False)


def broken_links(m):
    """Lines in POSMap / Recipes / CountNames that point to an MC number that is not in ArticleMaster."""
    out = []
    for (src, name), (code, q) in m.posmap.items():
        if code is not None and code not in m.am.index:
            out.append(dict(sheet="POSMap", name=name, source=src, mc_article_no=code))
    for ck, lines in m.recipes.items():
        for code, q in lines:
            if code not in m.am.index and m.roll(code) not in m.am.index:
                out.append(dict(sheet="Recipes", name=ck, source="", mc_article_no=code))
    for name, (code, f) in m.countnames.items():
        if code not in m.am.index:
            out.append(dict(sheet="CountNames", name=name, source="", mc_article_no=code))
    return pd.DataFrame(out)


def unmatched_count_names(m):
    cs = m.count_sheet["Printed name"].dropna().astype(str)
    return [n for n in cs if m.resolve_count_name(n)[0] is None]


def register(app):

    @app.route("/items", methods=["GET", "POST"])
    @login_required
    def items():
        sel = selection(); s = store(); m = masters()
        path = masters_path(sel["rcode"])
        tab = request.values.get("tab", "missing")
        if request.method == "POST":
            need("masters")
            try:
                msg = _post(request.form, path, s, m)
                if msg:
                    ok(msg)
            except me_.MastersLocked as e:
                err(str(e))
            except Exception as e:
                err(f"Not saved: {e}")
            back = request.form.get("back") or url_for("items", tab=tab)
            return redirect(back)
        m = masters()                               # re-read after a change
        ctx = dict(page_title="Items & recipes", tab=tab, tabs=TABS, rtab=rtab, path=path, art_opts=_article_options(m),
                   units=sorted(set(m.am["MC Unit"].dropna().astype(str))), overgroups=sorted(set(m.am["Overgroup"].dropna().astype(str))),
                   subgroups=sorted(set(m.am["Subgroup"].dropna().astype(str))), editable=can("masters"),
                   own_file=os.path.basename(path) != "masters.xlsx", rname=sel["rname"], rcode=sel["rcode"], admin=can("unit"))
        bars = sel["bars"].bar_key.tolist()
        if tab == "missing":
            ctx.update(mc_new=cached("mcnew", (sel["rcode"],), lambda: mc_not_in_master(s, m, bars)),
                       pos_new=cached("posnew", (sel["rcode"], str(sel["day"])), lambda: pos_not_mapped(s, m, bars, sel["day"])),
                       ai_ready=bool(os.environ.get("ANTHROPIC_API_KEY")), ai_batch=int(os.environ.get("STOCK_LINK_BATCH", "60") or 60),
                       ai_sug=_pos_ai_open(sel["rcode"]),
                       broken=broken_links(m), cnames=unmatched_count_names(m), recipe_names=sorted(m.recipes))
        elif tab == "articles":
            a = m.am.reset_index()
            code = _code(request.args.get("code"))
            cur = a[a["MC Article No"] == code].iloc[0].to_dict() if code and (a["MC Article No"] == code).any() else None
            new = {"MC Article No": request.args.get("new", ""), "MC Article Name": request.args.get("name", "")} if request.args.get("new") else None
            ctx.update(a=a, cur=cur, new=new)
        elif tab == "posmap":
            pm = pd.DataFrame([(k[1], k[0], v[0], m.name(v[0]) if v[0] else "", v[1]) for k, v in m.posmap.items()],
                              columns=["POS name (normalised)", "Source", "MC Article No", "MC article", "Qty per item sold"])
            ctx.update(pm=pm, pre_item=request.args.get("item", ""))
        elif tab in RTAB:
            rc = me_.recipes(path)
            pick = request.args.get("c")
            new_name = request.args.get("new")
            rtypes = RTAB[tab]
            # an item opened in the other recipe tab goes to its own tab
            ptype = m.book.type(norm(pick)) if pick and norm(pick) in m.book.names else (
                request.args.get("ntype") or ("PA" if rcp.is_pa_name(new_name) else None) if new_name else None)
            if ptype and ptype not in rtypes:
                return redirect(url_for("items", **{**request.args.to_dict(), "tab": rtab(ptype)}))
            lines = pd.DataFrame()
            if pick and len(rc):
                lines = rc[rc["Cocktail"].astype(str).str.strip().map(norm) == norm(pick)]
            al = pd.DataFrame([(k, v) for k, v in m.aliases.items() if m.book.type(norm(v)) in rtypes], columns=["POS name (normalised)", "Uses recipe"])
            want = request.args.get("type", "")
            rlist = [(n, m.book.type(k), len(m.book.lines.get(k, []))) for k, n in m.book.names.items()]
            rlist = sorted([x for x in rlist if x[1] in rtypes and (not want or x[1] == want)], key=lambda x: x[0].lower())
            if pick:
                item = dict(m.book.info(norm(pick)))
                item["type"] = m.book.type(norm(pick))
            else:
                item = {"type": request.args.get("ntype") or ("PA" if rcp.is_pa_name(new_name) else rtypes[0] if tab != "recipes" else "Food")}
            det = recipe_detail(m, pick) if pick and norm(pick) in m.book.names else (None, pd.DataFrame())
            ctx.update(names=sorted(m.book.names.values(), key=str.lower), rlist=rlist, want=want, pick=pick, new_name=new_name, lines=lines,
                       aliases=al, item=item, cost=det[0], cost_lines=det[1], tax=TAX_FACTOR, types=rcp.TYPES, rtypes=rtypes, pa_names=_pa_names(m),
                       categories=sorted({str(v.get("category")) for v in m.menu.values() if v.get("category")}),
                       article_label={int(c): f"{int(c)} – {r['MC Article Name']} ({r['MC Unit']})" for c, r in m.am.iterrows()},
                       mc_unit=_units(m))
        elif tab == "costing":
            want = request.args.get("type", "")
            ctx.update(ct=costing_table(m, want or None), want=want, types=rcp.TYPES, tax=TAX_FACTOR,
                       nocost=int(pd.to_numeric(m.am["Unit Cost"], errors="coerce").isna().sum()) if "Unit Cost" in m.am.columns else len(m.am))
        elif tab == "import":
            ctx.update(has_key=bool(os.environ.get("ANTHROPIC_API_KEY")), model=recipe_pdf.MODEL(), per=recipe_pdf.PAGES_PER_STEP())
        elif tab == "countnames":
            cn = pd.DataFrame([(k, v[0], m.name(v[0]), v[1]) for k, v in m.countnames.items()], columns=["Count-sheet name (normalised)", "MC Article No", "MC article", "Count units per MC unit"])
            ctx.update(cn=cn, cnames=unmatched_count_names(m), pre_name=request.args.get("name", ""))
        return render_template("items.html", **ctx)

    def _post(f, path, s, m):
        act = f.get("action")
        who = current_user()["username"]
        if act == "article":
            rec = {"MC Article No": f.get("code"), "MC Article Name": f.get("name", "").strip(), "MC Unit": f.get("unit") or None,
                   "Overgroup": f.get("overgroup") or None, "Subgroup": f.get("subgroup") or None, "Counted": f.get("counted", "Y"),
                   "Units per Bottle": f.get("upb") or 1, "Active": f.get("active", "Y"), "Note": f.get("note") or None,
                   "Report As": f.get("report_as") or None}
            for k, fld in (("Selling Price", "price"), ("Unit Cost", "cost"), ("Prep Loss %", "prep"), ("Cooking Loss %", "cook")):
                if f.get(fld, "").strip():
                    rec[k] = f.get(fld)
            r = me_.upsert_article(path, rec)
            s.audit("MASTERS ARTICLE " + r.upper(), detail=f"{rec['MC Article No']} {rec['MC Article Name']}; unit {rec['MC Unit']}, {rec['Overgroup']}/{rec['Subgroup']}, "
                    f"counted {rec['Counted']}, units/bottle {rec['Units per Bottle']}, active {rec['Active']}" +
                    "".join(f", {k} {rec[k]}" for k in ("Selling Price", "Unit Cost", "Prep Loss %", "Cooking Loss %") if rec.get(k)))
            return f"Article {rec['MC Article No']} {r} in {os.path.basename(path)}."
        if act == "renumber":
            old, new = _code(f.get("code")), _code(f.get("new_code"))
            done = me_.renumber_article(path, old, new)
            # counts already stored for this unit's outlets move with the article (MC movements carry the MC number)
            bars = list(selection()["bars"].bar_key)
            moved = 0
            if bars:
                q = ",".join("?" * len(bars))
                moved = s.con.execute(f"UPDATE counts SET code=? WHERE code=? AND bar IN ({q})", (int(new), int(old), *bars)).rowcount or 0
                s.con.commit()
            s.audit("MASTERS ARTICLE RENUMBERED", detail=f"{old} -> {new} ({m.name(old) if old in m.am.index else ''}); " +
                    ", ".join(f"{k} {v}" for k, v in done.items()) + f"; {moved} stored count line(s) moved")
            return (f"Article {old} is now MC {new}: " + ", ".join(f"{v} line(s) in {k}" for k, v in done.items() if v) +
                    (f"; {moved} count line(s) already stored moved to the new number." if moved else "."))
        if act == "posmap":
            code = _code(f.get("article"))
            srcs = f.getlist("sources") or ["Customer", "Staff"]
            n = me_.upsert_posmap(path, f.get("item", ""), code, f.get("qty") or 1, srcs, f.get("note", ""))
            s.audit("MASTERS POS MAP", detail=f"'{f.get('item')}' -> {code} × {f.get('qty')} ({', '.join(srcs)})")
            return f"POS item '{f.get('item')}' mapped to {code} ({n} line(s))."
        if act == "posmap_delete":
            n = me_.delete_posmap(path, f.get("item", ""))
            s.audit("MASTERS POS MAP DELETED", detail=f"'{f.get('item')}' ({n} lines)")
            return f"{n} POS map line(s) removed."
        if act == "countname":
            code = _code(f.get("article"))
            r = me_.upsert_countname(path, f.get("name", ""), code, f.get("per") or 1, f.get("cunit", ""))
            s.audit("MASTERS COUNT NAME " + r.upper(), detail=f"'{f.get('name')}' -> {code} ({f.get('per')} per MC unit)")
            return f"Count-sheet name '{f.get('name')}' {r}. Re-read the saved scans (Upload) to apply it to counts already stored."
        if act == "recipe":
            lines = _lines_from(f, "")
            menu = dict(type=f.get("rtype") or None, category=f.get("category", "").strip(), price=f.get("price", "").strip(),
                        portions=f.get("portions", "").strip(), yield_qty=f.get("yield_qty", "").strip(), yield_unit=f.get("yield_unit", "").strip(),
                        active=f.get("active", "Y"), source=f.get("source") or "typed in", note=f.get("rnote", "").strip())
            gone, added, notes = me_.save_recipe(path, f.get("cocktail", ""), lines, old_name=f.get("old_name") or None, menu=menu,
                                                 units=_units(m), pa_names=_pa_names(m))
            s.audit("MASTERS RECIPE SAVED", detail=f"{f.get('cocktail')} [{menu['type']}]" +
                    (f" (was {f.get('old_name')})" if f.get("old_name") and f.get("old_name") != f.get("cocktail") else "") +
                    (f"; price {menu['price']}" if menu["price"] else "") + (f"; {menu['portions']} portions" if menu["portions"] else "") +
                    (f"; makes {menu['yield_qty']} {menu['yield_unit']}" if menu["yield_qty"] else "") + ": " +
                    "; ".join(f"{l['ingredient'] or l['code']} {l['qty']} {l['unit']}" +
                              (f" loss {l['prep'] or 0}/{l['cook'] or 0}%" if str(l["prep"]).strip() or str(l["cook"]).strip() else "")
                              for l in lines if l["code"] or l["ingredient"])[:800])
            for n in notes:
                warn(n)
            return f"Recipe '{f.get('cocktail')}' saved: {added} ingredient line(s)" + (f", {gone} old line(s) replaced." if gone else ".")
        if act == "own_copy":
            need("unit")
            sel_ = selection()
            dst = os.path.join(DATA, f"masters_{sel_['rcode']}.xlsx")
            me_.own_copy(os.path.join(DATA, "masters.xlsx"), dst)
            s.audit("MASTERS OWN FILE", detail=f"{sel_['rcode']}: masters.xlsx copied to {os.path.basename(dst)} – menu, recipes, prices and costs are now the unit's own")
            return f"{sel_['rname']} now has its own master data ({os.path.basename(dst)}). Changes made here no longer affect other units."
        if act == "recipe_delete":
            n = me_.delete_recipe(path, f.get("cocktail", ""))
            s.audit("MASTERS RECIPE DELETED", detail=f"{f.get('cocktail')} ({n} lines)")
            return f"Recipe '{f.get('cocktail')}' deleted ({n} lines)."
        if act in ("pos_ai", "pos_ai_save", "pos_ai_clear"):
            return _pos_ai(act, f, path, s, m)
        if act == "alias":
            r = me_.upsert_alias(path, f.get("item", ""), f.get("recipe", ""))
            s.audit("MASTERS RECIPE ALIAS " + r.upper(), detail=f"'{f.get('item')}' uses recipe '{f.get('recipe')}'")
            return f"POS cocktail '{f.get('item')}' now uses the recipe '{f.get('recipe')}'."
        raise ValueError("unknown action")

# ------------------------------------------------------------------ POS items linked with AI
def _pos_ai_open(rcode):
    from klg_daily import pos_link
    return pos_link.load(WORK, rcode)


def _pos_ai(act, f, path, s, m):
    from klg_daily import pos_link
    sel = selection()
    rcode = sel["rcode"]
    sug = pos_link.load(WORK, rcode)
    if act == "pos_ai_clear":
        pos_link.save(WORK, rcode, {})
        return "AI suggestions cleared."
    if act == "pos_ai":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ValueError("no Anthropic API key on the server (ANTHROPIC_API_KEY in .env)")
        todo = pos_not_mapped(s, m, sel["bars"].bar_key.tolist(), sel["day"])
        if todo.empty:
            return "Every POS item sold this month is set up."
        todo = todo[~todo["item"].map(norm).isin(sug)].sort_values("amount", ascending=False)
        batch = int(os.environ.get("STOCK_LINK_BATCH", "60") or 60)
        items = [dict(item=r.item, line_type=r.line_type, qty=r.qty, outlets=r.outlets) for r in todo.head(batch).itertuples()]
        if not items:
            return "The AI has already looked at every item in the list – tick the suggestions below and save them."
        got = pos_link.suggest(items, m)
        sug.update(got)
        pos_link.save(WORK, rcode, sug)
        n = sum(1 for x in got.values() if x.get("recipe") or x.get("code"))
        s.audit("POS ITEMS LINKED BY AI", detail=f"{rcode}: {len(items)} POS item(s) sent, {n} suggestion(s)")
        return f"The AI looked at {len(items)} POS item(s) and suggests a link for {n}. Check them below and save the ones that are right." + \
               (f" {len(todo) - len(items)} more item(s): press the button again." if len(todo) > len(items) else "")
    # save the ticked suggestions
    saved = []
    for k in f.getlist("pick"):
        x = sug.get(k)
        if not x:
            continue
        if x.get("recipe"):
            me_.upsert_alias(path, x["item"], x["recipe"])
            saved.append(f"'{x['item']}' -> recipe {x['recipe']}")
        elif x.get("code"):
            qty = rcp.num(f.get(f"qty_{k}")) or x.get("qty") or 1
            srcs = ("Staff",) if x.get("line_type") == "Staff" else ("Customer", "Staff")
            me_.upsert_posmap(path, x["item"], int(x["code"]), qty, srcs, f"AI suggestion ({x.get('confidence')}), checked")
            saved.append(f"'{x['item']}' -> {x['code']} x {qty:g}")
        sug.pop(k, None)
    pos_link.save(WORK, rcode, sug)
    if saved:
        s.audit("MASTERS POS LINKS SAVED (AI)", detail="; ".join(saved)[:900])
    return f"{len(saved)} POS item(s) linked." if saved else "Nothing ticked."


# ------------------------------------------------------------------ recipes from a PDF (read, review, save)
def _recipe_dir():
    d = os.path.join(WORK, "recipes")
    os.makedirs(d, exist_ok=True)
    return d


def _recipe_names(m, drafts):
    return [n for k, n in m.book.names.items()] + [d["name"] for d in drafts]


def _recipe_done(jid, j, drafts):
    """The reading (and the linking) is finished: pieces removed, the API key wiped, recorded in the audit log."""
    for f in os.listdir(_recipe_dir()):
        if f.startswith(jid + "_piece"):
            try:
                os.remove(os.path.join(_recipe_dir(), f))
            except OSError:
                pass
    j = job_write(jid, status="done", draft=drafts, key="", phase="done", done=j["total"], pieces=None, link_todo=None)
    s = store()
    s.audit("RECIPES READ FROM FILE", detail=f"{j.get('fname')}: {j['total']} {j.get('unit_word', 'page')}(s), {len(drafts)} recipe(s) read ({j.get('mode')})" +
            (f"; {j.get('linked')} ingredient line(s) linked by AI" if j.get("link") else "") +
            ("; " + " | ".join(j.get("errors") or [])[:300] if j.get("errors") else ""), file=j.get("fname", ""), file_sha=j.get("sha", ""))
    return j


def _recipe_finish(jid, j):
    """All pages / sheets read: recipes joined up and matched to articles by name. With 'link with AI' the job goes on
    with the linking steps; otherwise it is done and ready for review."""
    from klg_daily.cli import masters_for
    m = masters_for(j["rcode"])
    drafts = recipe_pdf.draft(recipe_pdf.merge(j.get("recipes") or []), m, source=j.get("fname", ""))
    if j.get("link") and (j.get("key") or os.environ.get("ANTHROPIC_API_KEY")):
        todo = recipe_pdf.link_chunks(recipe_pdf.link_candidates(drafts))
        if todo:
            return job_write(jid, draft=drafts, phase="link", link_todo=todo, link_total=len(todo), link_done=0, linked=0,
                             done=j["total"], attempts=0, last_error="", beat=time.time())
    return _recipe_done(jid, j, drafts)


def _link_step(jid, j):
    """One linking step: one batch of ingredients sent to the AI with the unit's article list."""
    from klg_daily.cli import masters_for
    from .views_upload import _fatal
    m = masters_for(j["rcode"])
    k = j.get("link_done") or 0
    todo = j.get("link_todo") or []
    if k >= len(todo):
        return _recipe_done(jid, j, j.get("draft") or [])
    drafts = j.get("draft") or []
    names = _recipe_names(m, drafts)
    tries = (j.get("attempts") or 0) + 1
    try:
        links = recipe_pdf.ai_link(todo[k], m, names, api_key=j.get("key") or None)
        n = recipe_pdf.apply_links(drafts, links, m, names)
        j = job_write(jid, draft=drafts, link_done=k + 1, linked=(j.get("linked") or 0) + n, attempts=0, last_error="", beat=time.time())
    except Exception as e:
        log.warning("recipe link %s batch %s: %s: %s", jid, k + 1, type(e).__name__, e)
        if not _fatal(e) and tries < 3:
            return job_write(jid, attempts=tries, last_error=str(e)[:300], beat=time.time())
        j = job_write(jid, errors=(j.get("errors") or []) + [f"AI linking of batch {k + 1} failed ({str(e)[:120]}) – those ingredients keep the name match"],
                      link_done=k + 1, attempts=0, last_error="", beat=time.time())
    return _recipe_done(jid, j, j.get("draft") or []) if j["link_done"] >= len(todo) else j


def recipe_step(jid):
    """One step of a reading: the next PDF pages or workbook part read by the AI, or one batch of AI linking (one call
    each, well inside a web host's time limit). The browser asks again and again until the job is done; finished
    steps are kept."""
    from .views_upload import _fatal
    j = job_read(jid)
    if not j or j.get("status") != "running":
        return j
    with job_lock(jid, stale=2 * recipe_pdf.TIMEOUT() + 60) as got:
        if not got:
            return dict(j, busy=True)
        j = job_read(jid)
        if j.get("status") != "running":
            return j
        if j.get("phase") == "link":
            return _link_step(jid, j)
        n, total = j["next"], j["total"]
        if n > total:
            return _recipe_finish(jid, j)
        pieces = j.get("pieces")
        last = n if pieces else min(total, n + recipe_pdf.PAGES_PER_STEP() - 1)
        what = f"part {n} ({pieces[n - 1]['sheet']})" if pieces else f"pages {n}–{last}"
        tries = (j.get("attempts") or 0) + 1
        try:
            if pieces:
                got_ = recipe_pdf.read_sheet_piece(pieces[n - 1], api_key=j.get("key") or None)
            else:
                piece = recipe_pdf.cut(j["pdf"], n, last, os.path.join(_recipe_dir(), f"{jid}_piece{n}.pdf"))
                got_ = recipe_pdf.read_piece(piece, api_key=j.get("key") or None)
            j = job_write(jid, recipes=(j.get("recipes") or []) + got_, next=last + 1, done=last, attempts=0, last_error="", beat=time.time())
        except Exception as e:
            log.warning("recipe reading %s %s: %s: %s", jid, what, type(e).__name__, e)
            if _fatal(e):
                return job_write(jid, status="error", error=f"{what}: {e}", key="")
            if tries < 3:
                return job_write(jid, attempts=tries, last_error=str(e)[:300], beat=time.time())
            j = job_write(jid, errors=(j.get("errors") or []) + [f"{what} could not be read ({str(e)[:120]}) – type those recipes in by hand"],
                          next=last + 1, done=last, attempts=0, last_error="", beat=time.time())
        return _recipe_finish(jid, j) if j["next"] > total else j


def _items_from_review(f):
    items = []
    for i in range(int(f.get("n") or 0)):
        if not f.get(f"r{i}_use"):
            continue
        p = f"r{i}_"
        items.append(dict(name=f.get(p + "name", "").strip(), lines=_lines_from(f, p),
                          menu=dict(type=f.get(p + "type") or None, category=f.get(p + "category", "").strip(), price=f.get(p + "price", "").strip(),
                                    portions=f.get(p + "portions", "").strip(), yield_qty=f.get(p + "yield_qty", "").strip(),
                                    yield_unit=f.get(p + "yield_unit", "").strip(), active="Y", source=f.get("source") or "PDF")))
    return items


def register_import(app):

    def _own(jid):
        j = job_read(jid)
        if j is None or j.get("kind") != "recipes" or j.get("user") != current_user()["username"]:
            abort(404)
        return j

    @app.route("/items/import", methods=["POST"])
    @login_required
    def recipe_import_start():
        need("masters")
        sel = selection()
        fs = request.files.get("pdf") or request.files.get("file")
        back = redirect(url_for("items", tab="import"))
        if not fs or not fs.filename:
            err("Choose the recipe file (PDF or Excel) first.")
            return back
        ext = os.path.splitext(fs.filename.lower())[1]
        if ext != ".pdf" and ext not in recipe_pdf.EXCEL:
            err("Recipes can be read from a PDF or an Excel workbook (.xlsx, .xlsm, .xls) or a CSV file.")
            return back
        path = save_upload(fs, _recipe_dir())
        mode = request.form.get("mode", "ai")
        link = bool(request.form.get("link"))
        key = request.form.get("key", "").strip()
        has_key = bool(key or os.environ.get("ANTHROPIC_API_KEY"))
        pieces = None
        try:
            if ext == ".pdf":
                total = recipe_pdf.page_count(path)
                try:
                    text = recipe_pdf.page_text(path, 1, total)
                except Exception:
                    text = ""
                unit_word = "page"
            else:
                rows = recipe_pdf.sheet_rows(path)
                text = recipe_pdf.workbook_text(rows)
                pieces = recipe_pdf.excel_pieces(rows)
                total, unit_word = len(pieces), "part"
        except Exception as e:
            os.remove(path)
            err(f"This file cannot be opened: {e}")
            return back
        base = dict(kind="recipes", user=current_user()["username"], rcode=sel["rcode"], rname=sel["rname"], pdf=path, fname=fs.filename,
                    sha=sha256(path), total=max(total, 1), next=1, done=0, phase="read", recipes=[], errors=[], mode=mode,
                    unit_word=unit_word, link=link and has_key)
        if link and not has_key:
            warn("No Anthropic API key, so the ingredients are matched by name only (no AI linking).")
        layout = recipe_pdf.known_layout(text)
        if layout:          # MC "Recipes Detailed" or the menu-costing workbook: read exactly from the text, no AI needed
            mode = "text"
            base["mode"] = {"mc": "MC Recipes Detailed – read exactly", "costing": "menu costing workbook – read exactly"}[layout]
        if mode == "text":
            recs = recipe_pdf.parse_known(text) or recipe_pdf.parse_text(text)
            jid = new_job(key=key if base["link"] else "", **base)
            job_write(jid, recipes=recs, next=base["total"] + 1)
            j = _recipe_finish(jid, job_read(jid))
            if j.get("status") == "running":            # AI linking still to do
                return redirect(url_for("recipe_import_progress", jid=jid))
            if not j.get("draft"):
                warn("No recipe could be read from the file's text (a scanned PDF has no text – use the AI reading, or type the recipes in).")
            return redirect(url_for("recipe_import_review", jid=jid))
        if not has_key:
            err("No Anthropic API key: paste one, or choose 'Read the file's text (no AI)'.")
            return back
        if not total:
            err("The workbook has no rows to read.")
            return back
        jid = new_job(key=key, pieces=pieces, **base)
        return redirect(url_for("recipe_import_progress", jid=jid))

    @app.route("/items/import/progress/<jid>")
    @login_required
    def recipe_import_progress(jid):
        j = _own(jid)
        if j.get("status") == "done":
            return redirect(url_for("recipe_import_review", jid=jid))
        return render_template("recipe_progress.html", jid=jid, j=j, page_title="Reading recipes")

    @app.route("/items/import/step/<jid>", methods=["POST"])
    @login_required
    def recipe_import_step(jid):
        need("masters")
        _own(jid)
        from .views_upload import public_job
        j = recipe_step(jid)
        return jsonify(public_job(j, link_done=(j or {}).get("link_done"), link_total=(j or {}).get("link_total"),
                                  unit_word=(j or {}).get("unit_word", "page"), linked=(j or {}).get("linked")))

    @app.route("/items/import/<jid>", methods=["GET", "POST"])
    @login_required
    def recipe_import_review(jid):
        need("masters")
        j = _own(jid)
        if j.get("status") != "done":
            return redirect(url_for("recipe_import_progress", jid=jid))
        from klg_daily.cli import masters_for
        m = masters_for(j["rcode"])
        path = masters_path(j["rcode"])
        if request.method == "POST":
            items = _items_from_review(request.form)
            try:
                saved, gone, notes = me_.save_recipes(path, items, units=_units(m), pa_names=_pa_names(m))
            except me_.MastersLocked as e:
                err(str(e)); return redirect(url_for("recipe_import_review", jid=jid))
            except Exception as e:
                err(f"Nothing saved: {e}"); return redirect(url_for("recipe_import_review", jid=jid))
            store().audit("RECIPES IMPORTED FROM PDF", detail=f"{j.get('fname')} -> {os.path.basename(path)}: {len(saved)} recipe(s): " +
                          ", ".join(saved)[:700] + (f"; {gone} old line(s) replaced" if gone else ""), file=j.get("fname", ""), file_sha=j.get("sha", ""))
            for n in notes[:30]:
                warn(n)
            if len(notes) > 30:
                warn(f"… and {len(notes) - 30} more lines not deducted (see Menu costing).")
            job_write(jid, saved=sorted(set((j.get("saved") or []) + saved)))
            ok(f"{len(saved)} recipe(s) saved to {os.path.basename(path)}" + (f" ({gone} old line(s) replaced)." if gone else "."))
            return redirect(url_for("items", tab="costing"))
        a = m.am.reset_index()
        opts = [f"{int(r['MC Article No'])} – {r['MC Article Name']} ({r['MC Unit']})" for _, r in a.sort_values("MC Article Name").iterrows()]
        label = {int(c): f"{int(c)} – {r['MC Article Name']} ({r['MC Unit']})" for c, r in m.am.iterrows()}
        return render_template("recipe_import.html", j=j, jid=jid, drafts=j.get("draft") or [], art_opts=opts, label=label, types=rcp.TYPES,
                               pa_names=_pa_names(m) + [d["name"] for d in j.get("draft") or [] if d["type"] == "PA"],
                               path=path, saved=set(j.get("saved") or []), page_title="Review recipes")
