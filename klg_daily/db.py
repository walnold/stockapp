"""Database connection: MariaDB / MySQL when DATABASE_URL is set, otherwise SQLite (data/stock.db).

    DATABASE_URL=mysql://USER:PASSWORD@localhost:3306/DBNAME          (mariadb://… works the same)
    DATABASE_URL=mysql://USER:PASSWORD@localhost/DBNAME?unix_socket=/var/lib/mysql/mysql.sock
    DATABASE_URL=sqlite:////home/USER/stock_data/stock.db               (or leave it empty: STOCK_DATA_DIR/stock.db)
Special characters in the password (@ : / # ? %) must be URL-encoded, e.g. p@ss -> p%40ss.

The app's SQL is written for SQLite ('?' placeholders, TEXT / REAL / INTEGER columns). On MariaDB / MySQL every
statement is translated on the way out:
  ?  -> %s  (a literal % -> %%)                    INSERT OR IGNORE -> INSERT IGNORE
  TEXT -> LONGTEXT, or VARCHAR(191) for key columns and columns with a DEFAULT;  REAL -> DOUBLE;  INTEGER -> BIGINT
  tables without a primary key get a `rowid` auto-increment key (SQLite has one built in); SELECT * leaves it out
  column names that are reserved words in MySQL (change, over, row, rows, lines) are quoted with back-ticks
Tables are created utf8mb4 with a binary collation, so text compares exactly as in SQLite (case-sensitive)."""
import functools, os, re, sqlite3
from decimal import Decimal
from urllib.parse import urlparse, unquote, parse_qs
import pandas as pd
from .settings import DATA, HERE

MYSQL_SCHEMES = ("mysql", "mariadb", "mysql+pymysql", "mariadb+pymysql")


def default_url():
    """DATABASE_URL, or the SQLite file STOCK_DATA_DIR/stock.db when it is not set."""
    return (os.environ.get("DATABASE_URL") or "").strip() or os.path.join(DATA, "stock.db")


def _scheme(url):
    return url.split("://", 1)[0].lower() if "://" in url else ""


def is_mysql(url):
    return _scheme(url) in MYSQL_SCHEMES


def sqlite_path(url):
    """File path of a SQLite URL (sqlite:///relative/to/app.db, sqlite:////absolute.db) or of a plain path."""
    if _scheme(url) == "sqlite":
        p = url.split("://", 1)[1]
        p = p[1:] if p.startswith("/") else p                     # sqlite:///x -> x ; sqlite:////home/x -> /home/x
        return p if os.path.isabs(p) else os.path.join(HERE, p)
    if "://" in url:
        raise ValueError(f"DATABASE_URL: unknown database type '{_scheme(url)}' – use mysql://, mariadb:// or sqlite:///")
    return url


def describe(url=None):
    """The database for messages and logs, without the password."""
    url = url or default_url()
    if is_mysql(url):
        u = urlparse(url)
        return f"{_scheme(url).split('+')[0]}://{unquote(u.username or '')}@{u.hostname or 'localhost'}:{u.port or 3306}/{u.path.lstrip('/')}"
    return f"sqlite: {sqlite_path(url)}"


def _mysql_params(url):
    u = urlparse(url)
    q = {k: v[-1] for k, v in parse_qs(u.query).items()}
    db = unquote(u.path.lstrip("/"))
    if not db:
        raise ValueError("DATABASE_URL: the database name is missing, e.g. mysql://user:password@localhost:3306/DBNAME")
    p = dict(host=u.hostname or "localhost", port=u.port or 3306, user=unquote(u.username or ""), password=unquote(u.password or ""),
             database=db, charset=q.get("charset", "utf8mb4"), connect_timeout=int(q.get("connect_timeout", 10)))
    if q.get("unix_socket"):
        p["unix_socket"] = q["unix_socket"]
    if q.get("ssl_ca"):
        p["ssl"] = {"ca": q["ssl_ca"]}
    return p


