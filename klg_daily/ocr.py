"""Read handwritten bar count sheets (PDF scans or photos) into a count dataset.

1. pdf_to_images  – each PDF page (or photo) becomes an image
2. extract_rows   – an AI vision model (Claude, via the Anthropic API) transcribes each printed article line and the
                    handwritten working exactly as written, e.g. "6x5+3+12"; without an API key the same table is filled in
                    by hand (manual entry)
3. calc           – the working is calculated safely (x, X, *, ×, +, −, brackets; crossed-out figures are left out by the reader)
4. build_dataset  – printed names → MC articles (masters CountNames), count units → MC units, pen-marked CANS column → can articles,
                    and a list of issues for the reviewer
The reviewed dataset is then saved as a normal count (and kept as Excel in data/ocr/)."""
import base64, io, json, os, re
import pandas as pd
from .masters import norm

# ------------------------------------------------------------------ images
def skew_angle(img, max_angle=6.0):
    """Angle (degrees) that makes the printed row lines of a scanned or photographed sheet horizontal.
    Searches for the rotation whose horizontal ink profile is sharpest (row lines line up)."""
    import numpy as np
    from PIL import Image
    g = img.convert("L")
    g.thumbnail((800, 800))
    def score(a):
        r = g.rotate(a, resample=Image.BILINEAR, fillcolor=255)
        prof = (255.0 - np.asarray(r, dtype=float)).sum(axis=1)
        return float(np.var(prof))
    coarse = [a / 4 for a in range(int(-max_angle * 4), int(max_angle * 4) + 1)]
    best = max(coarse, key=score)
    fine = [best + a / 50 for a in range(-15, 16)]
    return round(max(fine, key=score), 2)

def deskew(img, min_angle=0.3):
    """Straightens a slanted page so each handwritten figure sits on its printed line. Returns (image, angle)."""
    from PIL import Image
    a = skew_angle(img)
    if abs(a) < min_angle:
        return img, 0.0
    return img.rotate(a, resample=Image.BICUBIC, expand=True, fillcolor="white"), a

PHOTO = (".png", ".jpg", ".jpeg", ".webp")

def pdf_to_images(path, dpi=170, straighten=True):
    """Pages of a PDF scan or a photo, turned upright and straightened (deskewed) before reading."""
    ext = os.path.splitext(path)[1].lower()
    from PIL import Image, ImageOps
    if ext in PHOTO:
        imgs = [ImageOps.exif_transpose(Image.open(path)).convert("RGB")]
    else:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(path)
        imgs = [pdf[i].render(scale=dpi / 72).to_pil().convert("RGB") for i in range(len(pdf))]
    if straighten:
        imgs = [deskew(im)[0] for im in imgs]
    return imgs

def _b64(img, max_side=1800):
    im = img.copy()
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO(); im.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()

# ------------------------------------------------------------------ one page at a time (web app on shared hosting)
# A web request on shared hosting may be cut off after a minute or two, and the app process may be stopped between
# requests, so the web app reads a scan in small steps – prepare page n (render + straighten, saved to disk), then read
# page n with the AI – each in its own request. If pypdfium2 cannot be installed on the server, PDF pages are cut out
# with pypdf (pure Python) and sent to the AI as PDF documents instead of images (no straightening).
def can_render():
    """True when PDF pages can be turned into images on this server (pypdfium2 installed and working)."""
    try:
        import pypdfium2  # noqa: F401
        return True
    except Exception:
        return False

def _can_split():
    try:
        import pypdf  # noqa: F401
        return True
    except Exception:
        return False

def page_count(path):
    if os.path.splitext(path)[1].lower() in PHOTO:
        return 1
    if can_render():
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(path)
        try:
            return len(pdf)
        finally:
            pdf.close()
    if _can_split():
        from pypdf import PdfReader
        return len(PdfReader(path).pages)
    return 1                                            # read as one document

def render_page(path, n, dpi=None, straighten=True):
    """Page n (1 = first) as an upright, straightened image – only that page is rendered (little memory)."""
    from PIL import Image, ImageOps
    dpi = dpi or int(os.environ.get("STOCK_OCR_DPI", "170") or 170)
    if os.path.splitext(path)[1].lower() in PHOTO:
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    else:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(path)
        try:
            im = pdf[n - 1].render(scale=dpi / 72).to_pil().convert("RGB")
        finally:
            pdf.close()
    return deskew(im)[0] if straighten else im

