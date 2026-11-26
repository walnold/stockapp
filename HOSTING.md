# Hosting the stock app on shared hosting (cPanel)

The app is a Flask (WSGI) app. It runs on any cPanel host that has **Setup Python App** (Phusion Passenger, also on
LiteSpeed / CloudLinux hosts). You need Python 3.10 or newer, about 1 GB of memory for the app, and ideally
**Terminal / SSH** access. If your host has no "Setup Python App", ask them for it, or use a small VPS
(`gunicorn wsgi:app`).

After every step below you can run `python manage.py check` in the Terminal: it lists what works and what is missing.

## 1. Subdomain and HTTPS
- cPanel → **Domains** → create a subdomain, e.g. `stock.yourcompany.co.ke`.
- cPanel → **SSL/TLS Status** → run AutoSSL so the subdomain has a certificate.
- A sub-folder such as `yourcompany.co.ke/stock` also works (see *Sub-folder install* below); a subdomain is simpler.

## 2. Upload the app (outside public_html)
- cPanel → **File Manager** → in your home folder (e.g. `/home/USER/`, **not** inside `public_html`) create `stock_app`.
- Upload the app zip into `stock_app` and **Extract**. You should see `passenger_wsgi.py`, `manage.py`, `web/`, `klg_daily/` …

## 3. Create the data folder (also outside public_html)
- Create `/home/USER/stock_data`.
- Upload `masters.xlsx` into it (required).
- Upload the folders `ocr` and `scans` too if you have them. (`stock.db` only if you stay with SQLite – step 4.)

## 4. The database: MariaDB / MySQL (recommended) or SQLite
**MariaDB / MySQL** – better when several people work at the same time, and included in cPanel backups:
1. cPanel → **MySQL Databases** → *Create New Database*, e.g. `stock` (cPanel names it `USER_stock`).
2. Same page → *Add New User*, e.g. `stock` with a long password (cPanel names it `USER_stock`).
3. *Add User To Database* → tick **ALL PRIVILEGES** (the app creates its own tables).
4. In `.env` (step 7):
   ```
   DATABASE_URL=mysql://USER_stock:PASSWORD@localhost:3306/USER_stock
   ```
   If the password has `@ : / # ? %` in it, write them as `%40 %3A %2F %23 %3F %25`. If the host allows only the
   socket: `mysql://USER_stock:PASSWORD@localhost/USER_stock?unix_socket=/var/lib/mysql/mysql.sock`.

The tables are created by themselves at the first start (or with `python manage.py init-db`).
**Moving your existing data from the PC:** upload your `stock.db` to `/home/USER/stock_data/stock.db`, then in the Terminal
(step 6) run `python manage.py copy-sqlite` – it copies every table (counts, MC, POS, notes, users, audit log, history)
into MariaDB / MySQL and prints the row counts. Keep the `stock.db` file as a backup.

**SQLite** – leave `DATABASE_URL` empty: the whole database is one file, `STOCK_DATA_DIR/stock.db`, created at the first
start. Fine for a handful of people. To keep your data, upload your `stock.db` into `stock_data` before the first start.

## 5. Create the Python app
cPanel → **Setup Python App** → **Create Application**:

| Field | Value |
|---|---|
| Python version | 3.11 or 3.12 (the newest offered) |
| Application root | `stock_app` |
| Application URL | the subdomain from step 1 |
| Application startup file | `passenger_wsgi.py` |
| Application Entry point | `application` |

Click **Create**. At the top of the page cPanel shows a command like
`source /home/USER/virtualenv/stock_app/3.11/bin/activate && cd /home/USER/stock_app` – copy it.

## 6. Install the packages
cPanel → **Terminal** (or SSH): paste the command from step 5, then
```
pip install -r requirements-server.txt
```
(Without a terminal: on the Setup Python App page enter `requirements-server.txt` under "Configuration files" and click
**Run Pip Install**.) Every package is pure Python or has ready-made Linux wheels – nothing is compiled. If `pypdfium2`
fails on a very old server, delete its line from `requirements-server.txt` and install again: scan reading then uses
`pypdf` (see below).

## 7. Settings (.env)
In `stock_app`, copy `.env.example` to `.env` – every setting is explained in it. The ones you need:
```
DATABASE_URL=mysql://USER_stock:PASSWORD@localhost:3306/USER_stock
STOCK_DATA_DIR=/home/USER/stock_data
STOCK_REPORTS_DIR=/home/USER/stock_data/reports
STOCK_HTTPS=1
STOCK_BASE_URL=https://stock.yourcompany.co.ke
FLASK_SECRET_KEY=<long random text: python -c "import secrets; print(secrets.token_hex(32))">
ANTHROPIC_API_KEY=...
CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name>
```
Set the file's permissions to **600** (File Manager → Permissions). The same values can instead be entered as
"Environment variables" on the Setup Python App page (those win over `.env`). Set `STOCK_BEHIND_PROXY=1` only if the site
sits behind Cloudflare or another proxy.

## 8. E-mail for password resets
1. cPanel → **Email Accounts** → create e.g. `stock@yourcompany.co.ke`.
2. Click **Connect Devices** next to it: it shows the outgoing server and ports. Put them in `.env`:
   ```
   MAIL_SERVER=mail.yourcompany.co.ke
   MAIL_PORT=465
   MAIL_USE_SSL=1
   MAIL_USERNAME=stock@yourcompany.co.ke
   MAIL_PASSWORD=<the mailbox password>
   MAIL_FROM=stock@yourcompany.co.ke
   ```
   (Port 587: `MAIL_USE_SSL=0`, `MAIL_USE_TLS=1`.) Send from an address of your own domain – most hosts refuse others.
