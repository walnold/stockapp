UPDATE 27 Nov 2026 (h) - Food recipes tab next to Cocktail recipes
  - Items & recipes: "Recipes & menu" is split into two tabs - Food recipes (dishes, processed articles / sub-recipes) and
    Cocktail recipes. Each lists only its own recipes, starts new items of its own type, and an item opened in the other tab
    moves to its own. Old links to tab=recipes still show all recipes.
  Files: webiews_items.py; templates items.html, recipe_import.html; README.md

UPDATE 27 Nov 2026 (g) - outside catering always has its own kitchen
  - Default split, nothing to set: the outside-catering revenue centre is supplied by the unit's Event Kitchen, every other
    revenue centre by the main Kitchen (revenue centres set by hand on Units & outlets still win).
  - Upload: the main kitchen's report including outside catering is warned (also when the unit has no Event Kitchen yet).
  - Adding an outside-catering outlet in a unit with a kitchen adds "<name> Kitchen" (Event Kitchen); Units & outlets has an
    "Add its kitchen" button for outside catering without one.
  - RCH: "Outside Catering Kitchen" (Event Kitchen) added. RCH - Kitchen now loads the Simphony food report of
    Hub Restaurant, Bolt, Glovo and Staff; Outside Catering Kitchen loads the RCH - Outside Catering report.
  Files: klg_daily\org.py, cli.py; web\views_admin.py, views_upload.py; templates bars.html, upload.html; README.md

