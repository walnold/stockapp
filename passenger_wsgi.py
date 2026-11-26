"""Entry point for shared hosting (cPanel "Setup Python App" / Phusion Passenger / LiteSpeed). See HOSTING.md.
Passenger imports this file and serves `application`. Settings come from the .env file next to this file (or the
"Environment variables" of the Setup Python App page – those win over .env)."""
import os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

from dotenv import load_dotenv
load_dotenv(os.path.join(HERE, ".env"))
import klg_daily.settings  # noqa: E402,F401  (also accepts the older KLG_… setting names)
# Passenger may freeze or stop a thread once a page has been sent: do everything inside the request
# (scan reading is driven step by step from the browser anyway). Set STOCK_BACKGROUND_THREADS=1 in .env to override.
if not os.environ.get("STOCK_BACKGROUND_THREADS", "").strip():
    os.environ["STOCK_BACKGROUND_THREADS"] = "0"

from web import create_app

application = create_app()
app = application                     # some hosts look for `app`
