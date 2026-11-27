# &nbsp;Bar stock control – web app

A Flask web app for the daily bar stock check of any number of restaurants or units and their bars and kitchens.
**On a PC:** start it with **run\_web.bat** (or `python run_web.py`); it opens [http\://localhost:8501](http://localhost:8501).
**On shared hosting (cPanel):** see **HOSTING.md** – `passenger_wsgi.py` is the entry point. Other WSGI servers: `wsgi:app`.

Settings and keys live in **.env** (copy `.env.example`; every setting is explained there): the database (`DATABASE_URL` for
MariaDB / MySQL, otherwise SQLite `data/stock.db`), e-mail for password reset links (`MAIL_*`), `ANTHROPIC_API_KEY`,
`CLOUDINARY_URL`, `STOCK_HOST`, `STOCK_PORT`. `python manage.py check` shows what works.

Pages: Upload · Count scans · Unit summary · Summary · Day variance · Article history · Notes · Trend · Issues · Data checks · Shifts · Items & recipes (incl. food recipes, menu costing, recipe PDF import) · Audit log · Users · Units & outlets · Unit profile · Roles. Command line: `python -m klg_daily …` (loading files, reports); server tasks (users, database, e-mail test) are in `python manage.py`. See UPDATE\_README.txt for what is new.

The examples below use a restaurant with code `ABC` and the bars *Main Bar* and *Pool Bar* (bar keys `ABC-Main Bar`,
`ABC-Pool Bar`), and the user `jsmith`. Use your own codes, bar keys and user names – `python manage.py user list` shows them.

---

# Daily bar stock – workflow and app

One tool for the daily stock check of each bar. Every day you load three files; the tool keeps the whole month, works out expected stock and the variance for each day, writes observations, lets you add your own notes, and produces an Excel report.

```
Expected stock (end of day) = opening count + MC movements to date − POS usage to date
Variance (cumulative)       = physical count − expected stock
Day variance                = change in the variance since the previous counted day
```

POS usage includes cocktail ingredients (from the recipes) and staff drinks. Quantities are in MC units (spirits in tots, beer and minerals in bottles, wine in bottles, draught in MC glasses/litres); summaries are in bottle equivalents (25 tots \= one 750ml bottle, 23 for 700ml, 33 for 1L).

## MC movements – checking that every line is used

**Month to date view.** *Day variance* opens on **Month to date**: opening \+ MC in − MC out − MC usage − POS sold \= expected, with every MC document listed beside the article. *This day only* shows just the day's movements (Expected is always month to date). The Excel report has the same table as **Article summary (MTD)**, plus **MC lines used** (every MC line in the figures). *Article history* lists the MC documents for the chosen article.

**MC file check.** Each MC upload is checked line by line. Nothing is dropped silently. These problems are corrected or reported:

- **dates with day and month swapped.** Excel on a month-first PC can turn 03-10-2026 into 10 March. The document number (e.g. TM**2610**\-… \= October 2026\) shows the real month, so the date is corrected.
- blank dates (taken from the line above in the same document) and blank article numbers (matched by name).
- movement types spelled differently (e.g. "Transfer From"). Unknown types are kept but listed as **NOT used**.
- TRTO or usage lines with a positive quantity (taken as stock leaving).
- articles that are not in ArticleMaster.

The results show after **Load**, under *Data checks → MC file check*, and on the **MC file check** sheet of the report.

**Checking one article from the command line** (reads the file without loading it):

```
python -m klg_daily mccheck --user jsmith --bar "ABC-Main Bar" --mc main_bar_mtd.xlsm --find "<article name>"
```

This lists every line in the file for that article, what was corrected and what is already loaded for the bar.

## Forgotten password (in the app)

**With e-mail set up (`MAIL_SERVER` in .env) and an e-mail address on the user:**

1. On the login screen, open **Forgot password?**, enter your user name or e-mail address and press **E-mail me a reset link**.
2. The e-mail explains the steps and holds a link that works **once** and expires after `PASSWORD_RESET_MINUTES` (60).
3. Open the link, type the new password twice, **Save the new password**, then log in. Older links stop working as soon as the password changes.

The login screen shows the same message whether or not the account exists, and sends at most one e-mail every two minutes per user.

**Without e-mail (or for a user with no e-mail address)** the request goes to the administrators: admins see a badge in the sidebar; under **Users → Password reset** they press **Give temporary password** (shown once – give it to the user in person or by phone) or, when e-mail works, **E-mail a reset link**. The user must choose their own password at the next login. Restaurant admins handle their own restaurant's users; the main admin handles everyone. Requests, links sent, resets and changes are in the audit log. If there is no other admin, use the terminal (below).

## Possible explanations

On the **Summary** page every variance of 1 bottle equivalent or more is tested against known sources and given a likely cause, a confidence, the evidence and what to check: MC receipt not at the bar · receipt posted before / after the goods arrived · moved between bars (the opposite variance at another bar of the same restaurant) · stock left without a sale or transfer · blank line on today's or the previous count · counting error (reverses on the next count) · count far from expected (misread / shifted line) · whole bottles · matches an MC document · cocktail recipe · POS item not mapped · keg not read · short against sales (over-pouring, unrung sales). They are pointers on where to look, not conclusions. They are also in the Excel report (sheet *Possible explanations*).

## Ask about this report (read only)

Also on the **Summary** page: type a question such as *What were the biggest shortages today?*, *Why is this gin short?*, *Show this beer for the week* or *Which MC documents moved this article?*. With an Anthropic API key (`ANTHROPIC_API_KEY`, the same as for the scan reading) Claude answers by looking up the figures; it can only read – there is no way for it to change, upload or delete anything. Without a key a simple built-in reader answers the common questions. Questions are recorded in the audit log. The model can be set with `STOCK_AI_MODEL`.

## Users from the terminal (new users, forgotten passwords, new admins)

Users are added only by an admin (Users page) or on the server's terminal – there is no self sign-up. Each user has a
user name, **first name, second name, payroll number, e-mail** and a **role**. In the app folder (on cPanel: Terminal,
after the `source …/activate` command from Setup Python App) – no login needed:

```
python manage.py user list                                      (users, restaurants and bars)
python manage.py user add admin1 --first Alex --second Mwangi --payroll P0001 --email admin1@yourcompany.co.ke --role admin
                                                                (new MAIN admin – all restaurants)
python manage.py user add abcadmin --first Grace --second Otieno --role admin --restaurant ABC     (RESTAURANT admin)
python manage.py user add jsmith --first Jane --second Smith --payroll P0123 --email jsmith@yourcompany.co.ke --role controller --restaurant ABC --bars "ABC-Main Bar,ABC-Pool Bar" [--invite]
python manage.py user edit jsmith --payroll P0124 --email jane.smith@yourcompany.co.ke [--role viewer] [--inactive]
python manage.py user reset jsmith                              (type a new password; reactivates the user)
python manage.py user reset-link jsmith                         (e-mail a reset link; needs STOCK_BASE_URL)
```

`--invite` e-mails the new user a link (valid `ACCOUNT_LINK_HOURS`, 72) to choose their own password instead of typing
one. Typed passwords are asked twice and not shown. Every action is written to the audit log as user `terminal`.
The older `python reset_password.py list | reset | admin | user …` commands still work. Anyone who can run these already
controls the server, which is why the app folder and the data folder must be reachable only by the stock team.

## Restaurants, bars and who can see what

The app holds any number of **restaurants** (or units), each with its own **bars**. Pick the restaurant and bar in the sidebar; you only see the ones you are allowed to.

What a user sees and may do depends on their **role** (next section). Head-office (TCS) roles see every unit; unit roles see
their own unit – every outlet of it, or only the outlets assigned to them. The *Audit log*, *Users*, *Roles* and *Units & outlets*
pages appear only for roles that have that permission.

**Unit profile** (sidebar): name, registered name, address, town, phone, e-mail, unit manager, KRA PIN / VAT number, opening
hours, a description and the unit's **logo** (PNG, JPG, WEBP or GIF up to 2 MB; it is re-drawn as a PNG of at most 600 px and
shown at the top of every page of that unit). Everyone in the unit can read it; the unit's admin and head office change it.
Every change is in the audit log.