def prepare_page(path, n, out_dir, stem):
    """Step 1 for page n: ('image', jpg) – rendered, straightened and saved; or ('pdf', file) when pages cannot be rendered."""
    os.makedirs(out_dir, exist_ok=True)
    if os.path.splitext(path)[1].lower() in PHOTO or can_render():
        im = render_page(path, n)
        im.thumbnail((1800, 1800))
        out = os.path.join(out_dir, f"{stem}_p{n}.jpg")
        im.save(out, format="JPEG", quality=85)
        return "image", out
    if _can_split():
        from pypdf import PdfReader, PdfWriter
        w = PdfWriter(); w.add_page(PdfReader(path).pages[n - 1])
        out = os.path.join(out_dir, f"{stem}_p{n}.pdf")
        with open(out, "wb") as f:
            w.write(f)
        return "pdf", out
    return "pdf", path

def preview(path, n, cache_dir, stem):
    """(file, mimetype) to show page n next to the lines: a cached PNG, or the page as a PDF when it cannot be rendered."""
    os.makedirs(cache_dir, exist_ok=True)
    if os.path.splitext(path)[1].lower() in PHOTO or can_render():
        pp = os.path.join(cache_dir, f"{stem}_p{n}.png")
        if not os.path.exists(pp):
            im = render_page(path, n)
            im.thumbnail((1400, 1400)); im.save(pp, optimize=True)
        return pp, "image/png"
    kind, f = prepare_page(path, n, cache_dir, stem)
    return f, "application/pdf"

def client(api_key=None):
    """Anthropic client with a time limit per call (STOCK_OCR_TIMEOUT seconds, default 90): a hung call must not outlive
    the web request. HTTPS_PROXY and ANTHROPIC_BASE_URL in the environment are honoured if the host needs them."""
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("No Anthropic API key – set ANTHROPIC_API_KEY or enter it in the app, or use manual entry.")
    import anthropic
    return anthropic.Anthropic(api_key=api_key, timeout=float(os.environ.get("STOCK_OCR_TIMEOUT", "90") or 90), max_retries=1)

def _parse_reply(msg, n, head):
    text = "".join(getattr(b, "text", "") for b in msg.content).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        data = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except Exception:
        data = {"rows": []}; head.setdefault("errors", []).append(f"page {n}: could not read the reply")
    for k in ("bar", "date"):
        if data.get(k) and not head.get(k):
            head[k] = data[k]
    return [dict(page=n, article=r.get("article", ""), working=r.get("working", ""), column=r.get("column", "main") or "main",
                 confidence=r.get("confidence", ""), note=r.get("note", "")) for r in data.get("rows", [])]

def read_page(kind, file, n, printed_names, api_key=None, model=None, head=None, cl=None):
    """Step 2 for page n: the prepared page ('image' jpg or 'pdf') read by the AI. Returns (rows as dicts, header dict)."""
    head = {} if head is None else head
    cl = cl or client(api_key)
    model = model or os.environ.get("STOCK_OCR_MODEL", "claude-sonnet-5-5")
    with open(file, "rb") as f:
        data = base64.b64encode(f.read()).decode()
    block = ({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}} if kind == "image" else
             {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}})
    msg = cl.messages.create(model=model, max_tokens=4000, messages=[{"role": "user", "content": [
        block, {"type": "text", "text": PROMPT.format(names="; ".join(printed_names))}]}])
    return _parse_reply(msg, n, head), head

# ------------------------------------------------------------------ safe calculator
_TOK = re.compile(r"\s*(\d+(?:\.\d+)?|[()+\-*/])")

