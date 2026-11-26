"""Count scans: the scanned count sheets behind the stored counts, by bar and date, with their Cloudinary copies."""
import os
import pandas as pd
from flask import render_template, request, redirect, url_for, send_file, abort
from klg_daily import ocr, scans as scans_mod
from klg_daily.cli import DATA
from klg_daily.store import sha256
from .core import store, selection, login_required, need, ok, err, warn, info, save_upload, WORK
from .views_upload import _upload_scan_async


def _scan(sid):
    s = store(); sel = selection()
    r = s.q("SELECT * FROM scans WHERE id=?", int(sid))
    if r.empty or r.bar.iloc[0] not in set(sel["all_bars"].bar_key):
        abort(404)
    return r.iloc[0]


def register(app):

    @app.route("/scans")
    @login_required
    def scans():
        sel = selection(); s = store(); bar, day = sel["bar"], sel["day"]
        month = day.strftime("%Y-%m")
        allm = s.scans(bar, month=month)
        on_day = allm[allm.date.isin([str(day), str(day.replace(day=1))])] if len(allm) else allm
        # the opening count is dated the 1st: show it on the 1st only
        if len(on_day):
            on_day = on_day[(on_day.date == str(day)) | ((on_day.kind == "Opening") & (day.day == 1))]
        active = on_day[on_day.active == 1] if len(on_day) else on_day
        older = on_day[on_day.active != 1] if len(on_day) else on_day
        # what is behind each count stored for this day
        counts = s.q("SELECT kind, COUNT(*) articles, MAX(source) source, MAX(loaded_at) loaded_at FROM counts WHERE bar=? AND date=? GROUP BY kind", bar, str(day))
        details = []
        for r in active.itertuples():
            lines = s.q("SELECT code AS 'MC Article No', article, qty FROM counts WHERE bar=? AND date=? AND kind=? ORDER BY article", bar, r.date, r.kind)
            ds = pd.DataFrame()
            if r.dataset_path and os.path.exists(r.dataset_path):
                try:
                    ds = pd.read_excel(r.dataset_path, sheet_name="Dataset")
                except Exception:
                    ds = pd.DataFrame()
            n_pages = r.pages or 0
            details.append(dict(scan=r, lines=lines, ds=ds, pages=range(1, (n_pages or 0) + 1), exists=os.path.exists(r.local_path or ""),
                                pdf_preview=str(r.local_path or "").lower().endswith(".pdf") and not ocr.can_render()))
        kept = ocr.kept_files(os.path.join(DATA, "ocr"), bar)
        legacy = kept[(kept.date == str(day)) & ~kept.path.isin(set(allm.dataset_path) if len(allm) else set())] if len(kept) else kept
        month_list = pd.DataFrame()
        if len(allm):
            a = allm[allm.active == 1]
            month_list = a.groupby("date").agg(kinds=("kind", lambda x: ", ".join(sorted(set(x)))), scans=("id", "count"),
                                                cloud=("cloud_status", lambda x: ", ".join(sorted(set(str(v) for v in x))))).reset_index().sort_values("date", ascending=False)
        return render_template("scans.html", page_title="Count scans", active=active, older=older, counts=counts, details=details,
                               legacy=legacy, legacy_names=[os.path.basename(x) for x in legacy.path] if len(legacy) else [], month_list=month_list, month=day.strftime("%B %Y"))

    @app.route("/scans/<int:sid>/page/<int:n>.png")
    @login_required
    def scan_image(sid, n):
        r = _scan(sid)
        if not r.local_path or not os.path.exists(r.local_path):
            abort(404)
        if not 1 <= n <= max(int(r.pages or 0), 1):
            abort(404)
        # only page n is rendered (and kept in .pages/): rendering every page at once can exceed a shared host's memory limit
        f, mt = ocr.preview(r.local_path, n, os.path.join(os.path.dirname(r.local_path), ".pages"), str(sid))
        return send_file(f, mimetype=mt)

    @app.route("/scans/<int:sid>/file")
    @login_required
    def scan_file(sid):
        r = _scan(sid)
        if not r.local_path or not os.path.exists(r.local_path):
            abort(404)
        return send_file(r.local_path, as_attachment=True, download_name=f"{r.bar}_{r.date}_{r.kind}_{r.file_name}")

    @app.route("/scans/<int:sid>/upload", methods=["POST"])
    @login_required
    def scan_upload(sid):
        need("upload")
        r = _scan(sid)
        status, msg = scans_mod.upload_and_record(store(), sid, selection()["rcode"])
        if status == "uploaded":
            ok("Uploaded to Cloudinary.")
        elif status == "not set up":
            warn("Cloudinary is not set up: add CLOUDINARY_URL (or CLOUDINARY_CLOUD_NAME / CLOUDINARY_API_KEY / CLOUDINARY_API_SECRET) to the .env file and restart the app.")
        else:
            err(f"Upload failed: {msg}")
        return redirect(url_for("scans"))

    @app.route("/scans/upload-pending", methods=["POST"])
    @login_required
    def scan_upload_pending():
        need("upload")
        sel = selection(); s = store()
        todo = s.q("SELECT id FROM scans WHERE bar=? AND COALESCE(cloud_status,'') <> 'uploaded'", sel["bar"])
        done = failed = 0
        for sid in todo.id:
            st, _ = scans_mod.upload_and_record(s, int(sid), sel["rcode"])
            done += st == "uploaded"; failed += st != "uploaded"
        (ok if not failed else warn)(f"{done} scan(s) uploaded, {failed} not uploaded." if len(todo) else "Nothing waiting to be uploaded.")
        return redirect(url_for("scans"))

    @app.route("/scans/attach", methods=["POST"])
    @login_required
    def scan_attach():
        """Keeps a scan for a count that was loaded from a file or typed in (no AI reading)."""
        need("upload")
        sel = selection(); s = store()
        fs = request.files.get("scan"); kind = request.form.get("kind", "Daily")
        if not fs or not fs.filename:
            err("Choose the scan to attach."); return redirect(url_for("scans"))
        ext = os.path.splitext(fs.filename)[1].lower()
        if ext not in (".pdf", ".png", ".jpg", ".jpeg", ".webp"):
            err("The scan must be a PDF or a photo (PNG / JPG)."); return redirect(url_for("scans"))
        cday = sel["day"].replace(day=1) if kind == "Opening" else sel["day"]
        tmp = save_upload(fs, os.path.join(WORK, "scans"))
        kept = scans_mod.keep_file(DATA, sel["bar"], cday, kind, tmp, fs.filename)
        try:
            pages = ocr.page_count(kept)
        except Exception as e:
            os.remove(kept); err(f"The file could not be opened as a scan: {e}"); return redirect(url_for("scans"))
        has_count = s.con.execute("SELECT COUNT(*) FROM counts WHERE bar=? AND date=? AND kind=?", (sel["bar"], str(cday), kind)).fetchone()[0]
        sid = s.add_scan(sel["bar"], cday, kind, fs.filename, kept, sha256(kept), pages, "", "attached")
        s.audit("SCAN ATTACHED", sel["bar"], cday, f"{kind} scan {fs.filename} ({pages} pages) kept as {os.path.basename(kept)}" + ("" if has_count else "; no count stored yet for this day"),
                fs.filename, sha256(kept), pages)
        _upload_scan_async(sid, sel["rcode"])
        ok(f"Scan attached to the {kind} count of {cday}." + ("" if has_count else " Note: no count is stored for that day yet."))
        return redirect(url_for("scans"))
