"""Ask questions about the report – READ ONLY.

The AI (Claude, via the Anthropic API) can only call the look-up functions below; there is no function that writes,
uploads, clears or edits anything, so a question can never change the data. Without an API key, a simple built-in
reader answers the common questions (shortages, overs, an article's history, why something is short)."""
import json, os, re, datetime as dt
import pandas as pd
from .masters import norm

def _r(x, n=2):
    try:
        return None if x is None or (isinstance(x, float) and pd.isna(x)) else round(float(x), n)
    except (TypeError, ValueError):
        return x

class ReportData:
    """Read-only view of one bar's month: daily table, explanations, notes, MC documents, sales."""
    def __init__(self, store, bar, bar_label, day, res, explanations, sibling_labels=()):
        self.store, self.bar, self.label, self.day, self.res = store, bar, bar_label, day, res
        self.t = res["table"]; self.ex = explanations if explanations is not None else pd.DataFrame()
        self.sib = list(sibling_labels)

    # ---------- helpers
    def _date(self, s):
        if not s:
            return self.day
        try:
            return dt.date.fromisoformat(str(s)[:10])
        except ValueError:
            m = re.search(r"(\d{1,2})", str(s))
            return self.day.replace(day=int(m.group(1))) if m else self.day

    def _find(self, name):
        arts = self.t[["code", "article"]].drop_duplicates()
        q = norm(name)
        exact = arts[arts.article.map(norm) == q]
        if len(exact):
            return exact
        words = [w for w in q.split() if len(w) > 2]
        hit = arts[arts.article.map(lambda a: all(w in norm(a) for w in words))] if words else arts.iloc[0:0]
        if hit.empty and words:
            hit = arts[arts.article.map(lambda a: any(w in norm(a) for w in words))]
        return hit.head(5)

    # ---------- tools (all read-only)
    def day_summary(self, date=None):
        d = self._date(date); x = self.t[self.t.date == d]
        if x.empty or d not in self.res["counted_days"]:
            return {"date": str(d), "note": "no count loaded for this date"}
        g = x.groupby("overgroup")[["var_day_btl", "var_cum_btl"]].sum().round(1)
        return {"bar": self.label, "date": str(d), "day_variance_btl": _r(x.var_day_btl.sum(), 1),
                "shortages_btl": _r(x.loc[x.var_day_btl < 0, "var_day_btl"].sum(), 1), "overs_btl": _r(x.loc[x.var_day_btl > 0, "var_day_btl"].sum(), 1),
                "month_to_date_btl": _r(x.var_cum_btl.sum(), 1), "pos_sales_kes": _r(self.res["sales"].get(pd.Timestamp(d), 0.0), 0),
                "by_overgroup": g.reset_index().to_dict("records"), "opening": self.res.get("opening_source", "")}

    def month_summary(self):
        daily = self.t.groupby("date")["var_day_btl"].sum().round(1)
        return {"bar": self.label, "month": self.day.strftime("%B %Y"), "counted_days": [str(d) for d in self.res["counted_days"]],
                "day_variance_btl": {str(k): v for k, v in daily.items() if k in self.res["counted_days"]},
                "pos_sales_kes": {str(k.date()): round(v) for k, v in self.res["sales"].items()},
                "opening": self.res.get("opening_source", "")}

    def list_variances(self, date=None, direction="all", min_btl=1.0, limit=25):
        d = self._date(date); x = self.t[(self.t.date == d) & self.t.var_day_btl.notna()]
        x = x[x.var_day_btl.abs() >= float(min_btl or 0)]
        if direction == "short":
            x = x[x.var_day_btl < 0].sort_values("var_day_btl")
        elif direction == "over":
            x = x[x.var_day_btl > 0].sort_values("var_day_btl", ascending=False)
        else:
            x = x.reindex(x.var_day_btl.abs().sort_values(ascending=False).index)
        cols = ["article", "unit", "trfrom", "trto", "sold", "expected", "count", "var_day", "var_day_btl", "var_cum_btl"]
        return {"date": str(d), "rows": [{k: _r(v) if k != "article" and k != "unit" else v for k, v in r.items()} for r in x[cols].head(int(limit or 25)).to_dict("records")]}

    def article_history(self, article):
        hit = self._find(article)
        if hit.empty:
            return {"error": f"no article matching '{article}'"}
        out = []
        for code, name in hit.itertuples(index=False):
            h = self.t[self.t.code == code][["date", "trfrom", "trto", "usg", "sold", "sold_cocktail", "expected", "count", "var_day", "var_cum"]]
            out.append({"article": name, "days": [{k: (str(v) if k == "date" else _r(v)) for k, v in r.items()} for r in h.to_dict("records")]})
        return {"matches": out}

    def explanations(self, date=None, article=None):
        if self.ex.empty:
            return {"note": "no explanations available"}
        x = self.ex
        if article:
            names = set(self._find(article).article)
            x = x[x.article.isin(names)]
        if date:
            x = x[x.date == self._date(date)]
        return {"rows": x.assign(date=x.date.astype(str)).head(40).to_dict("records")}

    def mc_documents(self, article=None, date=None):
        mc = self.res["mc"].copy()
        if article:
            mc = mc[mc.code.isin(self._find(article).code)]
        if date:
            mc = mc[mc.date == pd.Timestamp(self._date(date))]
        mc["article"] = mc.code.map(dict(zip(self.t.code, self.t.article)))
        mc["date"] = mc.date.dt.date.astype(str)
        return {"rows": mc[["date", "type", "doc", "article", "qty"]].head(60).to_dict("records")}

    def sales(self, date=None, top=20):
        p = self.res["pos"]
        if p is None or p.empty:
            return {"rows": []}
        x = p[p.date == pd.Timestamp(self._date(date))].sort_values("amount", ascending=False)
        return {"date": str(self._date(date)), "total_kes": _r(x.amount.sum(), 0),
                "rows": x[["item", "line_type", "qty", "amount"]].head(int(top or 20)).round(1).to_dict("records")}

    def notes(self, date=None):
        q = "SELECT date, code, text, author, created FROM notes WHERE bar=?" + (" AND date=?" if date else "") + " ORDER BY created"
        p = [self.bar] + ([str(self._date(date))] if date else [])
        return {"rows": self.store.q(q, *p).to_dict("records")}