* *Restaurants & bars* page: the main admin adds a restaurant with its bars in one step (e.g. code `ABC`, name `ABC Restaurant`, bars `Main Bar, Pool Bar`); restaurant admins add bars to their own restaurant. Each bar has a type – *Standard*, *Event* (outside catering: no opening stock, works only when there are events) or *Warehouse* (opening stock and MC movements, no POS sales). A bar can be closed (hidden) and reopened – its data is kept.
* *Users* page: create a user, choose role, restaurant and bars; change details, role, bars, status or password later.
* Each restaurant uses `data/masters.xlsx` unless it has its own `data/masters_<CODE>.xlsx` (own articles, POS map, recipes) – e.g. `data/masters_ABC.xlsx`.
* A new database starts with one sample restaurant (code `KLG`, bars *Main*, *Garden*, *Outside Catering*), kept so that databases from the first version open unchanged. A new unit closes those bars on the *Restaurants & bars* page and adds its own restaurant.
* Command line: `bars` (your bars), `addrestaurant --code ABC --name "ABC Restaurant" --bars "Main Bar,Pool Bar"`, `addbar --restaurant ABC --name "Terrace"`, `adduser ... --restaurant ABC --bars "ABC-Main Bar"`, `assign --new-user jsmith --bars "ABC-Pool Bar"`. Bars are addressed as `<CODE>-<bar name>`, e.g. `--bar "ABC-Pool Bar"`.

