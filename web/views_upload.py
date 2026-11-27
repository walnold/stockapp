"""Upload: count / MC / POS files, scanned count sheets (AI or manual), re-reading kept scans, clearing a day, new month."""
import datetime as dt, io, os, pickle, time
import pandas as pd
from flask import render_template, request, redirect, url_for, send_file, jsonify, session, abort
from klg_daily import ocr, scans as scans_mod
from klg_daily.cli import DATA, load_count, load_mc, load_pos
from klg_daily.store import Store, sha256
from .core import (store, selection, masters, login_required, need, ok, warn, err, info, save_upload, new_job, job_read, job_write, job_lock,
                   run_in_background, WORK, DB, current_user, log)


def _work_path():
    me = current_user(); sel = selection()
    os.makedirs(WORK, exist_ok=True)
    return os.path.join(WORK, f"ocr_{scans_mod.safe(me['username'])}__{scans_mod.safe(sel['bar'])}.pkl")


def load_work():
    p = _work_path()
    if os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    return None


def save_work(w):
    with open(_work_path(), "wb") as f:
        pickle.dump(w, f)


def drop_work():
    w = load_work()
    p = _work_path()
    if os.path.exists(p):
        os.remove(p)
    if w:
        for f in w.get("pngs") or []:
            if f and f != w.get("path") and os.path.exists(f):
                os.remove(f)


def _rows_from_form(f):
    cols = ["page", "article", "working", "column", "confidence", "note"]
    vals = {c: f.getlist(c + "[]") for c in cols}
    n = max((len(v) for v in vals.values()), default=0)
    rows = []
    for i in range(n):
        r = {c: (vals[c][i] if i < len(vals[c]) else "") for c in cols}
        if not str(r["article"]).strip() and not str(r["working"]).strip():
            continue
        try:
            r["page"] = int(r["page"]) if str(r["page"]).strip() else ""
        except ValueError:
            pass
        rows.append(r)
    return pd.DataFrame(rows, columns=cols)


def _upload_scan_async(sid, restaurant):
    """Cloudinary upload – in a background thread when STOCK_BACKGROUND_THREADS=1, otherwise within this request (shared
    hosting may stop a thread once the page has been sent). A failed upload is retried from Count scans or with
    `python manage.py scans upload-pending` (e.g. from a cron job)."""
    def run():
        s = Store(DB); s.user = "cloud-upload"
        try:
            scans_mod.upload_and_record(s, sid, restaurant)
        except Exception as e:
            log.warning("Cloudinary upload of scan %s: %s", sid, e)
        finally:
            s.con.close()
    run_in_background(run)


# ------------------------------------------------------------------ AI reading, one step per request
def _ocr_timeout():
    return float(os.environ.get("STOCK_OCR_TIMEOUT", "90") or 90)


def _fatal(e):
    """Errors that will not go away by trying again: wrong / missing key, no access to the model, a broken file."""
    name = type(e).__name__
    return name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError", "BadRequestError", "RuntimeError") or \
        "credit balance" in str(e).lower()


PUBLIC = ("status", "done", "total", "next", "phase", "error", "attempts", "last_error")


def public_job(j, **extra):
    """What the browser may see of a job (never the API key, the file paths or the lines read)."""
    return dict({k: j.get(k) for k in PUBLIC}, **extra) if j else dict(status="error", error="this reading is no longer available – start it again")


def scan_step(jid):
    """One step of reading job `jid`: prepare the next page, read it with the AI, or finish. Each step is one page
    render or one AI call (about 5–40 seconds), well inside a shared host's request time limit."""
    j = job_read(jid)
    if not j or j.get("status") != "running":
        return j
    with job_lock(jid, stale=2 * _ocr_timeout() + 60) as got:
        if not got:
            return dict(j, busy=True)                         # another tab / request is doing this step
        j = job_read(jid)
        if j.get("status") != "running":
            return j
        n, pages = j["next"], j.get("pages") or {}
        if n > j["total"]:
            return _finish(jid, j)
        tries = (j.get("attempts") or 0) + 1
        try:
            if str(n) not in pages:
                kind, f = ocr.prepare_page(j["path"], n, j["pages_dir"], jid)
                pages[str(n)] = dict(kind=kind, file=f)
                return job_write(jid, pages=pages, phase="read", beat=time.time(), attempts=0, last_error="")
            pg = pages[str(n)]
            rows, head = ocr.read_page(pg["kind"], pg["file"], n, j["names"], api_key=j.get("key") or None, head=j.get("head") or {})
            j = job_write(jid, rows=(j.get("rows") or []) + rows, head=head, next=n + 1, done=n, phase="prepare", attempts=0, last_error="",
                          beat=time.time())
            return _finish(jid, j) if n + 1 > j["total"] else j
        except Exception as e:
            log.warning("scan %s page %s: %s: %s", jid, n, type(e).__name__, e)
            if _fatal(e) or (str(n) not in pages and tries >= 3):          # wrong key, broken file …: stop
                return job_write(jid, status="error", error=f"page {n}: {e}", key="")
            if tries < 3:                                  # time-out, connection, rate limit: the browser asks again
                return job_write(jid, attempts=tries, last_error=str(e)[:300], beat=time.time())
            head = j.get("head") or {}                     # this page keeps failing: go on, the reviewer adds its lines
            head.setdefault("errors", []).append(f"page {n} could not be read by the AI ({str(e)[:120]}) – add its lines by hand")
            j = job_write(jid, head=head, next=n + 1, done=n, phase="prepare", attempts=0, last_error="", beat=time.time())
            return _finish(jid, j) if n + 1 > j["total"] else j


