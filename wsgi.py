"""WSGI entry point for servers other than Passenger, e.g. on a VPS:
    gunicorn --workers 3 --timeout 180 wsgi:app
    waitress-serve --port=8501 wsgi:app
(cPanel shared hosting uses passenger_wsgi.py instead.)"""
from passenger_wsgi import application as app  # noqa: F401  (same settings: .env next to this file)

application = app
