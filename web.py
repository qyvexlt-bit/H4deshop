"""
H4DE SHOP svetainė. Paleidimas:  python web.py   (serveryje: gunicorn web:app)
Naudoja tą pačią duomenų bazę kaip botas (store.py).
"""
import os
import re
import secrets
from datetime import datetime
from functools import wraps
from urllib.parse import urlencode

import requests
from flask import Flask, abort, flash, redirect, render_template_string, request, session, url_for

from store import Store, StoreError, cents, load_env

load_env()

CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "http://localhost:5000/callback")
SHOP_NAME = "H4DE SHOP"
DISCORD = "https://discord.com/api"

if not os.getenv("SECRET_KEY") or len(os.getenv("SECRET_KEY")) < 16:
    raise SystemExit("Į .env įrašyk SECRET_KEY (bent 16 atsitiktinių simbolių).")

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=REDIRECT_URI.startswith("https://"))
store = Store()

# ───────────────────────────── DIZAINAS ───────────────────────────────
LAYOUT = """<!doctype html><html lang="lt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ shop }}</title>
<style>
:root{--bg:#0b0a12;--card:#15131f;--line:#2a2640;--text:#ece9f7;--mute:#9a94b3;--accent:#7c3aed;--ok:#22c55e;--bad:#ef4444}
*{box-sizing:border-box}body{margin:0;font:15px/1.55 system-ui,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--text)}
a{color:inherit;text-decoration:none}header{display:flex;flex-wrap:wrap;gap:18px;align-items:center;padding:14px 24px;border-bottom:1px solid var(--line)}
header b{font-size:18px;letter-spacing:.04em}header .sp{flex:1}header a:hover{color:#c4b5fd}
main{max-width:1040px;margin:0 auto;padding:28px 18px 60px}h1{font-size:30px;margin:0 0 6px}h2{margin:34px 0 12px;font-size:19px}
.mute{color:var(--mute)}.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px}
.price{font-size:22px;font-weight:700;margin:10px 0}
button,.btn{background:var(--accent);border:0;color:#fff;border-radius:9px;padding:9px 15px;font:inherit;font-weight:600;cursor:pointer;display:inline-block}
button.alt,.btn.alt{background:#27233a}button.bad{background:#7f1d1d}
input,select{background:#0f0d18;border:1px solid var(--line);color:var(--text);border-radius:9px;padding:9px 11px;font:inherit;max-width:100%}
form.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0}
.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse}td,th{padding:9px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.flash{padding:11px 14px;border-radius:10px;margin-bottom:14px;border:1px solid var(--line);background:var(--card)}
.flash.ok{border-color:var(--ok)}.flash.bad{border-color:var(--bad)}
.code{font:700 26px ui-monospace,Consolas,monospace;letter-spacing:.08em;border:1px dashed var(--accent);border-radius:10px;padding:12px;text-align:center;user-select:all}
</style></head><body>
<header><a href="{{ url_for('shop') }}"><b>{{ shop }}</b></a><a href="{{ url_for('cart') }}">🛒 Krepšelis ({{ session.get('cart', [])|length }})</a>
{% if me %}<a href="{{ url_for('my_orders') }}">Mano užsakymai</a>{% if is_admin %}<a href="{{ url_for('admin') }}">Admin</a>{% endif %}<span class="sp"></span>
<span>💳 <b>{{ balance }}</b> kr.</span><span class="mute">{{ me.name }}</span>
<form method="post" action="{{ url_for('logout') }}"><input type="hidden" name="csrf" value="{{ csrf() }}"><button class="alt">Atsijungti</button></form>
{% else %}<span class="sp"></span><a class="btn" href="{{ url_for('login') }}">Prisijungti su Discord</a>{% endif %}</header>
<main>{% for kind, message in get_flashed_messages(with_categories=true) %}<div class="flash {{ kind }}">{{ message }}</div>{% endfor %}
{{ body|safe }}</main></body></html>"""

SHOP = """<h1>{{ shop }}</h1><p class="mute">Išsirink ir apmokėk per Discord ticketą kreditais arba PayPal. 1 kreditas = 1 €.</p>
{% if not groups %}<p class="mute">Prekių dar nėra. Adminas turi nustatyti kainas.</p>{% endif %}
{% for category, items in groups.items() %}<h2>{{ category }}</h2><div class="grid">
{% for p in items %}<div class="card"><b>{{ p.name }}</b><div class="mute">{{ p.description }}</div>
<div class="price">{{ "%.2f"|format(p.price_eur|float) }} kr.</div>
<form method="post" action="{{ url_for('cart_add') }}"><input type="hidden" name="csrf" value="{{ csrf() }}">
<input type="hidden" name="key" value="{{ p.key }}"><button>Į krepšelį</button></form></div>{% endfor %}</div>{% endfor %}"""