def _finish(jid, j):
    """All pages read: the lines go to the user's review (work file), the reading is logged, the key is wiped."""
    rows = pd.DataFrame(j.get("rows") or [], columns=ocr.ROW_COLS)
    head = j.get("head") or {}
    pages = [p["file"] for _, p in sorted((j.get("pages") or {}).items(), key=lambda kv: int(kv[0]))]
    if os.path.exists(j["wp"]):
        with open(j["wp"], "rb") as fh:
            wk = pickle.load(fh)
        if wk.get("jid") == jid:
            wk.update(rows=rows, orig=rows.copy(), head=head, pngs=pages, pages=j["total"])
            with open(j["wp"], "wb") as fh:
                pickle.dump(wk, fh)
    s2 = Store(DB); s2.user = j["user"]
    try:
        s2.audit("OCR READ", j["bar"], j["day"], f"{j['total']} pages, {len(rows)} lines read by AI; header: {head}", j["file"], j["sha"], len(rows))
    finally:
        s2.con.close()
    return job_write(jid, status="done", key="", rows=[], names=[])


def register(app):

    @app.route("/upload")
    @login_required
    def upload():
        need("upload")
        sel = selection(); s = store(); m = masters()
        day = sel["day"]
        have = s.loaded(sel["bar"], day)
        mc_issues = s.mc_checks(sel["bar"]) if session.pop("show_mc_issues", False) else None
        kept = ocr.kept_files(os.path.join(DATA, "ocr"), sel["bar"])
        rp = _work_path().replace("ocr_", "reread_")
        reread = None
        if os.path.exists(rp):
            with open(rp, "rb") as fh:
                reread = pickle.load(fh)
            os.remove(rp)
        last = s.last_daily_count_before(sel["bar"], day.replace(day=1))
        return render_template("upload.html", page_title="Upload", have=have, kitchen_rcs=s.org.revenue_centres(sel["bar"]), kitchen_default=s.org.default_supply(sel["bar"]), mc_issues=mc_issues, work=load_work(), kept=kept,
                               reread=reread, last_close=last, ms=day.replace(day=1), has_key=bool(os.environ.get("ANTHROPIC_API_KEY")))

    @app.route("/upload/files", methods=["POST"])
    @login_required
    def upload_files():
        need("upload")
        sel = selection(); s = store(); m = masters(); bar, day = sel["bar"], sel["day"]
        f, files = request.form, request.files
        did = False
        if files.get("mc") and files["mc"].filename:
            did = True
            p = save_upload(files["mc"])
            try:
                lines, ch, unk = load_mc(m, s, bar, p, files["mc"].filename)
                iss = lines.attrs.get("issues")
                ok(f"MC: {len(lines)} of {lines.attrs.get('file_lines', len(lines))} file lines loaded ({lines.date.min():%d %b} – {lines.date.max():%d %b}); "
                   f"{ch} changes vs earlier uploads" + (f"; unknown articles: {unk}" if unk else ""))
                if lines.attrs.get("older"):
                    warn(f"This MC file is an OLDER export than one already loaded (it ends {lines.date.max():%d %b}). Nothing was removed: "
                         f"{lines.attrs.get('kept', 0)} line(s) from the newer export were kept. Load MC files oldest first, or just the latest month-to-date file.")
                if iss is not None and len(iss):
                    bad = iss.action.str.startswith("NOT") | iss.action.str.contains("NOT in expected") | iss.action.str.contains("will not show")
                    (warn if bad.any() else info)(f"MC file check: {len(iss)} line(s) corrected or not used – {int(bad.sum())} need attention (table below, and Data checks).")
                    session["show_mc_issues"] = True
                if unk:
                    info("Articles in this MC file that are not in the inventory master can be added under Items & recipes → Not in inventory.")
            except Exception as e:
                err(f"MC file not loaded: {e}")
        if files.get("pos") and files["pos"].filename and sel["kind"] != "Warehouse":
            did = True
            p = save_upload(files["pos"]); basis = f.get("basis", "MTD")
            try:
                lines, warns, old = load_pos(m, s, bar, day, p, basis, files["pos"].filename)
                ok(f"POS ({'month to date' if basis == 'MTD' else 'day only'}) for {day}: {len(lines)} lines" + (f" – replaced {old} earlier lines" if old else ""))
                for w in warns:
                    warn(w)
            except Exception as e:
                err(f"POS file not loaded: {e}")
        if files.get("count") and files["count"].filename:
            did = True
            kind = f.get("kind", "Daily"); column = f.get("column", "close")
            cday = day.replace(day=1) if kind == "Opening" else day
            p = save_upload(files["count"])
            try:
                df, um, old = load_count(m, s, bar, cday, p, kind, column, files["count"].filename)
                if s.deactivate_scans(bar, cday, kind):
                    info("The scan kept for this count is no longer the active one (the count now comes from this file).")
                ok(f"{kind} count for {cday}: {len(df)} articles" + (f" – replaced {old} earlier lines" if old else ""))
                if um:
                    warn("Names not matched (add them under Items & recipes → Count-sheet names): " + "; ".join(f"{a} ({q:g})" for a, q in um))
            except Exception as e:
                err(f"Count file not loaded: {e}")
        if not did:
            warn("Choose at least one file to load.")
        return redirect(url_for("upload"))

    # ---------------------------------------------------------- scanned count sheet
    @app.route("/upload/scan", methods=["POST"])
    @login_required
    def upload_scan():
        need("upload")
        sel = selection(); m = masters()
        fs = request.files.get("scan")
        if not fs or not fs.filename:
            err("Choose the scanned count sheet (PDF or photo)."); return redirect(url_for("upload"))
        ext = os.path.splitext(fs.filename)[1].lower()
        if ext not in (".pdf", ".png", ".jpg", ".jpeg", ".webp"):
            err("The scan must be a PDF or a photo (PNG / JPG)."); return redirect(url_for("upload"))
        drop_work()
        p = save_upload(fs, os.path.join(WORK, "scans"))
        kind = request.form.get("kind", "Daily")
        w = dict(file=fs.filename, path=p, kind=kind, day=sel["day"], bar=sel["bar"], head={}, mode="manual",
                 rows=None, orig=None, second="bottles", sha=sha256(p))
        try:
            w["pages"] = ocr.page_count(p)
        except Exception as e:
            err(f"The file could not be opened as a scan: {e}"); return redirect(url_for("upload"))
        if request.form.get("mode") == "manual":
            w["rows"] = ocr.blank_rows(m); w["orig"] = w["rows"].copy()
            save_work(w)
            return redirect(url_for("scan_review"))
        key = request.form.get("key") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            err("No Anthropic API key: add ANTHROPIC_API_KEY to the .env file, type a key, or use manual entry.")
            return redirect(url_for("upload"))
        user = current_user()["username"]
        # a key typed into the form is kept in the job file (private data folder) only until the reading ends;
        # the key from .env is never written anywhere
        jid = new_job(path=p, pages_dir=os.path.join(WORK, "scans", "pages"), names=m.count_sheet["Printed name"].tolist(),
                      key=request.form.get("key") or "", wp=_work_path(), user=user, bar=sel["bar"], day=str(sel["day"]), file=fs.filename,
                      sha=w["sha"], total=w["pages"], next=1, done=0, phase="prepare", rows=[], head={}, pages={}, attempts=0)
        w["mode"] = "AI"; w["jid"] = jid; save_work(w)
        return redirect(url_for("scan_progress", jid=jid))

    def _own_job(jid):
        j = job_read(jid)
        if j is not None and j.get("user") != current_user()["username"]:
            abort(404)
        return j

    @app.route("/upload/scan/progress/<jid>")
    @login_required
    def scan_progress(jid):
        j = _own_job(jid)
        if j is None:
            return redirect(url_for("upload"))
        if j.get("status") == "done":
            return redirect(url_for("scan_review"))
        return render_template("scan_progress.html", jid=jid, j=j, page_title="Reading the scan")

    @app.route("/upload/scan/step/<jid>", methods=["POST"])
    @login_required
    def scan_step_view(jid):
        """Called again and again by the progress page until the job is done (see scan_step)."""
        need("upload")
        _own_job(jid)
        return jsonify(public_job(scan_step(jid)))

    @app.route("/job/<jid>")
    @login_required
    def job_status(jid):
        return jsonify(public_job(_own_job(jid)))

    @app.route("/upload/scan/page/<int:n>.png")
    @login_required
    def scan_page(n):
        w = load_work()
        if not w:
            abort(404)
        total = w.get("pages") or ocr.page_count(w["path"])
        if not 1 <= n <= total:
            abort(404)
        pngs = list(w.get("pngs") or [])
        f = pngs[n - 1] if len(pngs) >= n else None
        if not f or not os.path.exists(f):             # not prepared by the AI reading (manual entry): render this page only
            f, _ = ocr.preview(w["path"], n, os.path.join(WORK, "scans", "pages"), "rv_" + os.path.splitext(os.path.basename(w["path"]))[0])
            pngs += [None] * (total - len(pngs)); pngs[n - 1] = f
            w["pngs"] = pngs; save_work(w)
        ext = os.path.splitext(f)[1].lower()
        return send_file(f, mimetype={".pdf": "application/pdf", ".jpg": "image/jpeg"}.get(ext, "image/png"))

    @app.route("/upload/scan/review", methods=["GET", "POST"])
    @login_required
    def scan_review():
        need("upload")
        w = load_work(); sel = selection(); m = masters(); s = store()
        if not w or w.get("rows") is None:
            warn("No scan is being reviewed."); return redirect(url_for("upload"))
        if w["bar"] != sel["bar"]:
            warn(f"This scan was started for {w['bar']}; switch back to that bar to finish it, or discard it.");
        if request.method == "POST":
            act = request.form.get("action", "recalc")
            if act == "discard":
                drop_work(); info("Scan discarded."); return redirect(url_for("upload"))
            w["rows"] = _rows_from_form(request.form)
            w["second"] = request.form.get("second", "bottles")
            w["kind"] = request.form.get("kind", w["kind"])
            save_work(w)
            ds = ocr.build_dataset(w["rows"], m, w["second"])
            if act == "download":
                buf = io.BytesIO()
                with pd.ExcelWriter(buf) as xw:
                    ds.to_excel(xw, sheet_name="Dataset", index=False); w["rows"].to_excel(xw, sheet_name="Lines as read", index=False)
                buf.seek(0)
                return send_file(buf, as_attachment=True, download_name=f"count_{w['bar']}_{w['day']}_{w['kind']}.xlsx")
            if act == "save":
                if w["bar"] != sel["bar"]:
                    err("Switch to the bar this scan belongs to before saving."); return redirect(url_for("scan_review"))
                kind = w["kind"]; cday = w["day"].replace(day=1) if kind == "Opening" else w["day"]
                cnt = ocr.to_count(ds)
                n_issue = int((ds.issues != "").sum())
                old = s.save_count(w["bar"], cday, kind, cnt, f"OCR ({w['mode']}): {w['file']}")
                o = w["orig"].fillna(""); e = w["rows"].fillna("")
                changed = abs(len(e) - len(o)) if len(e) != len(o) else int((o["working"].astype(str).values != e["working"].astype(str).values).sum())
                os.makedirs(os.path.join(DATA, "ocr"), exist_ok=True)
                keep = os.path.join(DATA, "ocr", f"{w['bar']}_{cday}_{kind}_{dt.datetime.now():%Y%m%d_%H%M%S}.xlsx")
                with pd.ExcelWriter(keep) as xw:
                    ds.to_excel(xw, sheet_name="Dataset", index=False); w["rows"].to_excel(xw, sheet_name="Lines as saved", index=False)
                    w["orig"].to_excel(xw, sheet_name="Lines as first read", index=False)
                kept_scan = scans_mod.keep_file(DATA, w["bar"], cday, kind, w["path"], w["file"])
                pages = w.get("pages") or ocr.page_count(w["path"])
                sid = s.add_scan(w["bar"], cday, kind, w["file"], kept_scan, w["sha"], pages, keep, f"OCR ({w['mode']})")
                s.log(w["bar"], f"COUNT {kind} (OCR {w['mode']})", cday, w["file"], len(cnt), f"{changed} lines corrected by the reviewer; {n_issue} flagged")
                s.audit(("RE-UPLOAD COUNT " if old else "UPLOAD COUNT ") + kind + f" (OCR {w['mode']})", w["bar"], cday,
                        f"{len(cnt)} articles; {changed} lines corrected by the reviewer; {n_issue} lines flagged" + (f"; replaced {old} lines (kept in history)" if old else "") +
                        f"; dataset kept as {os.path.basename(keep)}; scan kept as {os.path.basename(kept_scan)}", w["file"], w["sha"], len(cnt), old)
                _upload_scan_async(sid, sel["rcode"])
                drop_work()
                ok(f"{kind} count for {cday} saved from the scan: {len(cnt)} articles" + (f" – replaced {old} earlier lines" if old else "") +
                   (". The scan is being uploaded to Cloudinary – see Count scans." if scans_mod.cloud_ready() else
                    ". The scan is kept on this PC (Cloudinary is not set up in .env)."))
                return redirect(url_for("upload"))
            ok("Recalculated.")
        ds = ocr.build_dataset(w["rows"], m, w.get("second", "bottles"))
        n_pages = w.get("pages") or ocr.page_count(w["path"])
        names = sorted(set(m.count_sheet["Printed name"].dropna().astype(str)))
        pdf_preview = w["path"].lower().endswith(".pdf") and not ocr.can_render()
        return render_template("scan_review.html", w=w, ds=ds, n_issue=int((ds.issues != "").sum()), n_pages=n_pages, names=names,
                               pdf_preview=pdf_preview, page_title="Review the scan")

    # ---------------------------------------------------------- re-read kept scans with the current rules
    @app.route("/upload/reread", methods=["POST"])
    @login_required
    def upload_reread():
        need("upload")
        sel = selection(); s = store(); m = masters(); bar = sel["bar"]
        sec = request.form.get("second", "bottles")
        kept = ocr.kept_files(os.path.join(DATA, "ocr"), bar)
        todo = []
        for r in kept.itertuples():
            ds_, cnt_ = ocr.rebuild_saved(r.path, m, sec)
            cur = s.q("SELECT code, SUM(qty) qty FROM counts WHERE bar=? AND date=? AND kind=? GROUP BY code", bar, r.date, r.kind)
            diff = ocr.compare_counts(cur, cnt_, m)
            if len(diff):
                todo.append((r, cnt_, diff))
        if request.form.get("action") == "replace":
            for r, cnt_, diff in todo:
                old = s.save_count(bar, dt.date.fromisoformat(r.date), r.kind, cnt_, f"OCR re-read: {os.path.basename(r.path)}")
                s.audit("RE-UPLOAD COUNT " + r.kind + " (OCR re-read, current rules)", bar, r.date,
                        f"{len(diff)} lines changed: " + "; ".join(f"{x.article} {x.before:g}->{x.after:g}" for x in diff.itertuples())[:900],
                        os.path.basename(r.path), sha256(r.path), len(cnt_), old)
            ok(f"{len(todo)} count(s) replaced from the re-read scans: " + ", ".join(r.date for r, _, _ in todo) if todo else "Nothing to replace.")
            return redirect(url_for("upload"))
        with open(_work_path().replace("ocr_", "reread_"), "wb") as fh:
            pickle.dump(dict(second=sec, items=[dict(date=r.date, kind=r.kind,
                                 rows=diff.rename(columns={"code": "MC Article No", "before": "stored", "after": "re-read"})) for r, _, diff in todo]), fh)
        if not todo:
            ok("All stored counts already match their scans.")
        return redirect(url_for("upload") + "#reread")

    @app.route("/upload/clear", methods=["POST"])
    @login_required
    def upload_clear():
        need("clear")
        sel = selection(); s = store()
        what = request.form.get("what", "")
        if not request.form.get("sure"):
            warn("Tick the box to confirm."); return redirect(url_for("upload"))
        target = sel["day"].replace(day=1) if what == "Count – Opening" else sel["day"]
        n = s.clear(sel["bar"], target, what)
        if what.startswith("Count"):
            s.deactivate_scans(sel["bar"], target, what.split("–")[-1].strip())
        ok(f"Cleared {n} lines (a copy is kept in the history).")
        return redirect(url_for("upload"))

    @app.route("/upload/newmonth", methods=["POST"])
    @login_required
    def upload_newmonth():
        need("upload")
        sel = selection(); s = store()
        ms = sel["day"].replace(day=1)
        l, n = s.carry_forward_opening(sel["bar"], ms)
        (ok if l else warn)(f"Opening for {ms:%B %Y}: {n} articles from the {l} count." if l else "No daily count from an earlier date yet.")
        return redirect(url_for("upload"))