def calc(working):
    """'6x5+3+12' -> 45.0 ; '25-1' -> 24 ; '(4)' -> 4 ; returns (value or None, error or '')"""
    if working is None or (isinstance(working, float) and pd.isna(working)):
        return None, ""
    s = str(working).strip()
    if not s or s in ("-", "–"):
        return None, ""
    s = (s.replace("×", "*").replace("x", "*").replace("X", "*").replace("−", "-").replace("–", "-")
          .replace(",", ".").replace(" ", ""))
    s = s.rstrip("+-*/")                      # a trailing '+' (e.g. "3+") is ignored
    s = re.sub(r"(?<=\d)\(", "+(", s)         # "66+2+32(4)" -> bracketed open bottle added
    s = re.sub(r"\)(?=\d)", ")+", s)
    pos, toks = 0, []
    while pos < len(s):
        m = _TOK.match(s, pos)
        if not m:
            return None, f"cannot read '{working}'"
        toks.append(m.group(1)); pos = m.end()
    # recursive-descent parser: expr = term {(+|-) term}; term = factor {(*|/) factor}; factor = number | (expr) | -factor
    i = 0
    def peek():
        return toks[i] if i < len(toks) else None
    def factor():
        nonlocal i
        t = peek()
        if t == "(":
            i += 1; v = expr()
            if peek() != ")":
                raise ValueError("missing )")
            i += 1; return v
        if t == "-":
            i += 1; return -factor()
        if t is None or not re.fullmatch(r"\d+(?:\.\d+)?", t):
            raise ValueError("number expected")
        i += 1; return float(t)
    def term():
        nonlocal i
        v = factor()
        while peek() in ("*", "/"):
            op = toks[i]; i += 1; f = factor(); v = v * f if op == "*" else v / f
        return v
    def expr():
        nonlocal i
        v = term()
        while peek() in ("+", "-"):
            op = toks[i]; i += 1; t = term(); v = v + t if op == "+" else v - t
        return v
    try:
        v = expr()
        if i != len(toks):
            return None, f"cannot read '{working}'"
        return v, ""
    except (ValueError, ZeroDivisionError) as e:
        return None, f"cannot read '{working}' ({e})"

# ------------------------------------------------------------------ AI reader
PROMPT = """You are reading a handwritten page of the "KENGELES BAR BEVERAGE STOCK SHEET" (a bar stock count).
Printed article names are in the first column; the count is handwritten in the next column (headed TOTS or CANS) and
sometimes continues into the BOTTLES column. If a column header has been changed by hand to "CANS", figures in that
column are cans.

For EVERY printed article line on this page that has handwriting, transcribe the handwritten working EXACTLY as written,
using digits, +, x for multiplication, - and brackets – for example "6x5+3+12", "25+1", "(4)". Do not calculate.
Rules:
- Leave out figures that are crossed out or struck through, and say so in "note".
- Bracketed figures such as "(4)" are open bottles: keep them, with their brackets.
- This writer's "4" can look like "H" and "1" like "|"; "+" can look like "t".
- The writing often sits slightly above or below its printed line, and photographed pages may be slanted: follow the
  printed row lines carefully. Use the order of the printed names to keep figures on the right line.
- Ignore lines with no handwriting, totals and signatures.
Known printed names (match to these spellings where possible): {names}

Return ONLY JSON, no other text:
{{"bar": "<bar name written at the top, or empty>", "date": "<date written at the top, or empty>",
 "rows": [{{"article": "<printed name>", "working": "<handwritten working>", "column": "main" or "cans",
           "confidence": "high" | "medium" | "low", "note": "<crossed out / unclear / empty>"}}]}}"""

def extract_rows(images, printed_names, api_key=None, model=None, progress=None):
    """Returns (rows DataFrame, header dict). Raises RuntimeError if no API key."""
    cl = client(api_key)
    model = model or os.environ.get("STOCK_OCR_MODEL", "claude-sonnet-5-5")
    out, head = [], {}
    for n, img in enumerate(images, start=1):
        if progress:
            progress(n, len(images))
        msg = cl.messages.create(model=model, max_tokens=4000, messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(img)}},
            {"type": "text", "text": PROMPT.format(names="; ".join(printed_names))}]}])
        out += _parse_reply(msg, n, head)
    return pd.DataFrame(out, columns=ROW_COLS), head

ROW_COLS = ["page", "article", "working", "column", "confidence", "note"]

def blank_rows(masters):
    """Manual entry: every printed line, working empty."""
    cs = masters.count_sheet
    return pd.DataFrame({"page": "", "article": cs["Printed name"], "working": "", "column": "main", "confidence": "", "note": ""})