CART = """<h1>Krepšelis</h1>{% if not items %}<p class="mute">Krepšelis tuščias.</p>{% else %}
<div class="card scroll"><table>{% for p in items %}<tr><td>{{ p.name }}</td><td>{{ "%.2f"|format(p.price_eur|float) }} kr.</td>
<td><form method="post" action="{{ url_for('cart_remove') }}"><input type="hidden" name="csrf" value="{{ csrf() }}">
<input type="hidden" name="key" value="{{ p.key }}"><button class="alt">Išimti</button></form></td></tr>{% endfor %}</table></div>
<h2>Nuolaidos kodas</h2>{% if code %}<form class="row" method="post" action="{{ url_for('cart_code') }}"><input type="hidden" name="csrf" value="{{ csrf() }}">
<span>🏷️ <b>{{ code.code }}</b> · -{{ code.percent }}%</span><button class="alt" name="remove" value="1">Nuimti</button></form>
{% else %}<form class="row" method="post" action="{{ url_for('cart_code') }}"><input type="hidden" name="csrf" value="{{ csrf() }}">
<input name="code" placeholder="Įrašyk kodą" maxlength="20" required><button>Pritaikyti</button></form>{% endif %}
<h2>Suma</h2><div class="card">{% if code %}<div class="mute"><s>{{ subtotal }} kr.</s> · -{{ code.percent }}%</div>{% endif %}
<div class="price">{{ total }} kr.</div><div class="mute">Atsiskaitymas Discord tickete: kreditais arba PayPal. Jei hostinsime mes, ten prisidės hosting mokestis.</div><br>
{% if me %}<form method="post" action="{{ url_for('checkout') }}"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Gauti atsiskaitymo ID</button></form>
{% else %}<a class="btn" href="{{ url_for('login') }}">Prisijunk, kad užsakytum</a>{% endif %}</div>{% endif %}"""

ORDER = """<h1>Užsakymas</h1>{% if o.status == 'pending' %}<p>Tavo atsiskaitymo ID:</p><div class="code">{{ o.id }}</div>
<div class="card" style="margin-top:14px">1. Discord serveryje atidaryk ticket panelę.<br>2. Pasirink <b>Pay order</b>.<br>
3. Įklijuok šį ID. Ten pasirinksi hostingą ir mokėjimą: kreditais arba PayPal.</div>{% else %}<p>{{ o.id }} · <b>{{ status[o.status] }}</b></p>{% endif %}
<h2>Ką perki</h2><div class="card">{% for row in o['items'].split('\n') %}<div>{{ row }} kr.</div>{% endfor %}
{% if o.code %}<div class="mute">Kodas {{ o.code }} · -{{ o.percent }}%</div>{% endif %}
{% if o.hosting == 'us' %}<div class="mute">Mūsų hostingas +{{ "%.2f"|format(o.hosting_fee|float) }} kr.</div>{% endif %}
{% if o.credits_paid|float %}<div class="mute">Sumokėta kreditais: {{ "%.2f"|format(o.credits_paid|float) }} kr.</div>{% endif %}<div class="price">{{ "%.2f"|format(o.total|float) }} kr.</div></div>
{% if o.status == 'pending' %}<br><form method="post" action="{{ url_for('order_cancel', order_id=o.id) }}"><input type="hidden" name="csrf" value="{{ csrf() }}"><button class="bad">Atšaukti užsakymą</button></form>{% endif %}"""

ORDERS = """<h1>Mano užsakymai</h1><div class="card scroll"><table><tr><th>ID</th><th>Data</th><th>Suma</th><th>Būsena</th></tr>
{% for o in orders %}<tr><td><a href="{{ url_for('order_page', order_id=o.id) }}"><u>{{ o.id }}</u></a></td><td>{{ o.created|date }}</td>
<td>{{ "%.2f"|format(o.total|float) }} kr.</td><td>{{ status[o.status] }}</td></tr>{% else %}<tr><td colspan="4" class="mute">Užsakymų dar nėra.</td></tr>{% endfor %}</table></div>"""

