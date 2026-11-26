"""Master data (article master, POS map, recipes, count-sheet names, POS report layout) read from data/masters.xlsx."""
import re
import pandas as pd

def norm(s):
    s = str(s or "").replace("\u00a0", " ").replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(s.split()).lower()

def clean_pos_name(s):
    """'Kiss Tequila Gold (21420099)' -> 'Tequila Gold'"""
    s = " ".join(str(s or "").split())
    m = re.match(r"^(.*) \((\d{6,})\)$", s)
    if m:
        s = m.group(1).strip()
    return " ".join(w for w in s.split() if w.lower() != "kiss")

class Masters:
    def __init__(self, path):
        x = pd.read_excel(path, sheet_name=None)
        am = x["ArticleMaster"].dropna(subset=["MC Article No"]).copy()
        am["MC Article No"] = am["MC Article No"].astype(int)
        am["Report As"] = pd.to_numeric(am["Report As"], errors="coerce")
        self.am = am.set_index("MC Article No")
        self.rollup = {int(k): int(v) for k, v in am.set_index("MC Article No")["Report As"].dropna().items()}
        # POS map: (source, pos name) -> (code, qty per sold)
        self.posmap = {}
        for r in x["POSMap"].itertuples(index=False):
            if pd.isna(r[1]):
                continue
            key = (str(r[2]).strip(), norm(r[1]))
            if key not in self.posmap:
                code = int(r[0]) if not pd.isna(r[0]) else None
                self.posmap[key] = (code, float(r[3] or 0))
        # recipes: cocktail -> [(code, qty per serve)]  (lines without code or conversion are not deducted)
        self.recipes = {}
        for r in x["Recipes"].itertuples(index=False):
            if pd.isna(r[0]):
                continue
            k = norm(r[0])
            self.recipes.setdefault(k, [])
            if not pd.isna(r[2]) and not pd.isna(r[5]):
                self.recipes[k].append((int(r[2]), float(r[4] or 0) * float(r[5])))
        self.aliases = {norm(a): str(b) for a, b in x["RecipeAliases"].dropna().itertuples(index=False)}
        # count-sheet names
        self.countnames = {}
        for r in x["CountNames"].itertuples(index=False):
            if pd.isna(r[0]) or pd.isna(r[1]):
                continue
            self.countnames[norm(r[0])] = (int(r[1]), float(r[2] or 1))
        for code, a in self.am.iterrows():
            self.countnames.setdefault(norm(a["MC Article Name"]), (int(code), 1.0))
        cfg = x["POSConfig"]
        self.bar_over = [norm(v) for v in cfg["Bar over groups"].dropna()]
        self.all_over = self.bar_over + [norm(v) for v in cfg["Other over groups"].dropna()]
        self.subs = {norm(a): str(b) for a, b in cfg[["Subgroup header", "Line type"]].dropna().itertuples(index=False)}
        self.skip = [norm(v) for v in cfg["Skip rows starting with"].dropna()]
        self.count_sheet = x["CountSheet"] if "CountSheet" in x else pd.DataFrame({"Section": [], "Printed name": []})
        ex = x.get("ExcludeDocs")
        self.exclude_docs = [] if ex is None else [(str(r[0]).strip(), "" if pd.isna(r[1]) else str(r[1]), "" if len(r) < 3 or pd.isna(r[2]) else str(r[2]))
                                                    for r in ex.itertuples(index=False) if not pd.isna(r[0]) and str(r[0]).strip()]

    def excluded(self, doc, bar):
        for d, bars, _ in self.exclude_docs:
            # the document number must match in full (TM2610-00260 must not also exclude TM2610-002601)
            num = str(doc).strip().split()[0] if str(doc).strip() else ""
            if (num == d or (d.endswith("*") and num.startswith(d[:-1]))) and (not bars.strip() or bar.lower() in bars.lower()):
                return True
        return False

    def roll(self, code):
        return self.rollup.get(int(code), int(code)) if code is not None else None

    def name(self, code):
        return self.am.loc[code, "MC Article Name"] if code in self.am.index else str(code)

    def upb(self, code):
        v = self.am.loc[code, "Units per Bottle"] if code in self.am.index else 1
        return float(v) if v and not pd.isna(v) else 1.0

    def counted_codes(self):
        a = self.am[(self.am["Counted"] == "Y") & (self.am["Active"] != "N") & self.am["Report As"].isna()]
        return set(a.index)

    def resolve_count_name(self, name):
        """count-sheet name or MC number -> (rolled code, count units per MC unit) or (None, 1)"""
        s = str(name).strip()
        if re.fullmatch(r"\d{6,9}(\.0)?", s):
            c = int(float(s))
            return (self.roll(c), 1.0) if c in self.am.index else (None, 1.0)
        hit = self.countnames.get(norm(s))
        if hit:
            return self.roll(hit[0]), hit[1]
        return None, 1.0