# ------------------------------------------------------------------ dataset
_SIZE = re.compile(r"^\d+(\.\d+)?\s*(ml|ltr|l|cl)?$")

def _tokens(name):
    return {t for t in re.split(r"[^a-z0-9.]+", norm(name)) if t and t not in ("can", "cans", "ml", "ltr") and not _SIZE.match(t)}

def _can_code(masters, name):
    """The can article whose name words all appear in the printed name (Tusker Lager -> Tusker Lager Can 500ml).
    None when there is no such can (Tusker Lite) or more than one fits (White Cap -> Crisp Can or Lager Can?)."""
    want = _tokens(name)
    hits = [c for c, a in masters.am.iterrows()
            if re.search(r"\bcans?\b", norm(a["MC Article Name"])) and _tokens(a["MC Article Name"]) and _tokens(a["MC Article Name"]) <= want]
    if len(hits) > 1:                                   # prefer the one using the most of the printed words
        best = max(len(_tokens(masters.am.loc[c, "MC Article Name"])) for c in hits)
        hits = [c for c in hits if len(_tokens(masters.am.loc[c, "MC Article Name"])) == best]
    return hits[0] if len(hits) == 1 else None

def _figures(working):
    """The numbers in a working, as a sorted list (6x5+3 -> [3, 5, 6]) – to spot the same writing read twice."""
    return sorted(re.findall(r"\d+(?:\.\d+)?", str(working or "")))

def _same_writing(a, b):
    """True when two workings are very likely the same handwriting read twice: the same total, or most of the
    figures in common (23+9+5 and 9+9+23; 8x3+4+5 and 5+8x3+4+2)."""
    fa, fb = _figures(a), _figures(b)
    if not fa or not fb:
        return False
    va, vb = calc(a)[0], calc(b)[0]
    if va is not None and vb is not None and abs(va - vb) <= max(1.0, 0.1 * max(va, vb)):
        return True
    common, rest = 0, list(fb)
    for x in fa:
        if x in rest:
            rest.remove(x); common += 1
    return common / max(len(fa), len(fb)) >= 0.6

SECOND_COLUMN = ("cans", "can", "bottles", "bottle", "second")

def build_dataset(rows, masters, second_column_as="bottles"):
    """rows (article, working, column, ...) -> dataset with qty, MC code, MC qty and issues.

    The count sheet has a main column (TOTS) and a second column (BOTTLES, sometimes headed CANS by pen).
    second_column_as="bottles" (default): a figure in the second column is a count of the PRINTED article itself –
        the bars count beers there, they do not stock canned beer. If the same figures were also read in the main
        column it is the same writing read twice and is not counted; if the main column has different figures,
        the second column is NOT added (flagged for the reviewer): on the scans so far it was the same writing read
        twice, or a figure the main column already covers.
    second_column_as="cans": the figure is counted on the can article of that name (Tusker Lager -> Tusker Lager
        Can 500ml); when there is no such can, or the name is ambiguous, it falls back to the printed article."""
    rows = rows.copy()
    rows["colnorm"] = rows["column"].astype(str).str.lower().str.strip()
    mains = {}
    for r in rows.itertuples(index=False):
        if not r.colnorm.startswith(SECOND_COLUMN):
            mains.setdefault((r.page, norm(r.article)), []).append(r.working)
    recs = []
    for r in rows.itertuples(index=False):
        w = "" if pd.isna(r.working) else str(r.working)
        val, err = calc(w)
        if val is None and not err:
            continue                                        # blank line
        col = r.colnorm or "main"
        notes = []
        second = col.startswith(SECOND_COLUMN)
        code = fac = None
        if second:
            main_w = [x for x in mains.get((r.page, norm(r.article)), []) if not pd.isna(x) and str(x).strip() and calc(str(x))[0] is not None]
            if main_w:
                # the line already has a figure in the main column: the second column is either the same writing read
                # twice or a separate figure the reader must judge – never added silently
                why = ("same figures as the main column (read twice)" if any(_same_writing(x, w) for x in main_w)
                       else "a different figure also sits in the main column")
                notes.append(f"{why} – not counted; if it should be added, put it in the main column's working")
                code, fac = masters.resolve_count_name(r.article)
                recs.append(dict(page=r.page, article=r.article, column=col, working=w, qty=val, mc_code=code,
                                 mc_article=masters.name(code) if code else "", per_mc_unit=fac or 1.0, qty_mc=None,
                                 confidence=r.confidence, issues="; ".join(notes + ([str(r.note)] if r.note and str(r.note) != "nan" else []))))
                continue
            if second_column_as == "cans" or re.search(r"\bcans?\b", norm(r.article)):
                code, fac = _can_code(masters, r.article), 1.0
                if code is None:
                    notes.append("no single can article for this name – counted as the printed article")
            if code is None:
                code, fac = masters.resolve_count_name(r.article)
        else:
            code, fac = masters.resolve_count_name(r.article)
        issues = [x for x in (err, "" if code else "name not matched to an MC article",
                              "low confidence – check against the sheet" if str(r.confidence).lower() == "low" else "",
                              *notes, str(r.note) if r.note and str(r.note) != "nan" else "") if x]
        recs.append(dict(page=r.page, article=r.article, column=col, working=w, qty=val, mc_code=code,
                         mc_article=masters.name(code) if code else "", per_mc_unit=fac,
                         qty_mc=(val / fac) if (val is not None and code) else None, confidence=r.confidence, issues="; ".join(issues)))
    return pd.DataFrame(recs, columns=["page", "article", "column", "working", "qty", "mc_code", "mc_article", "per_mc_unit", "qty_mc", "confidence", "issues"])