ADMIN = """<h1>Admin</h1>{% set t %}<input type="hidden" name="csrf" value="{{ csrf() }}">{% endset %}
<h2>🧾 Išrašyti atsiskaitymo ID</h2><div class="card"><form class="row" method="post" action="{{ url_for('admin_invoice') }}">{{ t|safe }}
<input name="user_id" placeholder="Kliento Discord ID" required inputmode="numeric"><input name="amount" placeholder="Suma €" size="8" required>
<input name="description" placeholder="Už ką" maxlength="200" required><button>Išrašyti ID</button></form>
<div class="mute">Klientas ID pamatys „Mano užsakymai“, o tickete jį įves per Pay order.</div></div>
<h2>💳 Kreditai</h2><div class="card"><form class="row" method="post" action="{{ url_for('admin_credits') }}">{{ t|safe }}
<input name="user_id" placeholder="Discord ID" required inputmode="numeric"><input name="amount" placeholder="Suma (gali būti -)" required>
<input name="reason" placeholder="Pastaba"><button>Pridėti</button></form><div class="scroll"><table><tr><th>Vartotojas</th><th>ID</th><th>Kreditai</th></tr>
{% for u in users %}<tr><td>{{ u.name }}</td><td class="mute">{{ u.user_id }}</td><td>{{ "%.2f"|format(u.credits|float) }}</td></tr>{% endfor %}</table></div></div>
<h2>🏷️ Nuolaidų kodai</h2><div class="card"><form class="row" method="post" action="{{ url_for('admin_code') }}">{{ t|safe }}
<input name="code" placeholder="Kodas" required><input name="percent" placeholder="%" size="4" required>
<input name="max_uses" placeholder="Limitas (0=∞)" size="12"><input name="days" placeholder="Dienų (0=∞)" size="12"><button>Sukurti</button></form>
<div class="scroll"><table>{% for c in codes %}<tr><td><b>{{ c.code }}</b></td><td>-{{ c.percent }}%</td><td>{{ c.uses }}/{{ c.max_uses or '∞' }}</td>
<td>{{ (c.expires|date) if c.expires else 'neribotai' }}</td><td><form method="post" action="{{ url_for('admin_code_delete') }}">{{ t|safe }}
<input type="hidden" name="code" value="{{ c.code }}"><button class="bad">Trinti</button></form></td></tr>{% endfor %}</table></div></div>
<h2>📦 Prekės</h2><p class="mute">Kaina EUR yra kaina kreditais. Prekės su kaina 0 svetainėje nerodomos.</p>
{% for p in products + [none] %}<div class="card" style="margin-bottom:8px"><form class="row" method="post" action="{{ url_for('admin_product') }}">{{ t|safe }}
<input name="key" value="{{ p.key if p else '' }}" placeholder="raktas (pvz. logo)" size="14" {{ 'readonly' if p }} required>
<input name="name" value="{{ p.name if p else '' }}" placeholder="Pavadinimas" required>
<input name="category" value="{{ p.category if p else '' }}" placeholder="Kategorija" size="12" required>
<input name="description" value="{{ p.description if p else '' }}" placeholder="Aprašymas">
{% for cur in ('eur','usd','gbp') %}<label class="mute">{{ cur|upper }} <input name="{{ cur }}" size="6" value="{{ '%.2f'|format(p['price_' ~ cur]|float) if p else '0' }}"></label>{% endfor %}
<label><input type="checkbox" name="active" value="1" {{ 'checked' if not p or p.active }}> rodoma</label>
<button>{{ 'Išsaugoti' if p else 'Sukurti prekę' }}</button></form></div>{% endfor %}
<h2>👑 Adminai</h2><div class="card"><form class="row" method="post" action="{{ url_for('admin_add') }}">{{ t|safe }}
<input name="user_id" placeholder="Discord ID" required inputmode="numeric"><input name="name" placeholder="Vardas"><button>Pridėti adminą</button></form>
<table>{% for a in admins %}<tr><td>{{ a.name }}</td><td class="mute">{{ a.user_id }}</td><td><form method="post" action="{{ url_for('admin_remove') }}">{{ t|safe }}
<input type="hidden" name="user_id" value="{{ a.user_id }}"><button class="bad">Pašalinti</button></form></td></tr>{% endfor %}</table></div>
<h2>🧾 Užsakymai</h2><div class="card scroll"><table>{% for o in orders %}<tr><td>{{ o.id }}</td><td class="mute">{{ o.user_id }}</td>
<td>{{ "%.2f"|format(o.total|float) }} kr.</td><td>{{ status[o.status] }}</td><td>{{ o.created|date }}</td></tr>{% endfor %}</table></div>"""

STATUS = {"pending": "Laukia apmokėjimo", "paid": "Apmokėta", "cancelled": "Atšaukta"}


# ───────────────────────────── PAGALBINĖS ─────────────────────────────
@app.template_filter("date")
def date_filter(stamp):
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not sent or not secrets.compare_digest(sent.encode(), session.get("csrf", "").encode()):
            abort(400, "Sesija pasibaigė, perkrauk puslapį.")