## Users, roles and the audit trail

**First run:** the app asks you to create the administrator (user name, first and second name, payroll number, e-mail, password of 8+ characters) – or create it on the server with `python manage.py user add … --role admin`. After that everyone logs in with their own account (user name or e-mail address). Passwords are stored only as salted hashes; reset links only as hashes of the link.

**Roles** (page *Roles*). A role is a set of permissions and where it applies:

| Permission | Allows |
| :---- | :---- |
| view | reports of the outlets the user can see |
| note | notes on days and articles |
| upload | counts, MC movements, POS reports, count scans |
| clear | clear or re-load a day |
| masters | articles, recipes, menu, POS map; recipe import; excluding MC documents |
| shifts | allocating shifts; staff and departments |
| audit | the audit log and change history |
| users | adding and changing users |
| unit | unit profile and logo, outlets; other people's notes |
| roles | roles and what they may do |
| units | adding new units (head office only) |

Built-in roles (all can be changed on the *Roles* page, except that the system administrator always has everything):

| Role | Belongs to | Outlets | Permissions |
| :---- | :---- | :---- | :---- |
| System administrator (TCS) | head office | every unit | all |
| TCS board member | head office | every unit | view, note, audit |
| TCS cost controller | head office | every unit | view, note, upload, clear, masters, audit |
| Unit admin | one unit | all of it | view, note, upload, clear, masters, shifts, audit, users, unit, roles |
| Unit manager | one unit | all of it | view, note, shifts, audit |
| Cost control | one unit | all of it | view, note, upload, clear, masters |
| Stock controller | one unit | assigned | view, note, upload, clear, masters |
| Bar attendant | one unit | assigned | view, note |
| Viewer | one unit | assigned | view |

* **Head office** (system administrator) adds roles (name, head office or unit, every outlet or assigned outlets, permissions)
  and changes what each role may do. A role still given to users cannot be deleted.
* **Per unit**: the *Roles* page also sets what each unit role may do **in one unit** (e.g. bar attendants who upload their own
  counts at RCH only). A unit's admin can do this for their unit, but cannot give a permission they do not have themselves;
  *Back to the default* removes the unit's own setting. Head-office roles are the same in every unit.
* **Users**: head office gives any role; a unit's admin only unit roles whose permissions they hold themselves, only in their
  unit, and cannot change a user whose role can do more than theirs. Every role change is in the audit log.
* Users from before roles existed keep their access: an admin of a restaurant became that unit's **Unit admin**, the admin
  without a restaurant the **System administrator**, controllers and viewers stay as they were.
* Terminal: `python manage.py roles` lists the roles; `python manage.py user add … --role unit_manager --restaurant RCH`.

**Audit log**: every login and failed login, upload, **re-upload**, clear, new-month opening, note added / edited / deleted, report downloaded, user created or changed and denied action – with the user, date and time, bar, trading day, file name, the file's SHA-256 fingerprint (proves which exact file was used), lines loaded and lines replaced. Filter by user, bar and date, and download it as CSV.

**History** (on the *Audit log* page): nothing is deleted without a copy. When a count, POS report or MC lines are replaced or cleared, or a note is edited or deleted, the previous data is saved with who did it and when, and can be displayed again.

Users see their details and change their own password under **My account** (sidebar). On the command line every command needs `--user`; the password is asked for (or read from the `STOCK_PASSWORD` environment variable).

Protect the data: the database (MariaDB / MySQL, or `data/stock.db`) holds the data and the audit trail – keep it where only the stock team can reach it, and back it up.

## Count sheets: the second column (CANS / BOTTLES)

Beers are often written in the second column of the sheet (headed TOTS/CANS or BOTTLES). By default the reader counts a second-column figure as the **printed article** (e.g. a lager written 1+8 \= 9 bottles of that lager), for bars that do not stock canned beer. If the main column of the same line also has a figure, the second-column figure is **not added**: it is flagged for you to check, because it is usually the same handwriting read twice. If a sheet really lists cans, choose "cans" under the review table. Each line is then counted on the can article whose name matches exactly (e.g. *&lt;Lager&gt;* -> *&lt;Lager&gt; Can 500ml*); the reader does not guess from the first word.

**Fixing counts already saved:** *Upload → Re-read saved scans with the current rules* re-calculates every kept scan of the bar and lists what would change. Press the button to replace the stored counts. The old counts stay in the history and the change is in the audit log. From the command line: `python -m klg_daily ocrfix --user jsmith --bar "ABC-Main Bar" [--date 2026-10-02] [--save]`