3. Test: `python manage.py mail-test you@yourcompany.co.ke`. If it lands in spam, turn on cPanel → **Email
   Deliverability** (SPF / DKIM) for the domain.

`STOCK_BASE_URL` must be the address users open – the links in the e-mails point there. Without e-mail settings the app
still works: "Forgot password?" becomes a request that the administrators see on the Users page.

## 9. Start and create the first user
Setup Python App → **Restart**. Then either open `https://stock.yourcompany.co.ke` – with an empty database it asks for
the administrator – or create it in the Terminal:
```
python manage.py user add denick --first Denick --second Garo --payroll P0001 --email denick@yourcompany.co.ke --role admin
```
More users: the **Users** page, or `python manage.py user add … --role controller --restaurant KLG --bars "Main,Garden"`
(`--invite` e-mails them a link to choose their own password). With copied data everyone logs in as before.

## 10. After installing
- **Force HTTPS**: cPanel → Domains → turn on "Force HTTPS Redirect" for the subdomain.
- **Cron jobs** (cPanel → Cron Jobs), using the python of the app's virtualenv:
  ```
  15 3 * * *  cd /home/USER/stock_app && /home/USER/virtualenv/stock_app/3.11/bin/python manage.py scans upload-pending
  30 3 * * 0  cd /home/USER/stock_app && /home/USER/virtualenv/stock_app/3.11/bin/python manage.py cleanup --days 7
  ```
  The first retries Cloudinary uploads that failed; the second removes old temporary upload files.
- **Monitoring**: `https://stock.yourcompany.co.ke/healthz` answers `{"status": "ok"}` when the app and the database work
  (no login needed, no data shown) – point an uptime monitor at it.
- **Backups**: cPanel backups include the MariaDB / MySQL database and `/home/USER/stock_data`. Also download a database
  backup regularly (cPanel → Backup → *Download a MySQL Database Backup*, or the `stock.db` file with SQLite).
- **Errors**: Passenger writes them to `stock_app/stderr.log`; `STOCK_LOG_FILE=/home/USER/stock_data/app.log` keeps a copy.
- **Updates**: upload and extract the new zip over `stock_app` (the data folder and the database are separate and never
  touched), run `pip install -r requirements-server.txt` if the notes say so, then **Restart**. Tables are upgraded
  automatically.

## Reading scans with AI on shared hosting
Reading a count sheet takes 20–40 seconds a page. Shared hosting gets in the way in four places; the app works around each:

| Problem on shared hosting | What the app does |
|---|---|
| Requests are cut off after 60–300 s (LiteSpeed / Apache / proxy time-out) | The progress page reads the sheet in **steps**, one short request each: *prepare page n* (render + straighten, saved to disk), then *read page n* (one AI call, limited by `STOCK_OCR_TIMEOUT`, default 90 s). No request comes near the limit. |
| Passenger stops idle app processes and freezes background threads | Nothing runs in the background: every step's result is saved in `stock_data/work/jobs/` before the next step starts, and any app process can do the next step. If the page is closed or the app restarts, **Upload → Continue reading** carries on from the last page done. |
| The connection drops or the proxy answers 502 / 504 | The page simply asks again; a lock stops two steps of the same scan running at once. A page the AI cannot read after 3 tries is skipped and flagged for the reviewer to type in; a wrong API key stops at once with a clear message. |
| `pypdfium2` cannot be installed, or memory is tight | Pages are rendered one at a time (`STOCK_OCR_DPI`, default 170). Without `pypdfium2`, each PDF page is cut out with `pypdf` (pure Python) and sent to the AI as a PDF; the review shows the pages as PDF. |

Also:
- **Outgoing connections**: the server must reach `api.anthropic.com` on port 443 (and Cloudinary). Test with
  `python manage.py check --ai`. If the host requires a proxy, set `HTTPS_PROXY=http://proxy:port` in `.env`.
- **Typed-in keys**: a key typed into the Upload page is kept in the job file (private data folder, permissions 600) only
  until that reading ends; the key from `.env` is never written anywhere.
- **Cloudinary uploads** run inside the request on shared hosting (`STOCK_BACKGROUND_THREADS=0`, set by
  `passenger_wsgi.py`), limited by `CLOUDINARY_TIMEOUT`. A failed upload is kept and retried from *Count scans* or by the
  cron job above.
- **"Enter the counts by hand"** needs no AI at all and always works.

## Sub-folder install (`yourcompany.co.ke/stock`)
Set the Application URL in Setup Python App to the sub-folder. Passenger passes the sub-folder to the app, and every link,
redirect, static file and e-mail link follows it. Set `STOCK_BASE_URL=https://yourcompany.co.ke/stock`. Only if another
server in front strips the sub-folder, also set `STOCK_URL_PREFIX=/stock`.

## Things to know
- **Upload size**: the app accepts up to `STOCK_MAX_UPLOAD_MB` (80); a host-wide limit may be lower. Count scans are usually 1–4 MB.
- **Users at once**: with MariaDB / MySQL, dozens of users are fine; SQLite suits a handful.
- **On a PC** nothing changes: `run_web.bat` starts the same app at http://localhost:8501 (SQLite by default).
