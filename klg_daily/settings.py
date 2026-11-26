"""Folders and switches shared by the web app, the command line and manage.py.

Everything comes from environment variables (normally the .env file next to the app – see .env.example).
The .env file must be loaded BEFORE this module is imported (passenger_wsgi.py, run_web.py and manage.py do that)."""
import os

# Settings are named STOCK_… (the app serves any restaurant or unit). A .env from an older version may still use the
# old KLG_… names: those are taken over for every STOCK_… setting that is not set.
for _old in [k for k in os.environ if k.startswith("KLG_")]:
    if not os.environ.get("STOCK_" + _old[4:], "").strip():
        os.environ["STOCK_" + _old[4:]] = os.environ[_old]

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_path(p):
    """A folder or file from the settings: relative paths are taken from the app folder (not from wherever the app
    happens to be started), so ../stock_data is the folder next to the app."""
    p = os.path.expanduser(p.strip())
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(HERE, p))


# On a server the data can live outside the app (and outside the website folder): set STOCK_DATA_DIR / STOCK_REPORTS_DIR.
DATA = app_path(os.environ.get("STOCK_DATA_DIR") or "data")
REPORTS = app_path(os.environ.get("STOCK_REPORTS_DIR") or "reports")
WORK = os.path.join(DATA, "work")


def flag(name, default=False):
    """True for 1 / true / yes / on (any case); `default` when the variable is not set or empty."""
    v = os.environ.get(name, "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def number(name, default):
    try:
        return type(default)(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def background_threads():
    """STOCK_BACKGROUND_THREADS=1: Cloudinary uploads run in a background thread (fine on a PC or a VPS).
    0 (the default on shared hosting, set in passenger_wsgi.py): they run inside the request, because Passenger /
    LiteSpeed may freeze or kill a thread as soon as the response has been sent."""
    return flag("STOCK_BACKGROUND_THREADS", False)


def base_url():
    """STOCK_BASE_URL, e.g. https://stock.example.co.ke (or https://example.co.ke/stock): used for links in e-mails.
    Empty = taken from the request that sends the e-mail."""
    return os.environ.get("STOCK_BASE_URL", "").strip().rstrip("/")
