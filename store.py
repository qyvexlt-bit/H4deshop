"""
Bendra botui ir svetainei duomenų bazė (Neon Postgres).

.env faile:  DATABASE_URL=postgresql://...neon.tech/...?sslmode=require
Jei DATABASE_URL nėra, naudojamas vietinis failas shared.db (tik bandymams).
"""
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

BASE = Path(__file__).resolve().parent


def load_env():
    env = BASE / ".env"
    if env.exists():
        for row in env.read_text(encoding="utf-8-sig").splitlines():
            if "=" in row and not row.lstrip().startswith("#"):
                key, value = row.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env()

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS admins(user_id BIGINT PRIMARY KEY, name TEXT, added BIGINT)""",
    """CREATE TABLE IF NOT EXISTS users(user_id BIGINT PRIMARY KEY, name TEXT,
        credits NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (credits >= 0))""",
    """CREATE TABLE IF NOT EXISTS products(key TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '', price_eur NUMERIC(10,2) NOT NULL DEFAULT 0,
        price_usd NUMERIC(10,2) NOT NULL DEFAULT 0, price_gbp NUMERIC(10,2) NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, percent INTEGER NOT NULL,
        max_uses INTEGER NOT NULL DEFAULT 0, uses INTEGER NOT NULL DEFAULT 0, expires BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id BIGINT NOT NULL, items TEXT NOT NULL,
        keys TEXT NOT NULL, subtotal NUMERIC(12,2) NOT NULL, code TEXT, percent INTEGER NOT NULL DEFAULT 0,
        total NUMERIC(12,2) NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created BIGINT NOT NULL,
        paid BIGINT, paid_by BIGINT)""",
    """CREATE TABLE IF NOT EXISTS credit_log(user_id BIGINT NOT NULL, amount NUMERIC(12,2) NOT NULL,
        reason TEXT, by_user BIGINT, created BIGINT NOT NULL)""",
]


class StoreError(Exception):
    """Klaida, kurią galima parodyti žmogui."""

    def __init__(self, message, en=None):
        super().__init__(message)
        self.en = en or message  # botas klientams rašo angliškai


def cents(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Store:
    def __init__(self, url=None):
        self.url = url or os.getenv("DATABASE_URL") or str(BASE / "shared.db")
        self.postgres = self.url.startswith(("postgres://", "postgresql://"))
        self.lock = threading.RLock()
        self.conn = None
        with self.tx() as run:
            for statement in SCHEMA:
                run(statement)
        for user_id in os.getenv("ADMIN_IDS", "").replace(" ", "").split(","):
            if user_id.isdigit():
                self.add_admin(int(user_id), "owner (.env)")

    # ── prisijungimas ──
    def _connect(self):
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row
            # prepare_threshold=None: kad veiktų per Neon "pooled" adresą
            return psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                                   prepare_threshold=None, connect_timeout=15)
        conn = sqlite3.connect(self.url, check_same_thread=False, isolation_level=None, timeout=15)
        conn.row_factory = lambda c, r: {d[0]: r[n] for n, d in enumerate(c.description)}
        return conn

    def _alive(self):
        """Neon uždaro neaktyvius prisijungimus, todėl prieš darbą patikrinam."""
        if self.conn is not None and self.postgres:
            try:
                self.conn.execute("SELECT 1")
            except Exception:
                self.conn = None
        if self.conn is None:
            self.conn = self._connect()
        return self.conn

    @contextmanager
    def tx(self):
        """Viena transakcija: arba įvyksta viskas, arba niekas."""
        with self.lock:
            conn = self._alive()

            def run(sql, *args):
                if self.postgres:
                    return conn.execute(sql.replace("?", "%s"), args)
                return conn.execute(sql, [float(a) if isinstance(a, Decimal) else a for a in args])

            if self.postgres:
                with conn.transaction():
                    yield run
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield run
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def one(self, sql, *args):
        with self.tx() as run:
            return run(sql, *args).fetchone()

    def all(self, sql, *args):
        with self.tx() as run:
            return run(sql, *args).fetchall()

    def do(self, sql, *args):
        with self.tx() as run:
            return run(sql, *args).rowcount

    # ── adminai ──
    def is_admin(self, user_id):
        return bool(self.one("SELECT 1 AS x FROM admins WHERE user_id=?", user_id))

    def add_admin(self, user_id, name=""):
        self.do("INSERT INTO admins VALUES(?,?,?) ON CONFLICT(user_id) DO NOTHING",
                user_id, name[:100], int(time.time()))

    def remove_admin(self, user_id):
        with self.tx() as run:
            if run("SELECT COUNT(*) AS c FROM admins").fetchone()["c"] <= 1:
                raise StoreError("Negalima ištrinti paskutinio admino.")
            run("DELETE FROM admins WHERE user_id=?", user_id)

    def admins(self):
        return self.all("SELECT * FROM admins ORDER BY added")

    # ── vartotojai ir kreditai ──
    def touch_user(self, user_id, name):
        self.do("INSERT INTO users(user_id,name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
                user_id, name[:100])

    def credits(self, user_id):
        r = self.one("SELECT credits FROM users WHERE user_id=?", user_id)
        return cents(r["credits"]) if r else cents(0)

    def add_credits(self, user_id, amount, by_user, reason=""):
        """amount gali būti neigiamas (nurašymas). Likutis niekada nebūna mažesnis už 0."""
        amount = cents(amount)
        with self.tx() as run:
            run("INSERT INTO users(user_id,name) VALUES(?,?) ON CONFLICT(user_id) DO NOTHING",
                user_id, str(user_id))
            if not run("UPDATE users SET credits=ROUND(credits+?,2) WHERE user_id=? AND credits+?>=0",
                       amount, user_id, amount).rowcount:
                raise StoreError("Kreditų likutis negali būti neigiamas.")
            run("INSERT INTO credit_log VALUES(?,?,?,?,?)", user_id, amount, reason[:200], by_user,
                int(time.time()))

    def users(self):
        return self.all("SELECT * FROM users ORDER BY credits DESC, name LIMIT 200")

    # ── prekės ──
    def seed_product(self, key, name, category, description="", price_eur=0):
        self.do("INSERT INTO products(key,name,category,description,price_eur) VALUES(?,?,?,?,?) "
                "ON CONFLICT(key) DO NOTHING", key, name, category, description, cents(price_eur))

    def products(self, only_active=False):
        where = " WHERE active=1" if only_active else ""
        return self.all(f"SELECT * FROM products{where} ORDER BY category, name")

    def save_product(self, key, name, category, description, eur, usd, gbp, active=1):
        self.do("INSERT INTO products VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                "name=excluded.name, category=excluded.category, description=excluded.description, "
                "price_eur=excluded.price_eur, price_usd=excluded.price_usd, price_gbp=excluded.price_gbp, "
                "active=excluded.active",
                key, name[:80], category[:40], description[:500], cents(eur), cents(usd), cents(gbp), int(active))

    def set_prices(self, key, eur, usd, gbp):
        self.do("UPDATE products SET price_eur=?, price_usd=?, price_gbp=? WHERE key=?",
                cents(eur), cents(usd), cents(gbp), key)

    def delete_product(self, key):
        self.do("DELETE FROM products WHERE key=?", key)

    # ── nuolaidos ──
    VALID = "(max_uses=0 OR uses<max_uses) AND (expires=0 OR expires>?)"

    def find_code(self, code):
        return self.one(f"SELECT * FROM codes WHERE code=? AND {self.VALID}", code, int(time.time()))

    def use_code(self, code):
        """Rezervuoja vieną panaudojimą. Grąžina procentus arba None."""
        with self.tx() as run:
            if not run(f"UPDATE codes SET uses=uses+1 WHERE code=? AND {self.VALID}",
                       code, int(time.time())).rowcount:
                return None
            return run("SELECT percent FROM codes WHERE code=?", code).fetchone()["percent"]

    def release_code(self, code):
        self.do("UPDATE codes SET uses=uses-1 WHERE code=? AND uses>0", code)

    def create_code(self, code, percent, max_uses=0, days=0):
        expires = int(time.time()) + days * 86400 if days else 0
        self.do("INSERT INTO codes VALUES(?,?,?,0,?) ON CONFLICT(code) DO UPDATE SET percent=excluded.percent, "
                "max_uses=excluded.max_uses, uses=0, expires=excluded.expires", code, percent, max_uses, expires)

    def delete_code(self, code):
        self.do("DELETE FROM codes WHERE code=?", code)

    def codes(self):
        return self.all("SELECT * FROM codes ORDER BY code LIMIT 200")

    # ── užsakymai ──
    def create_order(self, user_id, keys, code=None):
        """Kainos skaičiuojamos TIK iš duomenų bazės, ne iš naršyklės. 1 kreditas = 1 EUR."""
        catalog = {p["key"]: p for p in self.products(only_active=True)}
        keys = [k for k in keys if k in catalog]
        if not keys:
            raise StoreError("Krepšelis tuščias.")
        subtotal = sum((cents(catalog[k]["price_eur"]) for k in keys), cents(0))
        percent = 0
        if code:
            found = self.find_code(code)
            if not found:
                raise StoreError("Nuolaidos kodas nebegalioja.")
            percent = found["percent"]
        total = cents(subtotal * (100 - percent) / 100)
        items = "\n".join(f"{catalog[k]['name']} · {cents(catalog[k]['price_eur'])}" for k in keys)
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        order_id = "H4-" + "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(2))
        self.do("INSERT INTO orders(id,user_id,items,keys,subtotal,code,percent,total,created) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                order_id, user_id, items, ",".join(keys), subtotal, code, percent, total, int(time.time()))
        return order_id

    def order(self, order_id):
        return self.one("SELECT * FROM orders WHERE id=?", order_id.strip().upper())

    def orders(self, user_id=None):
        if user_id:
            return self.all("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 50", user_id)
        return self.all("SELECT * FROM orders ORDER BY created DESC LIMIT 100")

    def cancel_order(self, order_id, user_id=None):
        sql, args = "UPDATE orders SET status='cancelled' WHERE id=? AND status='pending'", [order_id]
        if user_id:
            sql += " AND user_id=?"
            args.append(user_id)
        return bool(self.do(sql, *args))

    def pay_order(self, order_id, by_user):
        """Nurašo kreditus. Du kartus to paties užsakymo apmokėti neįmanoma."""
        order_id = order_id.strip().upper()
        with self.tx() as run:
            if not run("UPDATE orders SET status='paid', paid=?, paid_by=? WHERE id=? AND status='pending'",
                       int(time.time()), by_user, order_id).rowcount:
                raise StoreError("Užsakymas nerastas arba jau apmokėtas / atšauktas.",
                                 "This order was not found, or is already paid or cancelled.")
            order = run("SELECT * FROM orders WHERE id=?", order_id).fetchone()
            total = cents(order["total"])
            if order["code"] and not run(f"UPDATE codes SET uses=uses+1 WHERE code=? AND {self.VALID}",
                                         order["code"], int(time.time())).rowcount:
                raise StoreError("Nuolaidos kodas nebegalioja. Atšauk užsakymą ir sukurk naują.",
                                 "The discount code is no longer valid. Cancel the order and create a new one.")
            if total:
                if not run("UPDATE users SET credits=ROUND(credits-?,2) WHERE user_id=? AND credits>=?",
                           total, order["user_id"], total).rowcount:
                    raise StoreError("Nepakanka kreditų.", "Not enough credits.")
                run("INSERT INTO credit_log VALUES(?,?,?,?,?)", order["user_id"], -total,
                    f"order {order_id}", by_user, int(time.time()))
            return order