## Reading handwritten count sheets (OCR)

In **Upload → Count sheet from a scan**, upload the scanned PDF (or phone photos) of the count sheet:

1. **Read the sheet with AI** – each page is read by Claude (Anthropic API). Every printed line with handwriting is transcribed *as written* (e.g. `6x5+3+12`, `25+1`, `(4)` for an open bottle); crossed-out figures are left out and noted; a column whose header is changed to **CANS** in pen is read as cans and posted to the can articles.
2. The app **calculates** each line, matches the printed name to the MC article (masters → CountNames) and converts units (wine glasses ÷ 5 etc.).
3. **Review** – the lines are shown next to the page images; lines that need a look are highlighted (low confidence, crossed-out figures, unreadable working, names not matched). Correct the *working*, add missed lines, then **Save as the Daily / Opening / Spot count**. You can also download the dataset as Excel.
4. The audit log records who read and saved it, the file fingerprint, how many lines the reviewer corrected and how many were flagged; the dataset (lines as first read, as saved, and calculated) is kept in `data/ocr/`.

**API key:** set `ANTHROPIC_API_KEY` in .env (or paste the key into the box on the screen; it is kept only until that reading ends).

**On a web server** the sheet is read in small steps (prepare page *n*, read page *n*), one request each, driven by the progress page – so the host's request time limit and process restarts do not lose the work. If the page is closed, *Upload → Continue reading* carries on from the last page done. A page the AI cannot read after three tries is flagged for you to type in. If the server cannot install `pypdfium2`, PDF pages are sent to the AI as PDF instead of images (`pypdf`). See HOSTING.md → *Reading scans with AI on shared hosting*. The model can be changed with `STOCK_OCR_MODEL`. Without a key, **Enter the counts by hand** opens the same form with every printed line – type the working as written and the app does the sums and mapping.

Handwriting reading is not perfect – always check the highlighted lines against the page before saving.

Command line: `python -m klg_daily ocr --user jsmith --bar "ABC-Main Bar" --date 2026-10-06 --scan sheet.pdf` writes the dataset to `reports/` for review (`--save` also saves it as the count).

## Tracking across months

* Each month is calculated from its own opening stock. If no opening count has been loaded for a month, the app uses the **last closing count of the previous month automatically** (shown on the Summary as "carried forward automatically"), so tracking continues without a break. Saving it explicitly (*Start a new month*) records it in the audit log.
* **Trend** page: choose a period of any length – variance per month with a running total, the day-by-day variance across the whole period, each article's variance month by month, and one article's expected vs counted stock over the period. Command line: `python -m klg_daily trend --user jsmith --bar "ABC-Main Bar" --from 2026-10-01 --date 2026-12-31`.

## Starting the app

On a PC: double-click `run_web.bat` (or `python run_web.py`); it opens http://localhost:8501. On a server: see HOSTING.md.

## Install (once, on a PC)

1. Install Python 3.10+ (python.org, tick "Add to PATH").
2. In this folder: `pip install -r requirements.txt`

## Daily routine (about 10 minutes per bar)

| Step | File | Notes |
| :---- | :---- | :---- |
| 1 | **Stock count** of the trading day (close) | The sample count sheet in `templates/` (type the Qty column), *or* the bar's own daily stock-take template (.xls with sheets 1st…31st – the right day's sheet is read automatically, column C.Stock), *or* any sheet with Article and Qty columns. |
| 2 | **MC movement export – month to date** | The "Data" sheet export as it comes from MC, for that bar's cost centre. Re-loading replaces the dates in the file; changed, removed and back-dated lines are logged. |
| 3 | **POS sales report – month to date, end of day** | Symphony report as at the close of the trading day. The tool works out each day's sales from the difference with the previous day's report. |

Then read the **Summary** and **Observations**, follow up, and write **Notes**.

### With the app (recommended)

1. **Sidebar** – choose the restaurant, the bar and the trading day.
2. **Upload** – choose the three files, the count type (Daily; Opening on the 1st; Spot for a check count), press **Load**.
3. **Summary** – day and month-to-date variance, by overgroup, by day, and the automatic observations. Download the Excel report.
4. **Day variance** – every article for the day, largest shortages first.
5. **Article history** – one article day by day (expected vs count) with its notes.
6. **Notes** – write what was found (whole bar or one article). Notes are kept and appear in the report.
7. **Data checks** – MC lines changed/back-dated between uploads; POS items without a map or recipe.

### From the command line