def connect(url=None):
    url = url or default_url()
    if is_mysql(url):
        try:
            import pymysql
            from pymysql.constants import CLIENT
        except ImportError:
            raise RuntimeError("DATABASE_URL points to MariaDB / MySQL but the PyMySQL package is not installed: pip install PyMySQL")
        # FOUND_ROWS: UPDATE … returns the rows matched (as SQLite does), not only the rows whose values changed
        raw = pymysql.connect(**_mysql_params(url), autocommit=False, client_flag=CLIENT.FOUND_ROWS)
        with raw.cursor() as c:
            # READ COMMITTED: a connection always sees what other app processes committed (SQLite behaves the same way)
            c.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
            c.execute("SET SESSION sql_mode = TRIM(BOTH ',' FROM REPLACE(REPLACE(@@sql_mode, 'ONLY_FULL_GROUP_BY', ''), ',,', ','))")
        return Connection(raw, "mysql", url)
    path = sqlite_path(url)
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    return Connection(sqlite3.connect(path, timeout=30), "sqlite", url)


# ------------------------------------------------------------------ SQLite -> MySQL translation
RESERVED = ("change", "over", "row", "rows", "lines")
_RESERVED = re.compile(r"(?<![`\w])(" + "|".join(RESERVED) + r")(?![`\w])")
_LITERAL = re.compile(r"('(?:[^']|'')*'|`[^`]*`)")           # string literals and quoted names are left alone
_CREATE = re.compile(r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?(\w+)\s*\((.*)\)\s*$", re.I | re.S)
_ADD_COL = re.compile(r"^\s*ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s+(.*)$", re.I | re.S)
TABLE_OPTIONS = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"


def _outside_literals(sql, fn):
    parts = _LITERAL.split(sql)
    return "".join(p if i % 2 else fn(p) for i, p in enumerate(parts))


def _split_top(body):
    """'a TEXT, b TEXT, PRIMARY KEY (a, b)' -> ['a TEXT', 'b TEXT', 'PRIMARY KEY (a, b)']"""
    out, depth, cur = [], 0, ""
    for ch in body:
        if ch == "," and depth == 0:
            out.append(cur); cur = ""; continue
        depth += ch == "("; depth -= ch == ")"
        cur += ch
    return [x.strip() for x in out + [cur] if x.strip()]


def _column(defn, key=False):
    m = re.match(r"`?(\w+)`?\s+(\w+)(.*)$", defn.strip(), re.S)
    if not m:
        return defn
    name, typ, rest = m.groups()
    t = typ.upper()
    if t == "TEXT":
        t = "VARCHAR(191)" if key or re.search(r"\b(PRIMARY\s+KEY|DEFAULT)\b", rest, re.I) else "LONGTEXT"
    elif t == "INTEGER":
        t = "BIGINT"
    elif t == "REAL":
        t = "DOUBLE"
    return f"`{name}` {t}" + re.sub(r"\bAUTOINCREMENT\b", "AUTO_INCREMENT", rest, flags=re.I)


def _create_table(m):
    ine, name, body = m.groups()
    items = _split_top(body)
    keys = set()
    for it in items:
        k = re.match(r"PRIMARY\s+KEY\s*\((.*)\)", it, re.I)
        if k:
            keys |= {c.strip(" `") for c in k.group(1).split(",")}
    cols = []
    for it in items:
        if re.match(r"(PRIMARY\s+KEY|UNIQUE|FOREIGN\s+KEY|CHECK|CONSTRAINT)\b", it, re.I):
            cols.append(re.sub(r"\(([^)]*)\)", lambda x: "(" + ", ".join(f"`{c.strip(' `')}`" for c in x.group(1).split(",")) + ")", it, count=1))
        else:
            cols.append(_column(it, key=it.split()[0].strip("`") in keys))
    if not keys and not any(re.search(r"\bPRIMARY\s+KEY\b", c, re.I) for c in cols):
        cols.append("`rowid` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY")
    return f"CREATE TABLE {ine or ''}`{name}` (" + ", ".join(cols) + ")" + TABLE_OPTIONS


def _dml(part):
    part = part.replace("?", "%s")
    part = re.sub(r"\bINSERT\s+OR\s+IGNORE\b", "INSERT IGNORE", part, flags=re.I)
    part = re.sub(r"\bINSERT\s+OR\s+REPLACE\b", "REPLACE", part, flags=re.I)
    return _RESERVED.sub(r"`\1`", part)


@functools.lru_cache(maxsize=2048)
def to_mysql(sql):
    sql = sql.replace("%", "%%")                      # PyMySQL formats the statement with %: a literal % must be doubled
    m = _CREATE.match(sql)
    if m:
        return _create_table(m)
    m = _ADD_COL.match(sql)
    if m:
        return f"ALTER TABLE `{m.group(1)}` ADD COLUMN " + _column(m.group(2))
    return _outside_literals(sql, _dml)


# ------------------------------------------------------------------ connection
def _value(v):
    if isinstance(v, Decimal):                        # SUM() of whole numbers: int, as SQLite returns it
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    return v


class _Cursor:
    """A PyMySQL cursor that hands back values the way sqlite3 does (no Decimal, no bytes)."""
    def __init__(self, cur):
        self._c = cur

    def fetchone(self):
        r = self._c.fetchone()
        return None if r is None else tuple(_value(v) for v in r)

    def fetchall(self):
        return [tuple(_value(v) for v in r) for r in self._c.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._c.rowcount

    @property
    def lastrowid(self):
        return self._c.lastrowid

    @property
    def description(self):
        return self._c.description


class Connection:
    """sqlite3-style connection (execute / executemany / executescript / commit) for SQLite and MariaDB / MySQL,
    plus columns() instead of PRAGMA table_info and read_sql() instead of pandas.read_sql."""
    def __init__(self, raw, dialect, url):
        self.raw, self.dialect, self.url = raw, dialect, url

    @property
    def mysql(self):
        return self.dialect == "mysql"

    def execute(self, sql, params=()):
        if not self.mysql:
            return self.raw.execute(sql, params)
        c = self.raw.cursor()
        c.execute(to_mysql(sql), tuple(params))
        return _Cursor(c)

    def executemany(self, sql, seq):
        if not self.mysql:
            return self.raw.executemany(sql, seq)
        rows = [tuple(p) for p in seq]
        c = self.raw.cursor()
        if rows:
            c.executemany(to_mysql(sql), rows)
        return _Cursor(c)

    def executescript(self, script):
        if not self.mysql:
            return self.raw.executescript(script)
        for stmt in script.split(";"):
            if stmt.strip():
                self.execute(stmt)
        self.commit()

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        try:
            self.raw.close()
        except Exception:
            pass

    def tables(self):
        if self.mysql:
            with self.raw.cursor() as c:
                c.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()")
                return [_value(r[0]) for r in c.fetchall()]
        return [r[0] for r in self.raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]

    def columns(self, table):
        if self.mysql:
            with self.raw.cursor() as c:
                c.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
                          "ORDER BY ORDINAL_POSITION", (table,))
                return [_value(r[0]) for r in c.fetchall() if _value(r[0]) != "rowid"]
        return [r[1] for r in self.raw.execute(f"PRAGMA table_info({table})")]

    def add_column(self, table, definition):
        """ALTER TABLE … ADD COLUMN when the column is missing (older databases). Safe when two app processes start together."""
        name = definition.split()[0].strip("`")
        if name in self.columns(table):
            return False
        try:
            self.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
            self.commit()
        except Exception:
            self.rollback()
            if name not in self.columns(table):
                raise
        return True

    def read_sql(self, sql, params=()):
        if not self.mysql:
            return pd.read_sql(sql, self.raw, params=tuple(params))
        c = self.raw.cursor()
        c.execute(to_mysql(sql), tuple(params))
        cols = [d[0] for d in c.description or []]
        df = pd.DataFrame.from_records([tuple(_value(v) for v in r) for r in c.fetchall()], columns=cols, coerce_float=True)
        return df.drop(columns=["rowid"]) if "rowid" in df.columns else df