TOOLS = [
    {"name": "day_summary", "description": "Totals for one counted day: day variance, shortages, overs, month to date (bottle equivalents), POS sales, variance by overgroup.",
     "input_schema": {"type": "object", "properties": {"date": {"type": "string", "description": "YYYY-MM-DD; default the selected day"}}}},
    {"name": "month_summary", "description": "Day variance per counted day and POS sales per day for the month.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "list_variances", "description": "Articles with a day variance on a date, largest first. direction: short, over or all.",
     "input_schema": {"type": "object", "properties": {"date": {"type": "string"}, "direction": {"type": "string", "enum": ["short", "over", "all"]},
                                                       "min_btl": {"type": "number"}, "limit": {"type": "integer"}}}},
    {"name": "article_history", "description": "Day-by-day receipts, transfers, sales, expected stock, count and variance for an article (name can be partial).",
     "input_schema": {"type": "object", "properties": {"article": {"type": "string"}}, "required": ["article"]}},
    {"name": "explanations", "description": "Possible explanations (likely cause, confidence, evidence, what to check) for the variances, by date and/or article.",
     "input_schema": {"type": "object", "properties": {"date": {"type": "string"}, "article": {"type": "string"}}}},
    {"name": "mc_documents", "description": "MC movement lines (transfers in/out, usage) with document numbers, by article and/or date.",
     "input_schema": {"type": "object", "properties": {"article": {"type": "string"}, "date": {"type": "string"}}}},
    {"name": "sales", "description": "POS items sold on a date (quantity and KES), largest first.",
     "input_schema": {"type": "object", "properties": {"date": {"type": "string"}, "top": {"type": "integer"}}}},
    {"name": "notes", "description": "Notes written by the team for this bar (optionally one date).", "input_schema": {"type": "object", "properties": {"date": {"type": "string"}}}},
]

SYSTEM = """You answer questions about a bar stock variance report. You can only READ the report through the tools; you
cannot change, upload, delete or correct anything – if asked to, say that changes are made in the Upload and Notes tabs.
Bar: {label}. Selected day: {day}. Today is {today}.
Definitions: expected = opening count + MC receipts (TRFROM) − transfers out (TRTO) − MC usage − POS sales (incl. cocktail
ingredients and staff drinks); variance = count − expected; day variance = change since the previous counted day; negative
= shortage, positive = over. Units are MC units (tots for spirits, bottles, glasses, litres); "btl" = bottle equivalents.
Use the tools to get figures; never invent numbers. Quote quantities with units and dates. When asked why, use the
explanations tool and present them as possible explanations to check, not conclusions. Be concise; use a short table when
listing several articles."""