```
python -m klg_daily opening --user jsmith --bar "ABC-Main Bar" --date 2026-10-01 --count opening.xlsx
python -m klg_daily daily   --user jsmith --bar "ABC-Main Bar" --date 2026-10-06 --mc mc_mtd.xlsm --pos pos_6th_eod.xlsx --count count_6th.xlsx
python -m klg_daily note    --user jsmith --bar "ABC-Main Bar" --date 2026-10-06 --article 2150013 --text "Delivery arrived on the 6th"
python -m klg_daily report  --user jsmith --bar "ABC-Main Bar" --date 2026-10-06
```

Reports are written to `reports/<bar>_<date>.xlsx`.

## Re-uploading or clearing a day

* The **Upload** page first shows what is already loaded for the selected bar and day (count, POS, MC lines, notes).
* Uploading the same kind of document again for that day **replaces** it: the old lines are deleted and the new ones saved, and the message says how many lines were replaced. The upload log records it.
  - Count: replaces that day's count of the same type (Daily, Spot or Opening).
  - POS: replaces that day's sales report. Because each day's sales \= that day's report − the previous day's report, the next day's sales are recalculated automatically as well.
  - MC: the month-to-date export replaces every MC line for the dates it covers; changed, removed and back-dated lines are logged.
* **Clear something for this day** removes a count, the POS report, the MC lines dated that day, or the notes, without uploading a replacement (tick the confirmation box first). Command line: `python -m klg_daily clear --user jsmith --bar "ABC-Main Bar" --date 2026-10-05 --what "Count – Daily"`.
* `python -m klg_daily status --user jsmith --bar "ABC-Main Bar" --date 2026-10-05` lists what is loaded for a day.

## Starting a new month

1. **Opening stock** \= the closing count of the last day of the previous month. In *Upload → Start a new month*, press **"Use the &lt;date&gt; closing count as the 1st opening"**, or upload a separate opening count with type **Opening**
   (command line: `python -m klg_daily newmonth --user jsmith --bar "ABC-Main Bar" --date 2026-11-01`).
2. **MC**: from the 1st, upload the new month's month-to-date export. Each month is calculated on its own dates, so last month's lines are not affected.
3. **POS**: the first report of the month (as at the end of the 1st) is the 1st's sales; from then on each day's sales are the difference between consecutive reports of the same month.
4. Everything stays in the same database; pick any earlier date to see that month again.

## Month-to-date sales reports

* Upload the Symphony report **as at the close of the trading day**, month to date, and choose *Month to date*. The app works out the day's sales by subtracting the previous day's report.
* If only a **single day's** report is available, choose *This day only*; the app uses it as that day's sales and keeps the month-to-date total running.
* Checks on upload:
  - total sales lower than the previous day's report → it is probably a single-day report or the wrong date;
  - items whose month-to-date quantity went down → voids, or a report for a shorter period;
  - total higher than a later day's report → the date is probably wrong;
  - a gap of one or more days → those days' sales are booked on the day of this report;
  - the first report of the month on a date after the 1st → all sales since the 1st are booked on that day.
* Re-uploading a day's report replaces it, and the following day's sales are recalculated automatically.
* **Which Simphony reports**: the daily sales report, **Menu Engineering** and **Sales Mix**, exported to Excel (.xlsx / .xls) or CSV.
  These exports start with a title block (Business Dates, Locations, Revenue Centers, Menu Items …) and a chart or summary block
  (the Star / Puzzle / Plow Horse / Dog quadrants, a Major Group list), with notes and chart labels below or beside the table.
  The real data starts at the first row with both a **Name** and a **Quantity Sold** heading (row 302 in the RCH Menu Engineering
  export); only Name, Quantity Sold and Sales Net VAT are read under it. Major groups (Food, Spirits …) and family groups
  (Main Courses, Staff Meals …) are told from items by the report's bold print; in a file without it (CSV, .xls), by the report's
  order – a family's items add up to the family's total – and by the group names in POSConfig. The POS number in brackets
  ("600g Pork Ribs (11090005)") is dropped. Families with "Staff" in their name are staff sales; "IT Test" lines are left out.
* The report checks itself: its **Business Dates** must end on the trading day it is loaded for (and start on the 1st for a
  month-to-date report, or be one day for *This day only*); the **Revenue Centers** it covers are shown when it is loaded at a kitchen.
* **Kitchens and revenue centres.** All food sold at a POS revenue centre comes out of one kitchen's stock. Usually one kitchen
  supplies the whole unit (restaurant, bars, Bolt, Glovo, outside catering, staff meals): load the report of **all revenue centres**
  at the *Kitchen* outlet – it reads the Food groups. A bar reads only its drinks groups; when its report also holds food, the
  upload says which kitchen the food belongs to.
