"""Scanned count sheets: a copy of every scan saved as a count is kept in data/scans/<bar>/ and uploaded to Cloudinary.

Cloudinary credentials come from the .env file next to the app (never from the code):
    CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name>
or the three separate settings
    CLOUDINARY_CLOUD_NAME=...  CLOUDINARY_API_KEY=...  CLOUDINARY_API_SECRET=...
Optional:
    CLOUDINARY_FOLDER=stock_scans     folder in the Cloudinary media library
    CLOUDINARY_PDF_TYPE=raw               raw (default: the PDF is stored and delivered as is) or image
                                          (Cloudinary can show PDF pages as images, but free accounts block PDF
                                          delivery unless "Allow delivery of PDF and ZIP files" is switched on)
If Cloudinary is not set up, scans are still kept on this PC and the upload can be retried later."""
import datetime as dt, os, re, shutil

def cloud_settings():
    url = os.environ.get("CLOUDINARY_URL", "").strip()
    name = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
    key = os.environ.get("CLOUDINARY_API_KEY", "").strip()
    secret = os.environ.get("CLOUDINARY_API_SECRET", "").strip()
    if url:
        m = re.match(r"cloudinary://([^:]+):([^@]+)@(.+)$", url)
        if m:
            key, secret, name = m.group(1), m.group(2), m.group(3)
    return dict(cloud_name=name, api_key=key, api_secret=secret,
                folder=os.environ.get("CLOUDINARY_FOLDER", "stock_scans").strip() or "stock_scans",
                pdf_type=(os.environ.get("CLOUDINARY_PDF_TYPE", "raw").strip().lower() or "raw"))


def cloud_ready():
    s = cloud_settings()
    return bool(s["cloud_name"] and s["api_key"] and s["api_secret"])


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(s)).strip("_") or "x"


def keep_file(data_dir, bar, date, kind, src_path, original_name):
    """Copies the scan into data/scans/<bar>/<date>_<kind>_<timestamp>.<ext>; returns the new path."""
    ext = os.path.splitext(original_name or src_path)[1].lower() or ".pdf"
    folder = os.path.join(data_dir, "scans", safe(bar))
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, f"{date}_{safe(kind)}_{dt.datetime.now():%Y%m%d_%H%M%S}{ext}")
    shutil.copy2(src_path, dst)
    return dst


def upload(local_path, bar, date, kind, restaurant=""):
    """Uploads one scan. Returns (url, public_id). Raises on any failure (the caller records it)."""
    s = cloud_settings()
    if not (s["cloud_name"] and s["api_key"] and s["api_secret"]):
        raise RuntimeError("Cloudinary is not set up – add CLOUDINARY_URL (or CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, "
                           "CLOUDINARY_API_SECRET) to the .env file and restart the app.")
    import cloudinary, cloudinary.uploader
    cloudinary.config(cloud_name=s["cloud_name"], api_key=s["api_key"], api_secret=s["api_secret"], secure=True)
    ext = os.path.splitext(local_path)[1].lower()
    rtype = (s["pdf_type"] if s["pdf_type"] in ("raw", "image") else "raw") if ext == ".pdf" else "image"
    stem = os.path.splitext(os.path.basename(local_path))[0]
    public_id = stem + (ext if rtype == "raw" else "")          # raw files keep their extension in the id
    folder = "/".join(x for x in (s["folder"], safe(restaurant) if restaurant else "", safe(bar)) if x)
    r = cloudinary.uploader.upload(local_path, resource_type=rtype, folder=folder, public_id=public_id, overwrite=True,
                                   use_filename=False, unique_filename=False,
                                   tags=[safe(bar), str(date), safe(kind), "count_sheet"],
                                   context={"bar": str(bar), "date": str(date), "kind": str(kind)},
                                   timeout=int(os.environ.get("CLOUDINARY_TIMEOUT", "60") or 60))
    return r.get("secure_url") or r.get("url"), r.get("public_id")


def upload_and_record(store, sid, restaurant=""):
    """Uploads scan `sid` and stores the result (status ok / failed / not set up) on the scans row."""
    row = store.q("SELECT * FROM scans WHERE id=?", int(sid))
    if row.empty:
        return "missing", "scan not found"
    r = row.iloc[0]
    if not cloud_ready():
        store.set_scan_cloud(sid, "not set up", error="Cloudinary credentials are not in the .env file")
        return "not set up", ""
    try:
        url, pid = upload(r.local_path, r.bar, r.date, r.kind, restaurant)
        store.set_scan_cloud(sid, "uploaded", url, pid)
        store.audit("SCAN UPLOADED TO CLOUDINARY", r.bar, r.date, f"{r.kind} scan {r.file_name} -> {pid}")
        return "uploaded", url
    except Exception as e:
        store.set_scan_cloud(sid, "failed", error=str(e))
        store.audit("SCAN UPLOAD FAILED", r.bar, r.date, f"{r.kind} scan {r.file_name}: {str(e)[:300]}")
        return "failed", str(e)