def rebuild_saved(path, masters, second_column_as="bottles"):
    """Re-reads a kept scan dataset (data/ocr/*.xlsx) from its reviewed lines ('Lines as saved') with the current rules.
    Returns (dataset, count)."""
    xl = pd.ExcelFile(path)
    sheet = "Lines as saved" if "Lines as saved" in xl.sheet_names else ("Lines as read" if "Lines as read" in xl.sheet_names else None)
    if sheet is None:
        raise ValueError(f"{path}: no 'Lines as saved' sheet – this file is not a kept scan dataset.")
    rows = xl.parse(sheet)
    for c in ("page", "article", "working", "column", "confidence", "note"):
        if c not in rows.columns:
            rows[c] = ""
    ds = build_dataset(rows, masters, second_column_as)
    return ds, to_count(ds)

def to_count(dataset):
    """Reviewed dataset -> count lines (code, qty, article) for Store.save_count."""
    d = dataset.dropna(subset=["mc_code", "qty_mc"])
    g = d.groupby("mc_code", as_index=False).agg(qty=("qty_mc", "sum"), article=("mc_article", "first"))
    g["mc_code"] = g["mc_code"].astype(int)
    return g.rename(columns={"mc_code": "code"})

def kept_files(folder, bar):
    """Latest kept scan dataset per day and count type for a bar: DataFrame[date, kind, path, saved]."""
    import glob
    rows = []
    for p in glob.glob(os.path.join(folder, f"{bar}_*.xlsx")):
        parts = os.path.basename(p)[:-5].split("_")
        # <bar>_<date>_<kind>_<yyyymmdd>_<hhmmss>; bar keys of other restaurants may contain '_' themselves
        if len(parts) < 5 or not re.match(r"\d{4}-\d{2}-\d{2}$", parts[-4]):
            continue
        rows.append(dict(date=parts[-4], kind=parts[-3], saved=parts[-2] + "_" + parts[-1], path=p, bar_part="_".join(parts[:-4])))
    df = pd.DataFrame(rows, columns=["date", "kind", "saved", "path", "bar_part"])
    df = df[df.bar_part == bar]
    return df.sort_values("saved").groupby(["date", "kind"], as_index=False).last().sort_values("date")[["date", "kind", "saved", "path"]]

def compare_counts(old, new, masters):
    """old/new count frames (code, qty) -> the lines that differ."""
    j = old.set_index("code").qty.rename("before").to_frame().join(new.set_index("code").qty.rename("after"), how="outer").fillna(0)
    j = j[(j.before - j.after).abs() > 1e-9]
    j.insert(0, "article", [masters.name(c) for c in j.index])
    return j.reset_index()