* **Outside catering always has its own kitchen.** It is an outlet of type **Event Kitchen** (e.g. *Outside Catering Kitchen*): it
  reads the Food groups like a kitchen and, like outside catering, starts each month with no opening stock and only works on event
  days. Adding an outside-catering outlet to a unit that runs a kitchen adds its kitchen too; *Units & outlets* offers a button for
  outside catering that has none yet. Without any setting, the outside-catering revenue centre (a name with *catering*, *outside* or
  *event*) is supplied by the Event Kitchen and every other revenue centre by the main kitchen; on *Units & outlets → Kitchens and
  the revenue centres they supply* a kitchen's revenue centres can be set by hand instead (names as on the Simphony report, e.g.
  *RCH - Hub Restaurant, RCH - Bolt, RCH - Glovo, RCH - Staff*). The main kitchen loads the food report **without** outside
  catering; the catering kitchen loads the outside-catering report. The upload warns when a
  report includes another kitchen's revenue centre (its food would come out of both kitchens' stock), when one of the kitchen's
  revenue centres is missing, and when a unit with several kitchens has not set them; a revenue centre given to two kitchens is
  warned when saving.
* **POS names → recipes.** POS names rarely equal recipe names. *Items & recipes → Not set up* lists every POS item sold this month
  that the report cannot use; **Suggest links with AI** sends them (biggest sellers first, `STOCK_LINK_BATCH` at a time) with the
  unit's recipes and articles, and the AI suggests the recipe (saved as a recipe alias) or the article and quantity per item
  (saved in the POS map). Tick the right ones and save; nothing changes before that. RCH's POS names from the November Menu
  Engineering report are already linked (114 aliases).

## Automatic observations

Headline; largest shortages and overs; **receipt not at bar** (MC received but the count did not move); **stock fell with no sales**; **recurring** (same direction on consecutive counts); **swing** (over one day, short the next – recount); **sold beyond record** (sales without stock on record – receipt missing or posted late); **not counted** (stock expected but no count); unmapped POS items.

Blank lines on a count are read as zero only for articles the bar counts (counted at opening or on any day of the month). Articles never counted (e.g. kegs without readings) are reported as *not counted*, not as a loss.

## Menus, food and recipes per unit

Each unit (restaurant) can have its **own menu, recipes, prices and costs**. A unit without its own file uses the shared
`data/masters.xlsx`, and a change made there applies to every unit without its own file. On *Items & recipes* an admin presses
**Give &lt;unit&gt; its own master data**: the shared file is copied to `data/masters_<CODE>.xlsx`, and from then on that unit's
articles, menu, recipes, selling prices and unit costs are kept apart from the other units.

**Kitchens.** Add an outlet of type **Kitchen** (*Restaurants & bars*). A kitchen works like a bar (opening stock, MC movements,
counts), but its POS report is read for the **food** over-groups (POSConfig → *Kitchen over groups*, or the *Other over groups*
such as Food when that column is missing). Each dish sold takes its ingredients out of stock through its recipe. Staff meals with a
recipe do the same.

**Food recipes** and **Cocktail recipes** (*Items & recipes*, two tabs; Food recipes also holds the processed articles). One recipe per POS item, of three types:

| Type | What it is |
| :---- | :---- |
| **Food** | a dish on the menu |
| **Cocktail** | a drink made from several articles |
| **PA** (processed article) | something made in-house and used in other recipes, e.g. *Tomato Sauce (PA)*. It has a batch yield ("one batch makes 2 kg") |

Each ingredient line gives the quantity **as written on the recipe** (the prepared, net weight). The stock taken out for one item sold is:

```
net         = qty × conversion            (blank conversion: from the units – 300 g → 0.3 Kilogram, 60 ml → 2.4 tots)
yield       = (1 − prep loss) × (1 − cooking loss)
issued      = net ÷ yield ÷ portions
```

* **Losses.** Shrinkage, cleaning, trimming and deboning. Set a default on the article (*Articles*: Prep loss %, Cooking loss %),
  and override it on a recipe line when one dish trims differently. Seafood with a 60 % loss: 300 g shrimp in the recipe
  = 300 ÷ 0.4 = **750 g** from the store. Beef on the bone, 30 % deboning and 25 % cooking: 200 g = 200 ÷ (0.7 × 0.75) = 381 g.
* **Portions.** A recipe written for 4 portions is divided by 4 for each item sold.
* **Processed articles (PA).** An ingredient named like *Tomato Sauce (PA)*, with no MC article, uses the PA's own recipe. 100 g of a
  sauce whose batch makes 2 kg takes 1/20 of every ingredient of the batch. A PA can use other PAs. If the PA is itself an MC article
  (e.g. made by a central kitchen and transferred), choose that article on the line instead.
