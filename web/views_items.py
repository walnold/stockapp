"""Items & recipes: what is missing from the inventory master, and editing articles, the POS map, count-sheet names and
cocktail recipes in masters.xlsx (backed up before every change, every change audited)."""
import datetime as dt, os, re
import pandas as pd
from flask import render_template, request, redirect, url_for
from klg_daily import engine, masters_edit as me_
from klg_daily.cli import masters_path
from klg_daily.masters import norm
from .core import store, selection, masters, login_required, need, cached, ok, err, warn, info, current_user

TABS = [("missing", "Not in inventory"), ("articles", "Articles"), ("posmap", "POS map"), ("recipes", "Cocktail recipes"), ("countnames", "Count-sheet names")]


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
            if not hit or hit[0] is None:
                rows.append(dict(item=r.item, line_type=r.line_type, outlet=b, qty=r.qty, amount=r.amount, issue="no POS map"))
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
            need("upload")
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
        ctx = dict(page_title="Items & recipes", tab=tab, tabs=TABS, path=path, art_opts=_article_options(m),
                   units=sorted(set(m.am["MC Unit"].dropna().astype(str))), overgroups=sorted(set(m.am["Overgroup"].dropna().astype(str))),
                   subgroups=sorted(set(m.am["Subgroup"].dropna().astype(str))), editable=current_user()["role"] in ("admin", "controller"))
        bars = sel["bars"].bar_key.tolist()
        if tab == "missing":
            ctx.update(mc_new=cached("mcnew", (sel["rcode"],), lambda: mc_not_in_master(s, m, bars)),
                       pos_new=cached("posnew", (sel["rcode"], str(sel["day"])), lambda: pos_not_mapped(s, m, bars, sel["day"])),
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
        elif tab == "recipes":
            rc = me_.recipes(path)
            names = sorted(set(rc["Cocktail"].dropna().astype(str).str.strip()), key=str.lower) if len(rc) else []
            pick = request.args.get("c")
            new_name = request.args.get("new")
            lines = pd.DataFrame()
            if pick:
                lines = rc[rc["Cocktail"].astype(str).str.strip().map(norm) == norm(pick)]
            al = pd.DataFrame([(k, v) for k, v in m.aliases.items()], columns=["POS name (normalised)", "Uses recipe"])
            summ = rc.groupby(rc["Cocktail"].astype(str).str.strip()).agg(ingredients=("MC Article No", "count")).reset_index() if len(rc) else pd.DataFrame()
            ctx.update(names=names, pick=pick, new_name=new_name, lines=lines, aliases=al, rsum=summ,
                       article_label={int(c): f"{int(c)} – {r['MC Article Name']} ({r['MC Unit']})" for c, r in m.am.iterrows()},
                       mc_unit={int(c): str(r["MC Unit"]) for c, r in m.am.iterrows()})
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
            if f.get("price", "").strip():
                rec["Selling Price"] = f.get("price")
            r = me_.upsert_article(path, rec)
            s.audit("MASTERS ARTICLE " + r.upper(), detail=f"{rec['MC Article No']} {rec['MC Article Name']}; unit {rec['MC Unit']}, {rec['Overgroup']}/{rec['Subgroup']}, "
                    f"counted {rec['Counted']}, units/bottle {rec['Units per Bottle']}, active {rec['Active']}" + (f", price {rec.get('Selling Price')}" if rec.get("Selling Price") else ""))
            return f"Article {rec['MC Article No']} {r} in {os.path.basename(path)}."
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
            lines = []
            for ing, art, unit_, qty, conv in zip(f.getlist("ingredient[]"), f.getlist("article[]"), f.getlist("unit[]"), f.getlist("qty[]"), f.getlist("conv[]")):
                lines.append(dict(ingredient=ing, code=_code(art), unit=unit_, qty=qty, conversion=conv))
            gone, added = me_.save_recipe(path, f.get("cocktail", ""), lines, old_name=f.get("old_name") or None)
            s.audit("MASTERS RECIPE SAVED", detail=f"{f.get('cocktail')}" + (f" (was {f.get('old_name')})" if f.get("old_name") and f.get("old_name") != f.get("cocktail") else "") +
                    ": " + "; ".join(f"{l['code']} × {l['qty']} {l['unit']} (conv {l['conversion']})" for l in lines if l["code"])[:800])
            return f"Recipe '{f.get('cocktail')}' saved: {added} ingredient line(s)" + (f", {gone} old line(s) replaced." if gone else ".")
        if act == "recipe_delete":
            n = me_.delete_recipe(path, f.get("cocktail", ""))
            s.audit("MASTERS RECIPE DELETED", detail=f"{f.get('cocktail')} ({n} lines)")
            return f"Recipe '{f.get('cocktail')}' deleted ({n} lines)."
        if act == "alias":
            r = me_.upsert_alias(path, f.get("item", ""), f.get("recipe", ""))
            s.audit("MASTERS RECIPE ALIAS " + r.upper(), detail=f"'{f.get('item')}' uses recipe '{f.get('recipe')}'")
            return f"POS cocktail '{f.get('item')}' now uses the recipe '{f.get('recipe')}'."
        raise ValueError("unknown action")