UPDATE 26 Nov 2026 (f) - outside catering with its own kitchen
  - New outlet type "Event Kitchen": an outside-catering kitchen with its own food stock - reads the Food groups of the POS
    report and takes dishes out of stock through the recipes (like a Kitchen); no opening stock carried into the month and
    idle days are "no event" (like outside catering). Its staff are in the Kitchen department.
  - Units & outlets: the POS revenue centres each kitchen supplies. POS uploads at a kitchen are checked against them
    (another kitchen's revenue centre included = counted twice; one missing = food not taken from stock); a bar's food
    lines are pointed to the kitchen of their revenue centre.
  Files: klg_daily\org.py, engine.py, explain.py, notes.py, loaders.py, shifts.py, cli.py; web\views_admin.py,
         views_upload.py, views_items.py, views_reports.py; templates bars.html, upload.html, checks.html, summary.html; README.md
  Database: new column bars.revenue_centres (created at the first start).

UPDATE 26 Nov 2026 (e) - Simphony Menu Engineering / Sales Mix reports; one kitchen for the whole unit; POS names linked with AI
  - POS upload reads the Simphony daily sales, Menu Engineering and Sales Mix exports (.xlsx, .xls, .csv): the table is found
    wherever it starts (the row with 'Name' and 'Quantity Sold' - row 302 in the RCH export, under the title and the Star /
    Puzzle / Plow Horse / Dog block); group rows are told from items by bold print, or by the report's subtotals and POSConfig.
    POS numbers in brackets are dropped, 'Staff ...' families are staff sales, 'IT Test' lines are left out.
  - The report's Business Dates are checked against the trading day and the month-to-date / day choice.
  - The kitchen reads the Food groups of the report of all revenue centres (all food comes out of one kitchen); a bar's
    upload says how many food lines it leaves to the kitchen.
  - Items & recipes -> Not set up: "Suggest links with AI" links POS items to recipes or articles (tick and save).
  - RCH: 34 POS names of the November report linked to their recipes (e.g. 600g Pork Ribs -> Pork Ribs 600gms).
  Files: klg_daily\loaders.py, cli.py, pos_link.py (new); web\views_items.py, templates items.html, upload.html;
         tools\build_rch_masters.py; README.md
  Install: unzip over the app folder (no new packages), restart.

UPDATE 26 Nov 2026 (d) - roles and access per unit, unit profile and logo, AI recipe import from PDF or Excel
  - Roles: head-office (TCS) roles see every unit - System administrator, TCS board member, TCS cost controller; unit roles
    belong to one unit - Unit admin, Unit manager, Cost control, Stock controller, Bar attendant, Viewer. New page "Roles":
    add roles, choose what each may do (view, note, upload, clear, masters, shifts, audit, users, unit, roles, units) and
    whether it sees every outlet of the unit or only assigned ones; per unit, set what the unit roles may do there.
    Nobody can give a role or permission they do not hold. Every change in the audit log.
  - Existing users keep their access: admin of a restaurant -> Unit admin; admin without one -> System administrator.
  - Unit profile page: details (registered name, address, phone, e-mail, manager, KRA PIN, hours, description) and logo,
    shown at the top of the unit's pages. "Restaurants & bars" is now "Units & outlets".
  - Import recipes: PDF, Excel (.xlsx, .xls) or CSV. Known layouts are read exactly; anything else by AI (pages / sheets).
    New option "Link the ingredients with AI": ingredients without an exact match are linked by the AI to the unit's MC
    articles or sub-recipes, marked for checking on the review page. Importing and editing recipes now needs the
    "masters" permission.
  Database: new tables roles, unit_role_perms; new columns in restaurants (profile, logo) - created at the first start.
  Files: klg_daily\roles.py (new), auth.py, org.py, store.py, cli.py, recipe_pdf.py; manage.py; web\core.py, __init__.py,
         views_admin.py, views_items.py, views_reports.py, views_shifts.py; templates roles.html, unit_profile.html (new),
         users.html, bars.html, base.html, items.html, recipe_progress.html, checks.html, summary.html, notes.html,
         password.html; static app.js, app.css; README.md, .env.example
  Install: unzip over the app folder (no new packages; Pillow is already installed), restart the app.

UPDATE 26 Nov 2026 (c) - RCH (Roast by Carnivore): food and cocktail recipes from the PDFs
  - New unit RCH with outlets Bar and Kitchen, and its own master data masters_RCH.xlsx, built from
    "RCH Cocktail Recipes.pdf" (57 cocktails) and "Roast Food Menu Costing September 2026.pdf" (63 dishes, 8 batches)
    by tools/build_rch_masters.py. Every dish or cocktail sold on POS takes its ingredients out of the outlet's stock
    through its recipe; the daily count is checked against what should be left.
  - The PDF import reads these two layouts exactly, without AI: MC "Recipes Detailed" (quantities worked back from
    COS / AVE, because the report rounds them) and the kitchen menu-costing workbook.
  - Recipes: "(SR)" standard-recipe lines (Chips, Ugali, Rice, Creamed Spinach...) use that dish's recipe, by the
    portion or by weight.
  - Articles not yet in the MC list have provisional numbers 99000xxxx. Items & recipes -> Articles -> "Change MC number"
    moves an article to its real number in the articles, recipes, POS map, count names and stored counts.
  - Kitchen variances: ingredients with no selling price are valued at their Unit Cost (Unit summary, Variance by
    shift); Day variance shows every kitchen variance by default; explanations say "Recipe quantity" and never "Keg not
    read" for a kitchen.
  Files: klg_daily\recipe_pdf.py, recipes.py, masters_edit.py, unit.py, explain.py; web\views_items.py, views_reports.py;
         web\templates\items.html, dayvar.html; tools\build_rch_masters.py (new); README.md
  Install: unzip over the app folder (no new packages), then on the server, once:
    python tools/build_rch_masters.py --cocktails "RCH Cocktail Recipes.pdf" --food "Roast_Food_Menu_Costing_September_2026.pdf" --setup-unit
  (or copy masters_RCH.xlsx into the data folder and add unit RCH with outlets Bar and Kitchen under Restaurants & bars).

UPDATE 26 Nov 2026 (b) – shift management
  - New "Shifts" page: departments (Bar, Kitchen …) per unit, staff list, weekly rota, allocation by the unit's admin
    (one day or a range, several people at once, overlapping shifts refused, shifts past midnight stay on their
    trading day), attendance (clock-in / clock-out).
  - Every change to a shift needs a reason and is kept in the shift change log (before / after, who, when) and in
    the audit log; nothing is deleted. Someone who cannot make it is marked absent and the shift is reallocated to a
    replacement – both shifts are linked.
  - Day variance shows who was on shift for the days it covers; "Variance by shift" shares each counted day's
    variance (KES) among the people on shift by hours, per person and per count.
  - Database: new tables departments, staff, shift_types, shifts, shift_log and the column bars.department_id –
    created by themselves at the first start (SQLite and MariaDB / MySQL).
  Files: klg_daily\shifts.py (new), klg_daily\store.py; web\views_shifts.py (new), web\__init__.py, views_reports.py;
         web\templates\shifts.html, shift.html (new), dayvar.html; README.md
  Install: unzip over the app folder (no new packages).

UPDATE 26 Nov 2026 – food, menus per unit, losses, processed articles, recipes from PDF
  - Each unit can have its own menu, recipes, prices and costs: Items & recipes -> "Give <unit> its own master data"
    (admins) copies masters.xlsx to masters_<CODE>.xlsx. Units without their own file keep sharing masters.xlsx.
  - New outlet type "Kitchen" (Restaurants & bars): its POS report is read for the food over-groups, and every dish
    sold takes its ingredients out of stock through its recipe (staff meals too). Bars are read exactly as before.
  - Recipes for Food, Cocktails and Processed Articles (PA), typed in or read from a PDF:
      * quantity as written on the recipe; units converted automatically (g -> kg, ml -> l / tots, tsp, tbsp …);
      * preparation and cooking losses (shrinkage, cleaning, deboning): default per article, override per line;
        300 g shrimp at 60 % loss = 750 g issued from the store;
      * recipes for several portions are divided by the portions;
      * an ingredient "… (PA)" uses the PA's own recipe, shared out by its batch yield (PAs inside PAs work too).
  - Menu costing: cost per portion from the article's Unit Cost, menu price, cost % and gross profit, per item and per
    recipe line.
  - Import recipes (PDF): read with AI (Claude, STOCK_RECIPE_MODEL, a few pages per step) or from the PDF's text; each
    ingredient is matched to an MC article and the recipes are reviewed before anything is saved.
  - masters.xlsx: new columns ArticleMaster -> Unit Cost, Prep Loss %, Cooking Loss %; Recipes -> Prep Loss %,
    Cooking Loss %, Note; new sheet Menu. They are added the first time they are used; existing files read as before
    and the bar figures do not change (checked on every bar of the sample data).
  Files: klg_daily\recipes.py, recipe_pdf.py (new); klg_daily\masters.py, masters_edit.py, loaders.py, engine.py, org.py,
         cli.py; web\__init__.py, views_items.py; web\templates\items.html, recipe_import.html (new),
         recipe_progress.html (new); .env.example (STOCK_RECIPE_MODEL, STOCK_RECIPE_PAGES, STOCK_RECIPE_TIMEOUT), README.md
  Install: unzip over the app folder (no new packages).

UPDATE 31 Oct 2026 – Flask only, MariaDB / MySQL, password reset by e-mail, user details, scan reading on hosting
  - The app is now only the Flask web app: the old Streamlit app (app.py, run_app.py, run_app.bat) is removed – the web
    app already did everything it did. Streamlit is no longer in requirements.txt.
  - Database: DATABASE_URL=mysql://user:password@localhost:3306/dbname (MariaDB or MySQL) in .env; when it is empty the
    SQLite file data\stock.db is used as before. Tables are created and upgraded by themselves.
    python manage.py copy-sqlite copies an existing stock.db into MariaDB / MySQL.
  - Users have a first name, second name, payroll number and e-mail address (plus the role, restaurant and bars as
    before). Existing users: the full name is split into first and second name. Payroll numbers and e-mail addresses
    must be unique. Log in with the user name or the e-mail address. "My account" shows your details.
  - Users are added by an admin (Users page) or on the server: python manage.py user add … (also edit, reset, reset-link,
    list). reset_password.py still works. A new user typed in by an admin must change the temporary password at first
    login; or tick "E-mail the user a link" (manage.py: --invite) so they choose their own.
  - Forgot password: with MAIL_* settings in .env the user gets an e-mail with instructions and a single-use link
    (PASSWORD_RESET_MINUTES, default 60). Without e-mail, or for users with no address, the request goes to the admins as
    before. Admins can also e-mail a reset link from the Users page.
  - Reading scans with AI on shared hosting: the sheet is read in short steps driven by the progress page (prepare page,
    read page), so request time limits and app restarts do not lose the work; "Continue reading" resumes. Without
    pypdfium2 on the server, PDF pages are sent to the AI as PDF (pypdf). Page previews are rendered one page at a time.
  - Hosting: sub-folder installs (STOCK_URL_PREFIX, X-Forwarded-Prefix), /healthz for uptime monitors, error pages and
    logging (STOCK_LOG_FILE), STOCK_BASE_URL for e-mail links, wsgi.py for other WSGI servers, manage.py check.
    Every setting is listed and explained in .env.example. HOSTING.md is rewritten.
  - Settings are renamed from KLG_… to STOCK_… (the app is for every restaurant / unit, not only KLG), e.g.
    KLG_DATA_DIR -> STOCK_DATA_DIR, KLG_HTTPS -> STOCK_HTTPS, KLG_PASSWORD -> STOCK_PASSWORD. An existing .env with the old
    names keeps working. The default Cloudinary folder is now stock_scans (set CLOUDINARY_FOLDER=klg_stock_scans to keep
    the old one). The settings older notes below call KLG_… are the same STOCK_… settings.
  Install: unzip over the app folder, then pip install -r requirements.txt (new: PyMySQL, pypdf). Nothing else changes on
  the PC: without DATABASE_URL and MAIL_* settings the app works on data\stock.db as before.
  Files: klg_daily\db.py, settings.py, mailer.py (new); klg_daily\auth.py, store.py, org.py, ocr.py, cli.py, qa.py, scans.py,
         explain.py, __main__.py; web\__init__.py, core.py, views_auth.py, views_admin.py, views_upload.py, views_scans.py,
         web\templates\reset_password.html (new), login.html, users.html, password.html, base.html, scan_progress.html,
         scan_review.html, scans.html, upload.html; web\static\app.js; manage.py, wsgi.py (new); passenger_wsgi.py,
         run_web.py, reset_password.py, requirements*.txt, .env.example, HOSTING.md, README.md

UPDATE 28 Oct 2026 (b) – ready for shared hosting
  - passenger_wsgi.py (new): entry point for cPanel "Setup Python App" / Passenger. See HOSTING.md for the steps.
  - KLG_DATA_DIR / KLG_REPORTS_DIR in .env: the data folder can live outside the app folder.
  - KLG_HTTPS=1: login cookies only over https. KLG_BEHIND_PROXY=1: behind Cloudflare or another proxy.
  - Scan-reading progress is kept in data\work\jobs, so it works when the server runs several app processes.
  - requirements-server.txt (new): the packages for a server (no Streamlit).
  Nothing changes on the PC: without these settings the app works exactly as before.

UPDATE 28 Oct 2026 – Article history: how each article was sold
  - The "sold" column is now split, day by day and in the TOTAL row:
      spirits: tots sold | bottles sold (any size) | tots in bottles sold | in cocktails | staff | sold
      wines:   by the glass (in bottles) | bottles sold whole | in cocktails | staff | sold
      beers:   bottles sold | in cocktails | staff | sold
    The parts always add up to "sold" (the same calculation the report uses).
  - Under the table, "How it was sold this month" lists every POS item that took the article's stock: POS type, how sold,
    items sold, units per item (e.g. 25 tots per 750ml bottle, 2 tots per Gin Tonic Classic) and the total.
  Files: klg_daily\loaders.py, klg_daily\engine.py, app.py, web\views_reports.py, web\templates\article.html

UPDATE 27 Oct 2026 – Issues page, Article history total
  - New "Issues" page (web app: menu; old app: "Issues" tab). For the selected bar or all bars of the restaurant, from a
    chosen day to the trading day, worked out afresh from the uploaded data each time:
      1. Timing swings – stock moved or arrived on one day while MC carries the other date (e.g. TM2610-01721).
      2. Back-dated MC documents – dated days earlier than the documents numbered around them.
      3. Count swings with no MC document – miscounts, misread lines, items counted on another line.
      4. Excluded MC documents – left out on purpose (ExcludeDocs), checked against the opening counts.
    "How these lists are worked out" on the page explains each test. Download (Excel) gives all four lists.
  - Article history: a TOTAL row under the movements (opening, movements added up, closing expected and count,
    month-to-date variance). Check: opening + trfrom − trto − usg − sold = expected.
  Files: klg_daily\issues.py (new), klg_daily\engine.py, app.py, web\views_reports.py, web\__init__.py, web\core.py,
         web\templates\issues.html (new), web\templates\article.html, web\static\app.css, web\static\app.js
  Install: unzip over the app folder (no new packages). If you have not installed the 26 Oct web app yet, follow the
  steps below first.

UPDATE – the app is now a Flask web app (26 Oct 2026)

Everything the old app did is in the web app, plus:
  - Items & recipes: articles in MC that are not in the inventory, POS items sold that are not set up, count-sheet
    lines that match no article, and links to MC numbers that do not exist – each with a form to fix it; add or
    update articles (incl. a selling price), the POS map, count-sheet names and cocktail recipes.
  - Count scans: every scanned count sheet saved as a count is kept, uploaded to Cloudinary, and can be viewed by bar
    and date next to the count it produced (the "active" scan). A scan can also be attached to a count loaded from Excel.
This zip holds the program files only. Your data (data\stock.db, data\masters.xlsx, data\ocr), reports and
Python environment are NOT in it and are not touched.

INSTALL
1. Close the old app.
2. Back up the data folder (copy it somewhere safe).
3. Unzip this file over your app folder (the folder that contains the data folder) and let it replace files.
4. In the same Command Prompt you use for the app:
      stock_rests\Scripts\activate
      pip install -r requirements.txt
   (new packages: flask, waitress, python-dotenv, markdown, cloudinary)
5. Copy .env.example to .env and fill it in:
      ANTHROPIC_API_KEY=...            (AI reading of count sheets; "Ask about this report")
      CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name>
         (Cloudinary dashboard -> Settings -> API Keys; or fill CLOUDINARY_CLOUD_NAME / _API_KEY / _API_SECRET)
   Keep .env private: it holds the keys.
6. Start the app with run_web.bat. It opens http://localhost:8501 in the browser. Log in with your usual user name
   and password – users, data, notes and audit log are the same database.
   To let other PCs on the office network use it, set KLG_HOST=0.0.0.0 in .env; they open http://<this PC's name>:8501.

The old Streamlit app (run_app.bat) still works on the same data, but use one or the other: both use port 8501.

ITEMS & RECIPES (who can change what)
  Viewers can look; controllers and admins can change. Every change to masters.xlsx is copied first to
  data\masters_backup\ and written to the audit log. Close masters.xlsx in Excel before changing it from the app.
  Fix first: Count-sheet names -> "Vinecrafter Shiraz" -> 7350084 and "Vinecrafter Sauv Blanc" -> 7500071; then
  Upload -> "Re-read saved scans" so stored counts move to the right article.

COUNT SCANS
  data\scans\<bar>\ keeps the scan files. Cloudinary folder: klg_stock_scans/<restaurant>/<bar>/, tagged with bar,
  date and count type. If the upload fails (no internet, wrong keys) the scan is kept and "Upload to Cloudinary now"
  retries it. PDFs are stored as "raw" files (always downloadable); CLOUDINARY_PDF_TYPE=image stores them as images.
  Scans saved before this update have no kept file (only their reviewed lines in data\ocr).

MC FILES (from the previous update): an older MC export never removes lines. Load the latest month-to-date MC file
once more for each bar if you have not done so since 22 Oct.

Files: web\ (new), run_web.py, run_web.bat, .env.example (new), requirements.txt, klg_daily\store.py, klg_daily\cli.py,
       klg_daily\loaders.py, klg_daily\masters_edit.py (new), klg_daily\scans.py (new), UPDATE_README.txt