* **Standard recipes (SR).** A line marked *(SR)*, such as *Chips (SR)*, *Ugali (SR)* or *Rice (SR)*, with no MC article, uses the
  recipe of that name, even when it is a dish sold on its own. Used by the **portion** (1 Portion of *Chips Accompaniment*, which makes
  4 portions = ¼ of its ingredients) or by **weight** when the recipe says what one batch makes (0.2 kg of *Kachumbari*, batch 11 kg).
* A line with no MC article (e.g. a garnish nobody issues) is kept but **not deducted**, and is listed under *Menu costing*.

**Menu costing.** For each item: cost of one portion (ingredients as issued × the article's **Unit cost** per MC unit), menu price,
price excl. VAT and levy (÷ 1.18), cost % and gross profit. Each recipe page shows the same for every line. A PA shows the cost of one batch.

**Reading recipes from a PDF or Excel file** (*Items & recipes → Import recipes*). Upload the recipe cards (food, cocktails, PA)
as a PDF, an Excel workbook (.xlsx, .xlsm, .xls) or a CSV file. A workbook is read one sheet (or part of a long sheet,
`STOCK_RECIPE_ROWS` rows) per step; the sheet name is taken as the menu section.
* **Link the ingredients with AI** (ticked by default). After reading, every ingredient without an exact name match is sent to the AI
  together with the unit's article list (number, name, stock unit, group) and its recipes, in batches of `STOCK_LINK_BATCH`. The AI
  picks the MC article that is the same product, or the sub-recipe a "(PA)/(SR)" line is made from (e.g. *Chips - 250gms (SR)* →
  *Chips Accompaniment*), or leaves it open when nothing fits. High and medium answers are filled in and marked "AI match" on the
  review page; low ones are only shown as a suggestion. The conversion is worked out from the units (30 ml → 0.03 Liter).
  Check every highlighted line before saving.
* **Read with AI.** Typed or scanned PDFs. Claude reads each recipe: name, type, category, portions or batch yield, price, and every
  ingredient with its quantity and unit as written, (PA) marks and any loss stated on the card. Pages are read a few at a time
  (`STOCK_RECIPE_PAGES`), so the host's request time limit is never reached. A recipe that runs over two pages is joined back up.
* **Read the PDF's text (no AI).** Typed PDFs with simple layouts only. Check everything.
* **Known layouts are read exactly, without AI**, whichever option is chosen: the MC **"Recipes Detailed"** report (bar recipes;
  quantities are worked back from COS ÷ AVE because the report rounds them to 2 decimals) and the kitchen **menu-costing workbook**
  printed to PDF (INGREDIENTS / UNIT / QUANTITY / UNIT COST / TOTAL COST, PORTION, YIELD, suggested prices, size tables).

**A whole unit from its two PDFs: `tools/build_rch_masters.py`.** RCH (Roast by Carnivore) was set up from *RCH Cocktail
Recipes.pdf* and *Roast Food Menu Costing September 2026.pdf*:

    python tools/build_rch_masters.py --cocktails "RCH Cocktail Recipes.pdf" --food "Roast_Food_Menu_Costing_September_2026.pdf" --setup-unit

It writes `masters_RCH.xlsx` into the data folder (STOCK\_DATA\_DIR) and, with `--setup-unit`, creates the unit RCH with the outlets
*Bar* and *Kitchen*. What it does:
* Cocktail ingredients with exactly the same MC name as an article in the shared list keep that MC number (44 did). Every other
  ingredient becomes a new article with a **provisional number 99000xxxx** (Note: PROVISIONAL). Open the article on
  *Items & recipes → Articles* and use **Change MC number**: the recipes, POS map, count-sheet names and counts already stored
  for the unit move to the real number.
* Food ingredients become counted kitchen articles, grouped KITCHEN – MEAT & POULTRY, FRUIT & VEGETABLES, DRY STORE, DAIRY & EGGS,
  BAKERY, FISH & SEAFOOD and KITCHEN PREPARED (PA / SR), and are added to the count sheet. Spelling variants on the sheets are joined
  (Onion Red / Onions Red, Chicken Breast (SR) / (PA)…). The costing sheets give the quantity taken from the store, so **no extra
  loss** is added.
* Batches sold by weight (BBQ wings 8.1 kg, beef ribs 31.683 kg, pork ribs 18.14 kg, platter meats) are PAs, and each size on the
  menu (4 pcs 320 g, Beef Ribs 300 gms, Mbuzi Platter 500 gms…) takes its weight from the batch. Platters add the chips, kachumbari
  and sauces per platter (twice on the 1 kg platter), as the sheet costs them.
* The menu names of the summary page (Tamutura, Plain Chips, Stir Fry noodles Beef…) are POS aliases of their recipes.
* Selling prices are the sheet's suggested prices incl. taxes. Replace them with the POS prices.
* It checks every recipe against the PDFs: the quantities priced at each card's own prices must give the card's cost (128 of 128
  agree). Running it again (`--force`) keeps the numbers already given, and backs up the old file.

**Valuing kitchen variances.** Ingredients that are never sold on their own have no selling price. The Unit summary and Variance by shift
value them at their **Unit Cost**. *Day variance* shows every kitchen variance by default, because 0.15 kg of fillet is money even
though it is less than one "bottle equivalent".

Every ingredient is then matched to an MC article by name. On the review page you correct the matches (doubtful ones are
highlighted), tick the recipes to keep and press **Save**. Nothing is written before that. Every save is backed up and recorded in the audit log.

New columns in `masters.xlsx` (added by the app the first time they are used; files without them work as before):
*ArticleMaster* – Unit Cost, Prep Loss %, Cooking Loss %. *Recipes* – Prep Loss %, Cooking Loss %, Note (the *Cocktail* column
holds any menu item). New sheet *Menu* – Menu Item, Type, Category, Selling Price, Portions, Makes (batch qty), Makes (unit), Active, Source, Note.
In the loss columns, 60, 60% and 0.6 all mean 60 %.

## Shifts – who was on duty when a variance happened

The **Shifts** page records who worked at which outlet, on which trading day and at what times.

* **Departments.** Each unit has departments (Bar and Kitchen to start with; add others such as Service). Every outlet belongs to one
  department: Kitchen outlets to Kitchen, the others to Bar, which can be changed under *Departments & shift times*.
* **Staff.** The people who work the shifts: name, payroll number, department and usual duty. They do not need an app login (one can be linked).
* **Allocating.** Only the **unit's admin** (and the main admin) allocates shifts: outlet, start and end time, one day or a range of
  days and weekdays, and the people. A shift that runs past midnight stays on the trading day it started. A person already on
  shift at an overlapping time is refused. Controllers and viewers see the rota of their own outlets only.
* **Changes are logged.** Changing a shift (person, outlet, day, times, duty), cancelling it or marking someone absent needs a
  reason. The old and new values, who changed them and when are kept in the **Change log** (downloadable as CSV) and in the audit
  log. Nothing is deleted.
* **Someone cannot make it.** Open the shift → *cannot make it*: give the reason and choose the replacement. The shift is marked
  **absent** and a new shift is allocated to the replacement (same outlet and times unless changed). The two are linked both ways,
  so the rota shows who covered for whom.
* **Attendance.** Clock-in and clock-out times can be recorded on a shift. Those hours are then used instead of the planned times.

**Linking variances to the people on shift.** *Day variance* shows who was on shift at the outlet for the days the variance covers.
*Shifts → Variance by shift* takes each counted day's variance in KES (at selling price, as on the Unit summary), which covers the
days since the outlet's previous count, and shares it among the people on shift at that outlet on those days, by hours. Staff marked
absent carry nothing; their replacement does. Counts with nobody on the rota are listed so the shifts can be filled in.
The figures show who to follow up with. They do not prove who caused a loss.

## Maintaining the master data – `data/masters.xlsx`

* **ArticleMaster** – MC articles; *Report As* adds one MC code into another (e.g. a DO NOT USE code MC still uses).
* **POSMap** – POS name → MC article and quantity per item sold (MC units). The POS sales code and the word "Kiss" are removed before matching.
* **Recipes / RecipeAliases** – cocktail ingredients per serve.
* **CountNames** – every name written on count sheets and bar templates → MC article (and conversion, e.g. wine glasses ÷ 5).
* **POSConfig** – how the Symphony report is read.
* **ExcludeDocs** – MC documents left out of the calculation (e.g. an opening transfer between two bars that would otherwise be counted twice). Their lines stay in the database and appear on the report's *Excluded MC lines* sheet.

When the app reports an unmatched count name or POS item, add it here (or under *Items & recipes*) and reload. A restaurant with its own articles uses `data/masters_<CODE>.xlsx`.

## Files

* `data/stock.db` – all loaded data and notes when SQLite is used (with `DATABASE_URL` the data is in MariaDB / MySQL instead). Back it up weekly.
* `data/masters.xlsx` (and `data/masters_<CODE>.xlsx`) – articles, POS map, recipes, count-sheet names.
* `manage.py` – server tasks (users, database check and copy, e-mail test, Cloudinary retry, clean-up). `passenger_wsgi.py` / `wsgi.py` – entry points for hosting.
* `reports/` – Excel reports. `templates/` – the sample count sheet.