@app.after_request
def headers(response):
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def me():
    return session.get("user")


def page(template, **data):
    user = me()
    common = dict(shop=SHOP_NAME, me=user, csrf=csrf, status=STATUS,
                  is_admin=bool(user) and store.is_admin(user["id"]),
                  balance=store.credits(user["id"]) if user else 0)
    body = render_template_string(template, **common, **data)
    return render_template_string(LAYOUT, body=body, **common)


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not me():
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not me() or not store.is_admin(me()["id"]):  # tikrinama kiekvieną kartą duomenų bazėje
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


# ───────────────────────────── DISCORD LOGIN ──────────────────────────
@app.get("/login")
def login():
    if not CLIENT_ID or not CLIENT_SECRET:
        flash("Discord login nesukonfigūruotas (DISCORD_CLIENT_ID / SECRET).", "bad")
        return redirect(url_for("shop"))
    session["state"] = secrets.token_urlsafe(24)
    return redirect(f"{DISCORD}/oauth2/authorize?" + urlencode({
        "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI, "response_type": "code",
        "scope": "identify", "state": session["state"]}))


@app.get("/callback")
def callback():
    state = session.pop("state", None)
    if not state or request.args.get("state") != state or not request.args.get("code"):
        flash("Prisijungimas atšauktas arba pasibaigė, bandyk dar kartą.", "bad")
        return redirect(url_for("shop"))
    try:
        token = requests.post(f"{DISCORD}/oauth2/token", timeout=15, auth=(CLIENT_ID, CLIENT_SECRET), data={
            "grant_type": "authorization_code", "code": request.args["code"], "redirect_uri": REDIRECT_URI})
        token.raise_for_status()
        info = requests.get(f"{DISCORD}/users/@me", timeout=15,
                            headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        info.raise_for_status()
        data = info.json()
    except (requests.RequestException, KeyError, ValueError):
        flash("Nepavyko prisijungti per Discord.", "bad")
        return redirect(url_for("shop"))
    cart = session.get("cart", [])
    session.clear()
    session["cart"] = cart
    session["user"] = {"id": int(data["id"]), "name": data.get("global_name") or data["username"]}
    store.touch_user(session["user"]["id"], session["user"]["name"])
    return redirect(url_for("shop"))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("shop"))


# ───────────────────────────── PARDUOTUVĖ ─────────────────────────────
def catalog():
    # hosting, custom (kaina tariama) ir prekės be kainos svetainėje neparduodami
    return {p["key"]: p for p in store.products(only_active=True)
            if p["key"] != "hosting" and not p["key"].endswith("_custom") and cents(p["price_eur"]) > 0}


@app.get("/")
def shop():
    groups = {}
    for product in catalog().values():
        groups.setdefault(product["category"], []).append(product)
    return page(SHOP, groups=groups)


@app.post("/cart/add")
def cart_add():
    key = request.form.get("key", "")
    cart = session.get("cart", [])
    if key in catalog() and key not in cart and len(cart) < 30:
        session["cart"] = cart + [key]
        flash("Pridėta į krepšelį.", "ok")
    return redirect(url_for("shop"))


@app.post("/cart/remove")
def cart_remove():
    session["cart"] = [k for k in session.get("cart", []) if k != request.form.get("key")]
    return redirect(url_for("cart"))


def applied_code():
    return store.find_code(session["code"]) if session.get("code") else None


@app.get("/cart")
def cart():
    products = catalog()
    items = [products[k] for k in session.get("cart", []) if k in products]
    code = applied_code()
    subtotal = sum((cents(p["price_eur"]) for p in items), cents(0))
    total = cents(subtotal * (100 - code["percent"]) / 100) if code else subtotal
    return page(CART, items=items, code=code, subtotal=subtotal, total=total)


@app.post("/cart/code")
def cart_code():
    session.pop("code", None)
    if not request.form.get("remove"):
        code = request.form.get("code", "").strip().upper()[:20]
        found = store.find_code(code)
        if found:
            session["code"] = code
            flash(f"Kodas pritaikytas: -{found['percent']}%", "ok")
        else:
            flash("Toks kodas negalioja.", "bad")
    return redirect(url_for("cart"))


@app.post("/checkout")
@login_required
def checkout():
    if sum(o["status"] == "pending" for o in store.orders(me()["id"])) >= 5:
        flash("Turi per daug neapmokėtų užsakymų. Atšauk senus.", "bad")
        return redirect(url_for("my_orders"))
    try:
        order_id = store.create_order(me()["id"], [k for k in session.get("cart", []) if k in catalog()],
                                      session.get("code"))
    except StoreError as error:
        session.pop("code", None)
        flash(str(error), "bad")
        return redirect(url_for("cart"))
    session["cart"] = []
    session.pop("code", None)
    return redirect(url_for("order_page", order_id=order_id))


