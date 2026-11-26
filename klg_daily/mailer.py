"""E-mail (password reset links, new-account links) over SMTP – only Python's standard library is used.

Settings (.env):
    MAIL_SERVER=mail.yourcompany.co.ke      cPanel: Email Accounts -> Connect Devices shows the server and ports
    MAIL_PORT=465                           465 = SSL (MAIL_USE_SSL=1), 587 = STARTTLS (MAIL_USE_TLS=1), 25 = plain
    MAIL_USE_SSL=1
    MAIL_USE_TLS=0
    MAIL_USERNAME=stock@yourcompany.co.ke   the mailbox the app sends from (create it in cPanel -> Email Accounts)
    MAIL_PASSWORD=...
    MAIL_FROM=stock@yourcompany.co.ke       defaults to MAIL_USERNAME; many hosts reject any other sender
    MAIL_FROM_NAME=Bar stock control
    MAIL_TIMEOUT=20
Without MAIL_SERVER no e-mail is sent: "Forgot password?" then becomes a request the administrator sees under Users."""
import os, smtplib, ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape
from .settings import flag, number

APP_NAME = "Bar stock control"


def settings():
    user = os.environ.get("MAIL_USERNAME", "").strip()
    port = number("MAIL_PORT", 0)
    use_ssl = flag("MAIL_USE_SSL", port == 465)
    return dict(server=os.environ.get("MAIL_SERVER", "").strip(), port=port or (465 if use_ssl else 587), use_ssl=use_ssl,
                use_tls=flag("MAIL_USE_TLS", not use_ssl and port in (0, 587)), username=user,
                password=os.environ.get("MAIL_PASSWORD", ""), sender=os.environ.get("MAIL_FROM", "").strip() or user,
                sender_name=os.environ.get("MAIL_FROM_NAME", "").strip() or APP_NAME, timeout=number("MAIL_TIMEOUT", 20))


def configured():
    s = settings()
    return bool(s["server"] and s["sender"])


def send(to, subject, text, html=None):
    """Sends one message. Raises on any failure (the caller decides what the user sees)."""
    s = settings()
    if not configured():
        raise RuntimeError("e-mail is not set up – add MAIL_SERVER and MAIL_USERNAME / MAIL_FROM to the .env file")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, formataddr((s["sender_name"], s["sender"])), to
    msg["Message-ID"] = make_msgid(domain=s["sender"].split("@")[-1] or None)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    ctx = ssl.create_default_context()
    if s["use_ssl"]:
        conn = smtplib.SMTP_SSL(s["server"], s["port"], timeout=s["timeout"], context=ctx)
    else:
        conn = smtplib.SMTP(s["server"], s["port"], timeout=s["timeout"])
    try:
        conn.ehlo()
        if s["use_tls"] and not s["use_ssl"]:
            conn.starttls(context=ctx); conn.ehlo()
        if s["username"] and s["password"]:
            conn.login(s["username"], s["password"])
        conn.send_message(msg)
    finally:
        try:
            conn.quit()
        except Exception:
            pass


def _html(greeting, paras, link, button, footer):
    ps = "".join(f"<p>{escape(p)}</p>" for p in paras)
    return (f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:560px">'
            f"<p>{escape(greeting)}</p>{ps}"
            f'<p style="margin:24px 0"><a href="{escape(link)}" style="background:#1F6F8B;color:#fff;padding:10px 18px;'
            f'border-radius:4px;text-decoration:none">{escape(button)}</a></p>'
            f'<p style="color:#666;font-size:12px">If the button does not work, copy this address into your browser:<br>{escape(link)}</p>'
            f'<p style="color:#666;font-size:12px">{escape(footer)}</p></div>')


RESET_PATH = "/password/reset/"          # the web app's route for links (web/views_auth.py)


def link_minutes(purpose):
    """How long a link works: PASSWORD_RESET_MINUTES (default 60) for a reset, ACCOUNT_LINK_HOURS (default 72) for a new account."""
    return number("ACCOUNT_LINK_HOURS", 72) * 60 if purpose == "welcome" else number("PASSWORD_RESET_MINUTES", 60)


def send_password_link(store, username, base, purpose="reset", by="", ip=""):
    """E-mails a single-use link to choose a password. base = the app's address, e.g. https://stock.example.co.ke
    (with the sub-folder if the app is installed in one). Returns the address it was sent to. Raises ValueError when
    the user has no e-mail address, and any SMTP error as it is."""
    u = store.users.get(username)
    if not u:
        raise ValueError(f"no user '{username}'")
    if not u.get("email"):
        raise ValueError(f"{username} has no e-mail address – add one under Users first")
    minutes = link_minutes(purpose)
    token = store.users.create_token(u["username"], purpose, minutes, ip)
    link = base.rstrip("/") + RESET_PATH + token
    subject, text, html = (welcome_email(u, link, minutes, by) if purpose == "welcome" else reset_email(u, link, minutes))
    send(u["email"], subject, text, html)
    return u["email"]


def reset_email(user, link, minutes):
    """(subject, text, html) for a forgotten password."""
    name = user.get("first_name") or user.get("full_name") or user["username"]
    hrs = f"{minutes // 60} hour(s)" if minutes >= 60 and minutes % 60 == 0 else f"{minutes} minutes"
    paras = [f"Someone (hopefully you) asked to reset the password of your {APP_NAME} account '{user['username']}'.",
             f"To choose a new password, open the link below. It works once and expires in {hrs}.",
             "Steps: 1) open the link; 2) type your new password twice (8 or more characters); 3) click 'Save the new password'; "
             "4) log in with your user name and the new password."]
    footer = ("If you did not ask for this, ignore this e-mail – your password stays as it is. "
              "Never share the link: anyone who has it can set your password until it expires.")
    text = f"Hello {name},\n\n" + "\n\n".join(paras) + f"\n\n{link}\n\n{footer}\n\n– {APP_NAME}\n"
    return f"{APP_NAME}: reset your password", text, _html(f"Hello {name},", paras, link, "Choose a new password", footer)


def welcome_email(user, link, minutes, by=""):
    """(subject, text, html) for a new account: the user sets their own first password."""
    name = user.get("first_name") or user.get("full_name") or user["username"]
    hrs = f"{minutes // 60} hour(s)" if minutes >= 60 and minutes % 60 == 0 else f"{minutes} minutes"
    paras = [f"An account has been created for you in {APP_NAME}" + (f" by {by}" if by else "") +
             f". Your user name is '{user['username']}' (role: {user.get('role', '')}).",
             f"Open the link below to choose your password. It works once and expires in {hrs}.",
             "After that, log in with your user name (or this e-mail address) and your new password."]
    footer = "If you were not expecting this, tell your administrator. Never share the link."
    text = f"Hello {name},\n\n" + "\n\n".join(paras) + f"\n\n{link}\n\n{footer}\n\n– {APP_NAME}\n"
    return f"{APP_NAME}: your new account", text, _html(f"Hello {name},", paras, link, "Choose my password", footer)