def ask(data, question, history=None, api_key=None, model=None, max_steps=8):
    """Returns (answer text, list of tool calls made)."""
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return offline_answer(data, question), [("offline", {})]
    import anthropic
    # time limit per call: on shared hosting the whole request may be cut off after a minute or two
    client = anthropic.Anthropic(api_key=api_key, timeout=float(os.environ.get("STOCK_AI_TIMEOUT", "60") or 60), max_retries=1)
    model = model or os.environ.get("STOCK_AI_MODEL") or os.environ.get("STOCK_OCR_MODEL") or "claude-sonnet-5-5"
    msgs = list(history or []) + [{"role": "user", "content": question}]
    calls = []
    fns = {t["name"]: getattr(data, t["name"]) for t in TOOLS}
    sysmsg = SYSTEM.format(label=data.label, day=data.day, today=dt.date.today())
    for _ in range(max_steps):
        r = client.messages.create(model=model, max_tokens=2000, system=sysmsg, tools=TOOLS, messages=msgs)
        msgs.append({"role": "assistant", "content": r.content})
        uses = [b for b in r.content if getattr(b, "type", "") == "tool_use"]
        if not uses:
            return "".join(getattr(b, "text", "") for b in r.content).strip(), calls
        results = []
        for u in uses:
            try:
                out = fns[u.name](**(u.input or {}))
            except Exception as e:
                out = {"error": str(e)}
            calls.append((u.name, u.input))
            results.append({"type": "tool_result", "tool_use_id": u.id, "content": json.dumps(out, default=str)[:60000]})
        msgs.append({"role": "user", "content": results})
    return "I could not finish the look-up – please ask a narrower question.", calls

def _table(rows, cols):
    if not rows:
        return "_none_"
    df = pd.DataFrame(rows)[[c for c in cols if c in pd.DataFrame(rows).columns]]
    try:
        return df.to_markdown(index=False)
    except ImportError:                       # tabulate not installed
        return "```\n" + df.to_string(index=False) + "\n```"

def offline_answer(data, question):
    """Simple built-in reader for when there is no API key."""
    q = norm(question)
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", q)
    date = data.day.replace(day=int(m.group(1))) if m and 1 <= int(m.group(1)) <= 31 else data.day
    arts = data.t[["article"]].drop_duplicates().article
    named = [a for a in arts if any(len(w) > 3 and w in q for w in norm(a).split() if not w.endswith("ml")) and
             sum(w in q for w in norm(a).split() if len(w) > 3) >= max(1, min(2, len([w for w in norm(a).split() if len(w) > 3])))]
    lines = [f"_Answered by the built-in reader (no AI key set) for **{data.label}**, {date:%d %b %Y}._"]
    if named and any(w in q for w in ("why", "explain", "reason", "cause")):
        ex = data.explanations(date=None, article=named[0]).get("rows", [])
        lines.append(f"**Possible explanations – {named[0]}**"); lines.append(_table(ex, ["date", "var_day", "cause", "confidence", "evidence", "check"]))
    elif named:
        h = data.article_history(named[0]).get("matches", [{}])[0]
        lines.append(f"**{h.get('article', named[0])} – day by day**"); lines.append(_table(h.get("days", []), ["date", "trfrom", "sold", "expected", "count", "var_day", "var_cum"]))
    elif any(w in q for w in ("why", "explain", "reason", "cause")):
        ex = data.explanations(date=date).get("rows", [])
        lines.append("**Possible explanations**"); lines.append(_table(ex[:15], ["article", "var_day", "cause", "confidence", "evidence"]))
    elif "over" in q or "surplus" in q or "excess" in q:
        lines.append("**Largest overs**"); lines.append(_table(data.list_variances(date, "over")["rows"][:15], ["article", "unit", "var_day", "var_day_btl", "count", "expected"]))
    elif "short" in q or "loss" in q or "missing" in q or "variance" in q:
        lines.append("**Largest shortages**"); lines.append(_table(data.list_variances(date, "short")["rows"][:15], ["article", "unit", "var_day", "var_day_btl", "count", "expected"]))
    else:
        s = data.day_summary(date)
        lines.append(f"Day variance **{s.get('day_variance_btl')}** btl eq. (shortages {s.get('shortages_btl')}, overs {s.get('overs_btl')}); "
                     f"month to date **{s.get('month_to_date_btl')}**; POS sales KES {s.get('pos_sales_kes'):,}." if 'day_variance_btl' in s else s.get("note", ""))
        lines.append("Try: *top shortages*, *overs on the 5th*, *Tusker Malt*, *why is Bulleit short*.")
    return "\n\n".join(lines)