@app.get("/orders")
@login_required
def my_orders():
    return page(ORDERS, orders=store.orders(me()["id"]))


@app.get("/orders/<order_id>")
@login_required
def order_page(order_id):
    order = store.order(order_id)
    if not order or (order["user_id"] != me()["id"] and not store.is_admin(me()["id"])):
        abort(404)
    return page(ORDER, o=order)


@app.post("/orders/<order_id>/cancel")
@login_required
def order_cancel(order_id):
    if store.cancel_order(order_id, me()["id"]):
        flash("Užsakymas atšauktas.", "ok")
    return redirect(url_for("my_orders"))


# ───────────────────────────── ADMIN ──────────────────────────────────
def back(message, kind="ok"):
    flash(message, kind)
    return redirect(url_for("admin"))


def discord_id(value):
    value = value.strip()
    if not re.fullmatch(r"\d{15,20}", value):
        raise StoreError("Blogas Discord ID (15-20 skaitmenų).")
    return int(value)


def number(value, lowest=0, highest=100000):
    try:
        result = float(value.strip().replace(",", ".") or 0)
    except ValueError:
        raise StoreError("Įrašyk skaičių.") from None
    if not lowest <= result <= highest:
        raise StoreError(f"Skaičius turi būti nuo {lowest} iki {highest}.")
    return result


def admin_action(path, name):
    def deco(fn):
        @wraps(fn)
        def wrapper():
            try:
                return back(fn(request.form))
            except StoreError as error:
                return back(str(error), "bad")
        app.add_url_rule(path, name, admin_required(wrapper), methods=["POST"])
        return fn
    return deco


@app.get("/admin")
@admin_required
def admin():
    return page(ADMIN, users=store.users(), codes=store.codes(), products=store.products(),
                admins=store.admins(), orders=store.orders())


@admin_action("/admin/credits", "admin_credits")
def do_credits(form):
    amount = number(form.get("amount", ""), -100000)
    store.add_credits(discord_id(form.get("user_id", "")), amount, me()["id"], form.get("reason", ""))
    return f"Kreditai atnaujinti ({amount:+.2f})."


@admin_action("/admin/invoice", "admin_invoice")
def do_invoice(form):
    user_id = discord_id(form.get("user_id", ""))
    description = " ".join(form.get("description", "").split())[:200]
    if not description:
        raise StoreError("Įrašyk, už ką mokama.")
    order_id = store.create_manual_order(user_id, description, number(form.get("amount", ""), 0.01))
    return f"ID išrašytas: {order_id}"


@admin_action("/admin/code", "admin_code")
def do_code(form):
    code = form.get("code", "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{3,20}", code):
        raise StoreError("Kodas: 3-20 raidžių, skaičių, _ arba -.")
    store.create_code(code, int(number(form.get("percent", ""), 1, 100)),
                      int(number(form.get("max_uses", ""))), int(number(form.get("days", ""), 0, 3650)))
    return f"Kodas {code} sukurtas."


@admin_action("/admin/code/delete", "admin_code_delete")
def do_code_delete(form):
    store.delete_code(form.get("code", ""))
    return "Kodas ištrintas."


@admin_action("/admin/product", "admin_product")
def do_product(form):
    key = form.get("key", "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{2,30}", key):
        raise StoreError("Raktas: 2-30 mažųjų raidžių, skaičių arba _.")
    if not form.get("name", "").strip() or not form.get("category", "").strip():
        raise StoreError("Reikia pavadinimo ir kategorijos.")
    store.save_product(key, form["name"].strip(), form["category"].strip(), form.get("description", "").strip(),
                       number(form.get("eur", "")), number(form.get("usd", "")), number(form.get("gbp", "")),
                       bool(form.get("active")))
    return f"Prekė „{form['name'].strip()}“ išsaugota."


@admin_action("/admin/add", "admin_add")
def do_admin_add(form):
    user_id = discord_id(form.get("user_id", ""))
    store.add_admin(user_id, form.get("name", "").strip() or str(user_id))
    return "Adminas pridėtas."


@admin_action("/admin/remove", "admin_remove")
def do_admin_remove(form):
    store.remove_admin(discord_id(form.get("user_id", "")))
    return "Adminas pašalintas."


if __name__ == "__main__":
    app.run(port=int(os.getenv("PORT", 5000)))
