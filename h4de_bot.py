"""
H4DE SHOP botas (discord.py 2.7+)

Paleidimas:
    pip install -r requirements.txt
    .env faile:  DISCORD_TOKEN=tavo_tokenas
    python h4de_bot.py
    Discord serveryje: /setup  (vienintelė slash komanda, visa kita yra panelėje)
    Manageriui:        !atsiskaityti H4-XXXX-XXXX
    Svetainė:          python web.py   (žr. SKAITYK.md)
"""
import asyncio
import io
import logging
import os
import random
import re
import sqlite3
import time
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path

import discord
from discord import app_commands, ui
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from store import Store, StoreError, cents, load_env

# ───────────────────────────── NUSTATYMAI ─────────────────────────────
BASE = Path(__file__).resolve().parent
SHOP_NAME = "H4DE SHOP"
COLOR = discord.Colour(0x7C3AED)
GREEN = discord.Colour(0x22C55E)
RED = discord.Colour(0xEF4444)
GOLD = discord.Colour(0xF59E0B)
BLUE = discord.Colour(0x3B82F6)

STAFF_ROLE = "H4DE Staff"
VERIFIED_ROLE = "Verified"
MANAGER_ROLE = "H4DE Manager"
PLATINUM_ROLE = "H4DE Platinum"
CATEGORY_PUBLIC = "H4DE SHOP"
CATEGORY_TICKETS = "H4DE TICKETS"
CH_VERIFY, CH_TICKETS, CH_SHOP = "verify", "tickets", "shop"
CH_REVIEWS, CH_WELCOME, CH_LOGS = "reviews", "welcome", "h4de-logs"

ROLES = {"verified": (VERIFIED_ROLE, "Verified"),
         "support": (STAFF_ROLE, "Support"),
         "manager": (MANAGER_ROLE, "Pirkimų manageris"),
         "platinum": (PLATINUM_ROLE, "Platinum")}
PANELS = ("verify", "tickets", "shop", "reviews")
CUSTOM_MIN_CHARS = 150        # kiek simbolių bent reikia aprašyti, jei pasirinktas Custom
# įspėjimų skaičius -> automatinis nutildymas minutėmis
WARN_TIMEOUTS = {3: 60, 5: 1440, 7: 10080}

# Add-on sistemos, kurias pirkėjas gali pasižymėti krepšelyje (botui)
ADDONS = {
    "tickets": ("Ticket system", "🎫"),
    "moderation": ("Moderation system", "🛡️"),
    "reviews": ("Review system", "⭐"),
    "files": ("File request system", "📁"),
    "verify": ("Verification system", "🔐"),
    "shop": ("Shop + cart system", "🛍️"),
}

MAX_OPEN_TICKETS = 3          # vienam žmogui
CAPTCHA_SECONDS = 180
CAPTCHA_TRIES = 3
MIN_ACCOUNT_AGE_DAYS = 0      # pvz. 7, jei nori blokuoti naujas paskyras
AUTOMOD = True
# True = nusipirkus (Proceed) Platinum rolė duodama iškart, be rankinio patvirtinimo.
# False = Platinum eina per užsakymo ticketą ir rolę duoda staff (per /setup → Žmonės).
PLATINUM_AUTO_ROLE = True
HOSTING_FEE = 0.00            # papildomas mokestis (EUR), kai hostinam mes
REP_COOLDOWN = 60             # sekundės tarp to paties žmogaus repų (staff netaikoma)

CURRENCIES = {"EUR": "€", "USD": "$", "GBP": "£"}
ZERO = {"EUR": 0, "USD": 0, "GBP": 0}

# Pradinės kainos. Keisti patogiau per /setup → Kainos (išsaugoma duomenų bazėje)
PRODUCTS = {
    "platinum":    {"group": "platinum", "name": "H4DE Platinum",           "short": "Platinum", "price": dict(ZERO)},
    "web_shop":    {"group": "website",  "name": "Website · Shop",          "short": "Shop",     "price": dict(ZERO)},
    "web_fivem":   {"group": "website",  "name": "Website · FiveM server",  "short": "FiveM",    "price": dict(ZERO)},
    "web_erlc":    {"group": "website",  "name": "Website · ERLC server",   "short": "ERLC",     "price": dict(ZERO)},
    "web_custom":  {"group": "website",  "name": "Website · Custom",        "short": "Custom",   "price": dict(ZERO)},
    "bot_shop":    {"group": "bot",      "name": "Discord Bot · Shop",      "short": "Shop",     "price": dict(ZERO)},
    "bot_fivem":   {"group": "bot",      "name": "Discord Bot · FiveM server", "short": "FiveM", "price": dict(ZERO)},
    "bot_erlc":    {"group": "bot",      "name": "Discord Bot · ERLC server",  "short": "ERLC",  "price": dict(ZERO)},
    "bot_custom":  {"group": "bot",      "name": "Discord Bot · Custom",       "short": "Custom", "price": dict(ZERO)},
}

# Shop karuselės skaidrės (tvarka = rodyklių tvarka)
GROUPS = {
    "platinum": {"emoji": "💎", "title": "H4DE Platinum", "color": GOLD, "blurb": "The premium H4DE package."},
    "website":  {"emoji": "🌐", "title": "Website", "color": BLUE, "blurb": "A website for your project."},
    "bot":      {"emoji": "🤖", "title": "Discord Bot", "color": COLOR, "blurb": "A Discord bot for your community."},
}
SLIDES = tuple(GROUPS)

TICKET_TYPES = {
    "bug":      ("Bug report",       "🐞"),
    "question": ("General question", "❓"),
    "purchase": ("Purchase support", "💳"),
    "file":     ("File request",     "📁"),
    "order":    ("Order",            "🛒"),
    "pay":      ("Pay order",        "💳"),
}
# kas tvarko kurį ticketą: pirkimai -> manageris, visa kita -> support
ROUTE = {"bug": "support", "question": "support",
         "purchase": "manager", "order": "manager", "file": "manager", "pay": "manager"}

REP_RE = re.compile(r"^\s*([+\-–—−])\s*rep(?!\w)[\s:,.-]*(.*)$", re.I | re.S)
INVITE_RE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/[\w-]+", re.I)

log = logging.getLogger("h4de")


load_env()
# Tavo serverio ID. Kainas, kodus ir atsiskaitymus galima tvarkyti tik jame.
GUILD_ID = int(os.getenv("GUILD_ID") or 0)


def money(amount, cur):
    return f"{amount:.2f} {CURRENCIES[cur]}" if amount % 1 else f"{int(amount)} {CURRENCIES[cur]}"


# ───────────────────────────── DUOMENŲ BAZĖ ───────────────────────────
db = sqlite3.connect(os.getenv("H4DE_DB", BASE / "h4de.db"))
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS tickets(
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER, channel INTEGER, user INTEGER,
    type TEXT, status TEXT DEFAULT 'open', claimed INTEGER, talk_pending INTEGER DEFAULT 0,
    created INTEGER);
CREATE TABLE IF NOT EXISTS cart(guild INTEGER, user INTEGER, product TEXT,
    PRIMARY KEY(guild, user, product));
CREATE TABLE IF NOT EXISTS prefs(user INTEGER PRIMARY KEY, currency TEXT);
CREATE TABLE IF NOT EXISTS ratings(ticket INTEGER PRIMARY KEY, guild INTEGER, user INTEGER,
    stars INTEGER, comment TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS warns(id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER,
    user INTEGER, mod INTEGER, reason TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS settings(guild INTEGER, key TEXT, value INTEGER, PRIMARY KEY(guild, key));
CREATE TABLE IF NOT EXISTS reps(id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER, user INTEGER,
    value INTEGER, reason TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS drafts(guild INTEGER, user INTEGER, link TEXT, info TEXT, need TEXT,
    deadline TEXT, PRIMARY KEY(guild, user));
CREATE TABLE IF NOT EXISTS cart_code(guild INTEGER, user INTEGER, code TEXT, PRIMARY KEY(guild, user));
CREATE TABLE IF NOT EXISTS addons(guild INTEGER, user INTEGER, picked TEXT DEFAULT '',
    other TEXT DEFAULT '', PRIMARY KEY(guild, user));
""")
# nauji stulpeliai senai duomenų bazei
for column in ("done INTEGER DEFAULT 0", "hosting TEXT"):
    try:
        db.execute(f"ALTER TABLE tickets ADD COLUMN {column}")
    except sqlite3.OperationalError:
        pass


def q(sql, *args):
    cur = db.execute(sql, args)
    db.commit()
    return cur


def one(sql, *args):
    return db.execute(sql, args).fetchone()


def many(sql, *args):
    return db.execute(sql, args).fetchall()


def open_count(guild_id):
    return one("SELECT COUNT(*) c FROM tickets WHERE guild=? AND status='open'", guild_id)["c"]


def rep_stats(guild_id):
    """(teigiami, neigiami, teigiamų procentas)"""
    r = one("SELECT COUNT(*) c, COALESCE(SUM(value=1), 0) p FROM reps WHERE guild=?", guild_id)
    return r["p"], r["c"] - r["p"], (100 * r["p"] / r["c"] if r["c"] else 0.0)


def rep_summary(guild_id):
    plus, minus, pct = rep_stats(guild_id)
    if not plus + minus:
        return "📊 No reviews yet"
    filled = round(pct / 10)
    return f"{'▰' * filled}{'▱' * (10 - filled)}  **{pct:.0f}%** positive\n-# ✅ {plus} +rep  ·  ❌ {minus} -rep"


store = Store()
PRICES = {}  # raktas -> {"EUR": .., "USD": .., "GBP": ..}


def main_guild(guild_id):
    return not GUILD_ID or guild_id == GUILD_ID


def load_prices():
    rows = store.products()
    PRICES.clear()
    for r in rows:
        PRICES[r["key"]] = {c: float(r[f"price_{c.lower()}"]) for c in CURRENCIES}


def seed_products():
    """Įrašo boto prekes į bazę (jau esančių neperrašo)."""
    for key, p in PRODUCTS.items():
        store.seed_product(key, p["name"], GROUPS[p["group"]]["title"], GROUPS[p["group"]]["blurb"],
                           p["price"]["EUR"])
    for key, (label, _) in ADDONS.items():
        store.seed_product(f"addon_{key}", label, "Add-on systems", "Add-on for a Discord bot")
    store.seed_product("hosting", "Hosting fee", "Hosting", "", HOSTING_FEE)
    load_prices()


def get_price(guild_id, item, cur):
    """item: produkto raktas, "addon_<raktas>" arba "hosting"."""
    return PRICES.get(item, {}).get(cur, 0)


def price_items():
    """Visa, kam galima nustatyti kainą: {raktas: pavadinimas}. Custom kaina tariama tickete."""
    items = {k: p["name"] for k, p in PRODUCTS.items() if not k.endswith("_custom")}
    items.update({f"addon_{k}": f"Add-on · {label}" for k, (label, _) in ADDONS.items()})
    items["hosting"] = "Hosting mokestis"
    return items


def platinum_is_free(guild_id):
    return all(not get_price(guild_id, "platinum", c) for c in CURRENCIES)


def get_currency(user_id):
    r = one("SELECT currency FROM prefs WHERE user=?", user_id)
    return r["currency"] if r else "EUR"


def get_cart_groups(guild_id, user_id):
    """{grupė: [pasirinkti produktai]}. Tuščias sąrašas = grupė krepšelyje, bet tipas dar nepasirinktas."""
    have = {r["product"] for r in many("SELECT product FROM cart WHERE guild=? AND user=?", guild_id, user_id)}
    out = {}
    for group in GROUPS:
        chosen = [k for k, p in PRODUCTS.items() if p["group"] == group and k in have]
        if chosen or group in have:
            out[group] = chosen
    return out


def get_cart(guild_id, user_id):
    """Plokščias sąrašas produktų su jau pasirinktu tipu."""
    return [k for chosen in get_cart_groups(guild_id, user_id).values() for k in chosen]


def cart_count(groups):
    return sum(max(1, len(chosen)) for chosen in groups.values())


def cart_drop(guild_id, user_id, group):
    keys = [group] + [k for k, p in PRODUCTS.items() if p["group"] == group]
    q(f"DELETE FROM cart WHERE guild=? AND user=? AND product IN ({','.join('?' * len(keys))})",
      guild_id, user_id, *keys)


def cart_set_types(guild_id, user_id, group, picked):
    picked = [k for k in picked if k in PRODUCTS and PRODUCTS[k]["group"] == group]
    if picked:
        cart_drop(guild_id, user_id, group)
        for k in picked:
            q("INSERT OR IGNORE INTO cart VALUES(?,?,?)", guild_id, user_id, k)


def get_addons(guild_id, user_id):
    """(pažymėtų sistemų raktai, ranka įrašytas tekstas)"""
    r = one("SELECT * FROM addons WHERE guild=? AND user=?", guild_id, user_id)
    if not r:
        return [], ""
    return [k for k in r["picked"].split(",") if k in ADDONS], r["other"]


def set_addons(guild_id, user_id, picked=None, other=None):
    old_picked, old_other = get_addons(guild_id, user_id)
    q("INSERT OR REPLACE INTO addons VALUES(?,?,?,?)", guild_id, user_id,
      ",".join(old_picked if picked is None else picked), old_other if other is None else other)


def find_code(guild_id, code):
    """Galiojantis kodas arba None."""
    return store.find_code(code) if main_guild(guild_id) else None


def cart_code(guild_id, user_id):
    """(kodas, procentai) pritaikyti krepšeliui, arba None."""
    r = one("SELECT code FROM cart_code WHERE guild=? AND user=?", guild_id, user_id)
    found = r and find_code(guild_id, r["code"])
    return (found["code"], found["percent"]) if found else None


def drop_code(guild_id, user_id):
    q("DELETE FROM cart_code WHERE guild=? AND user=?", guild_id, user_id)


def cart_amount(guild_id, items, cur, addons=()):
    """Fiksuotų kainų suma (custom neįeina)."""
    return (sum(get_price(guild_id, k, cur) for k in items if not k.endswith("_custom"))
            + sum(get_price(guild_id, f"addon_{k}", cur) for k in addons))


def price_text(guild_id, items, cur, addons=(), code=None):
    """Galutinė kaina su nuolaida."""
    plain = cart_total(guild_id, items, cur, addons)
    amount = cart_amount(guild_id, items, cur, addons)
    if not code or not amount:
        return plain
    final = money(round(amount * (100 - code[1]) / 100, 2), cur)
    return final + (" + custom quote" if any(k.endswith("_custom") for k in items) else "")


def clear_cart(guild_id, user_id):
    drop_code(guild_id, user_id)
    q("DELETE FROM cart WHERE guild=? AND user=?", guild_id, user_id)
    q("DELETE FROM addons WHERE guild=? AND user=?", guild_id, user_id)


def ticket_here(channel_id):
    return one("SELECT * FROM tickets WHERE channel=? AND status='open'", channel_id)


# ───────────────────────────── ROLĖS ──────────────────────────────────
def get_role(guild, key):
    r = one("SELECT value FROM settings WHERE guild=? AND key=?", guild.id, key)
    role = guild.get_role(r["value"]) if r else None
    return role or discord.utils.get(guild.roles, name=ROLES[key][0])


def set_role(guild, key, role):
    q("INSERT OR REPLACE INTO settings VALUES(?,?,?)", guild.id, key, role.id)


def bad_role(i, role, key):
    g = i.guild
    if role.is_default() or role.managed or role >= g.me.top_role:
        return f"❌ {role.mention}: botas šios rolės duoti negali (pakelk boto rolę aukščiau)."
    if i.user != g.owner and role >= i.user.top_role:
        return "❌ Ši rolė lygi tavo rolei arba aukštesnė."
    p = role.permissions
    if key in ("verified", "platinum") and any((p.administrator, p.manage_guild, p.manage_roles, p.manage_channels,
                                  p.manage_messages, p.kick_members, p.ban_members)):
        return f"❌ {ROLES[key][1]} rolė negali turėti administravimo teisių."
    return None


# ───────────────────────────── PAGALBINĖS ─────────────────────────────
def card(*items, color=COLOR):
    """Embed tipo kortelė, kurios VIDUJE gali būti mygtukai."""
    return ui.Container(*items, accent_colour=color)


def text(s):
    return ui.TextDisplay(s)


def line():
    return ui.Separator()


def btn(label, cid, style=discord.ButtonStyle.secondary, emoji=None, callback=None, disabled=False):
    b = ui.Button(label=label, custom_id=cid, style=style, emoji=emoji, disabled=disabled)
    if callback:
        b.callback = callback
    return b


def title(crumb, heading, sub=""):
    """Vienoda visų kortelių antraštė: kelias, pavadinimas, paaiškinimas."""
    return f"-# {SHOP_NAME}  ›  {crumb}\n## {heading}" + (f"\n{sub}" if sub else "")


def hero(content, image=None):
    """Tekstas su paveikslėliu dešinėje (jei jis yra)."""
    return ui.Section(content, accessory=ui.Thumbnail(image)) if image else text(content)


def guild_icon(guild_id):
    guild = client.get_guild(guild_id) if guild_id else None
    return guild.icon.url if guild and guild.icon else None


def simple(message, color=COLOR):
    v = ui.LayoutView(timeout=None)
    v.add_item(card(text(message), color=color))
    return v


async def reply(i: discord.Interaction, message, color=COLOR):
    if i.response.is_done():
        await i.followup.send(view=simple(message, color), ephemeral=True)
    else:
        await i.response.send_message(view=simple(message, color), ephemeral=True)


def staff_role(guild):
    return get_role(guild, "support")


def is_staff(member):
    if not isinstance(member, discord.Member):
        return False
    if member.guild_permissions.manage_guild:
        return True
    return any(get_role(member.guild, k) in member.roles for k in ("support", "manager"))


async def send_log(guild, message, color=COLOR, file=None):
    ch = discord.utils.get(guild.text_channels, name=CH_LOGS)
    if not ch:
        return
    try:
        await ch.send(view=simple(f"{message}\n-# <t:{int(time.time())}:f>", color))
        if file:
            await ch.send(file=file)
    except discord.HTTPException as e:
        log.warning("Nepavyko įrašyti į logus: %s", e)


async def safe_dm(user, **kwargs):
    try:
        await user.send(**kwargs)
        return True
    except discord.HTTPException:
        return False


class SafeView(ui.LayoutView):
    async def on_error(self, i, error, item):
        log.exception("Mygtuko klaida", exc_info=error)
        msg = ("❌ Botui trūksta teisių. Patikrink, ar boto rolė yra aukštai."
               if isinstance(error, discord.Forbidden) else "❌ Įvyko klaida, bandyk dar kartą.")
        await reply(i, msg, RED)


class SafeModal(ui.Modal):
    async def on_error(self, i, error):
        log.exception("Formos klaida", exc_info=error)
        await reply(i, "❌ Įvyko klaida (patikrink boto teises) ir bandyk dar kartą.", RED)


# ───────────────────────────── VERIFY + CAPTCHA ───────────────────────
captchas = {}  # (guild, user) -> {"code", "expires", "tries"}


def make_captcha():
    code = "".join(random.choices("ABCDEFGHJKLMNPRSTUVWXYZ23456789", k=6))
    img = Image.new("RGB", (340, 120), (24, 24, 32))
    d = ImageDraw.Draw(img)
    for _ in range(900):
        d.point((random.randrange(340), random.randrange(120)),
                fill=tuple(random.randint(60, 200) for _ in range(3)))
    font = ImageFont.load_default(size=52)
    for n, ch in enumerate(code):
        layer = Image.new("RGBA", (70, 80), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((12, 8), ch, font=font,
                                   fill=(random.randint(170, 255), random.randint(170, 255), 255, 255))
        layer = layer.rotate(random.randint(-28, 28), resample=Image.Resampling.BICUBIC)
        img.paste(layer, (8 + n * 52, random.randint(8, 30)), layer)
    for _ in range(6):
        d.line([(random.randrange(340), random.randrange(120)) for _ in range(2)],
               fill=tuple(random.randint(90, 190) for _ in range(3)), width=2)
    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return code, buf


class CaptchaModal(SafeModal, title="Verification"):
    answer = ui.TextInput(label="Enter the 6 characters", min_length=6, max_length=6)

    def __init__(self, test=False):
        super().__init__()
        self.test = test

    async def on_submit(self, i):
        key = (i.guild_id, i.user.id)
        data = captchas.get(key)
        if not data or time.time() > data["expires"]:
            captchas.pop(key, None)
            return await reply(i, "⌛ Captcha expired. Press **Verify** again.", RED)
        if self.answer.value.strip().upper() != data["code"]:
            data["tries"] -= 1
            if data["tries"] <= 0:
                captchas.pop(key, None)
                return await reply(i, "❌ Too many wrong attempts. Press **Verify** to get a new code.", RED)
            return await reply(i, f"❌ Wrong code. Attempts left: **{data['tries']}**", RED)
        captchas.pop(key, None)
        if self.test:
            return await reply(i, "✅ Test passed, captcha works.", GREEN)
        role = get_role(i.guild, "verified")
        if not role:
            return await reply(i, "❌ Role not found. Ask an admin to run `/setup`.", RED)
        await i.user.add_roles(role, reason="Captcha passed")
        await reply(i, "✅ **Verified!** Welcome to H4DE SHOP.", GREEN)
        await send_log(i.guild, f"✅ {i.user.mention} (`{i.user.id}`) passed verification.", GREEN)


class CaptchaView(SafeView):
    def __init__(self, test=False):
        super().__init__(timeout=CAPTCHA_SECONDS)

        async def enter(i):
            await i.response.send_modal(CaptchaModal(test))

        self.add_item(card(
            text(title("Verification", "🔐 Captcha", "Type the 6 characters from the image.")),
            ui.MediaGallery(discord.MediaGalleryItem("attachment://captcha.png")),
            ui.ActionRow(btn("Enter code", "h4de:captcha:enter", discord.ButtonStyle.primary, "⌨️", enter)),
        ))


async def start_captcha(i, test=False):
    code, buf = make_captcha()
    captchas[(i.guild_id, i.user.id)] = {
        "code": code, "expires": time.time() + CAPTCHA_SECONDS, "tries": CAPTCHA_TRIES}
    await i.response.send_message(view=CaptchaView(test), ephemeral=True,
                                  file=discord.File(buf, "captcha.png"))


class VerifyPanel(SafeView):
    def __init__(self, guild_id=0):
        super().__init__(timeout=None)

        async def verify(i):
            if get_role(i.guild, "verified") in i.user.roles:
                return await reply(i, "✅ You are already verified.", GREEN)
            age = (discord.utils.utcnow() - i.user.created_at).days
            if age < MIN_ACCOUNT_AGE_DAYS:
                return await reply(i, f"❌ Account must be at least {MIN_ACCOUNT_AGE_DAYS} days old.", RED)
            await start_captcha(i)

        self.add_item(card(
            hero(title("Verification", "✅ Unlock the server", "Takes less than a minute."), guild_icon(guild_id)),
            line(),
            text("**1.** Press **Verify**\n**2.** Type the code from the image\n**3.** Get your access"),
            line(),
            ui.ActionRow(btn("Verify", "h4de:verify", discord.ButtonStyle.success, "🔐", verify)),
        ))


# ───────────────────────────── TICKETAI ───────────────────────────────
ticket_locks = defaultdict(asyncio.Lock)


TICKET_HINTS = {
    "bug": "Something is broken or not working",
    "question": "Anything you want to ask",
    "purchase": "Help with a payment or an order",
    "file": "Files from your own order, or new work by us",
    "pay": "Pay a website order with your payment ID",
}


class TicketPanel(SafeView):
    def __init__(self, guild_id=0):
        super().__init__(timeout=None)
        items = [hero(title("Support", "🎫 How can we help?", "Pick a topic to open a private ticket."),
                      guild_icon(guild_id)), line()]
        for kind, hint in TICKET_HINTS.items():
            label, emoji = TICKET_TYPES[kind]

            async def create(i, kind=kind):
                await i.response.send_modal(PayModal() if kind == "pay" else TicketModal(kind))

            items.append(ui.Section(f"**{emoji} {label}**\n-# {hint}", accessory=btn(
                "Open", f"h4de:ticket:{kind}", discord.ButtonStyle.primary, callback=create)))
        items += [line(), text(f"📂 Open tickets: **{open_count(guild_id)}**\n{rep_summary(guild_id)}"),
                  text("-# No leaked files.")]
        self.add_item(card(*items))


def order_summary(order):
    status = {"pending": "🟡 Waiting for payment", "paid": "✅ Paid", "cancelled": "✖️ Cancelled"}
    lines = "\n".join(f"• {row} cr" for row in order["items"].split("\n"))
    discount = f"\n🏷️ Code `{order['code']}` -{order['percent']}%" if order["code"] else ""
    return (f"### 🧾 {order['id']}\n👤 <@{order['user_id']}>\n{lines}{discount}\n"
            f"## {cents(order['total'])} credits\n💳 Payment method: **Credits**\n{status[order['status']]}")


class PaymentCard(SafeView):
    def __init__(self, order=None, balance=None, order_id=None):
        super().__init__(timeout=None)
        body = order_summary(order) if order else "…"
        if balance is not None:
            body += f"\n-# Buyer's balance: {balance} credits"
        items = [text(title("Payment", "💳 Pay with credits")), line(), text(body)]
        if not order or order["status"] == "pending":
            items.append(ui.ActionRow(btn("Pay with credits", "h4de:pay:go", discord.ButtonStyle.success,
                                          "💳", self.pay)))
        self.add_item(card(*items, color=GREEN if order and order["status"] == "paid" else GOLD))

    async def pay(self, i):
        # ID imamas iš pačios kortelės, kad mygtukas mokėtų tik už joje parodytą užsakymą
        shown = " ".join(str(getattr(c, "content", "")) for c in walk(i.message.components))
        found = re.search(r"H4-[A-Z0-9]{4}-[A-Z0-9]{4}", shown)
        if not found or not main_guild(i.guild_id) or not ticket_here(i.channel_id):
            return await reply(i, "❌ This payment card is no longer active.", RED)
        order = await asyncio.to_thread(store.order, found[0])
        if not order or not (i.user.id == order["user_id"] or handles(i.user, "pay")):
            return await reply(i, "❌ Only the buyer or a purchase manager can do this.", RED)
        await i.response.defer()
        try:
            await asyncio.to_thread(store.pay_order, order["id"], i.user.id)
        except StoreError as error:
            return await reply(i, f"❌ {error.en}", RED)
        order = await asyncio.to_thread(store.order, order["id"])
        balance = await asyncio.to_thread(store.credits, order["user_id"])
        await i.edit_original_response(view=PaymentCard(order, balance))
        await send_log(i.guild, f"💳 Order **{order['id']}** paid with {cents(order['total'])} credits "
                                f"by {i.user.mention}", GREEN)
        buyer = i.guild.get_member(order["user_id"])
        if buyer and "platinum" in order["keys"].split(","):
            role = get_role(i.guild, "platinum")
            try:
                if not role or role >= i.guild.me.top_role:
                    raise ValueError
                await buyer.add_roles(role, reason=f"Paid order {order['id']}")
                await i.channel.send(view=simple(f"💎 {role.mention} was added to {buyer.mention}.", GOLD))
            except (ValueError, discord.HTTPException):
                await i.channel.send(view=simple("⚠️ Platinum role could not be added, a manager must add it.", RED))


async def post_payment(channel, order):
    balance = await asyncio.to_thread(store.credits, order["user_id"])
    await channel.send(view=PaymentCard(order, balance))


class PayModal(SafeModal, title="Pay order"):
    order_id = ui.TextInput(label="Payment ID from the website", placeholder="H4-XXXX-XXXX", max_length=20)

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        if not main_guild(i.guild_id):
            return await reply(i, "❌ Payments are not available on this server.", RED)
        order = await asyncio.to_thread(store.order, self.order_id.value)
        if not order or order["user_id"] != i.user.id or order["status"] != "pending":
            return await reply(i, "❌ No unpaid order of yours has this ID.", RED)
        channel, error = await open_ticket(i.guild, i.user, "pay", f"Website order **{order['id']}**")
        if error:
            return await reply(i, error, RED)
        await post_payment(channel, order)
        await reply(i, f"✅ Payment ticket created: {channel.mention}", GREEN)


async def pay_command(m, order_id):
    """!atsiskaityti <ID> (tik manageriui)."""
    if not main_guild(m.guild.id) or not handles(m.author, "pay"):
        return await m.channel.send(view=simple("❌ Tik pirkimų manageriui.", RED), delete_after=8)
    if not order_id:
        return await m.channel.send(view=simple("Naudojimas: `!atsiskaityti H4-XXXX-XXXX`", GOLD), delete_after=10)
    order = await asyncio.to_thread(store.order, order_id)
    if not order:
        return await m.channel.send(view=simple("❌ Tokio atsiskaitymo ID nėra.", RED), delete_after=8)
    ticket = ticket_here(m.channel.id)
    buyer = m.guild.get_member(order["user_id"])
    if not ticket or not buyer:
        return await m.channel.send(view=simple("❌ Komandą rašyk pirkėjo tickete.", RED), delete_after=8)
    if ticket["user"] != order["user_id"]:
        return await m.channel.send(view=simple("❌ Šis užsakymas priklauso ne šio ticketo klientui.", RED),
                                    delete_after=8)
    await post_payment(m.channel, order)


class LegacyTicketButton(SafeView):
    """Kad veiktų mygtukas senose, jau išsiųstose ticket panelėse."""

    def __init__(self):
        super().__init__(timeout=None)

        async def create(i):
            await i.response.send_modal(TicketModal())

        self.add_item(ui.ActionRow(btn("Create ticket", "h4de:ticket:create", callback=create)))


class TicketModal(SafeModal, title="Create a ticket"):
    kind = ui.Label(text="Choose", component=ui.Select(placeholder="Choose a category", options=[
        discord.SelectOption(label=TICKET_TYPES[k][0], value=k, emoji=TICKET_TYPES[k][1])
        for k in ("bug", "question", "purchase", "file")]))
    subject = ui.Label(text="Subject", component=ui.TextInput(max_length=100))
    details = ui.Label(text="Describe it", component=ui.TextInput(
        style=discord.TextStyle.paragraph, max_length=1500))

    def __init__(self, preset=None):
        super().__init__()
        for option in self.kind.component.options:
            option.default = option.value == preset

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        body = (f"**Subject:** {discord.utils.escape_markdown(self.subject.component.value)}\n\n"
                f"{discord.utils.escape_markdown(self.details.component.value)}")
        channel, error = await open_ticket(i.guild, i.user, self.kind.component.values[0], body)
        await reply(i, error or f"✅ Ticket created: {channel.mention}", RED if error else GREEN)


def ticket_overwrites(guild, user, can_talk, kind):
    hidden = discord.PermissionOverwrite(view_channel=False)
    full = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                       attach_files=True, embed_links=True)
    customer = discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                                           send_messages=can_talk, attach_files=can_talk,
                                           add_reactions=can_talk, create_public_threads=False,
                                           create_private_threads=False, send_messages_in_threads=False)
    result = {guild.default_role: hidden, user: customer,
              guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                    read_message_history=True, attach_files=True,
                                                    manage_channels=True)}
    role = get_role(guild, ROUTE[kind])
    if role:
        result[role] = full
    return result


def is_admin(member):
    return isinstance(member, discord.Member) and member.guild_permissions.manage_guild


def handles(member, kind):
    """Ar šis žmogus atsakingas už tokio tipo ticketus."""
    return isinstance(member, discord.Member) and (
        is_admin(member) or get_role(member.guild, ROUTE[kind]) in member.roles)


def need_role(guild, kind):
    role = get_role(guild, ROUTE[kind])
    name = role.mention if role else ROLES[ROUTE[kind]][0]
    return f"❌ You need the {name} role. An admin can give it in `/setup` → Komanda."


def can_handle(member, ticket):
    """Claiminus ticketą jį tvarko claimeris arba adminas (pirkimuose ir bet kuris manageris)."""
    if not handles(member, ticket["type"]):
        return False
    return (not ticket["claimed"] or ticket["claimed"] == member.id or is_admin(member)
            or ROUTE[ticket["type"]] == "manager")


def can_close(member, ticket):
    """Atidaręs žmogus visada; neclaimintą gali bet kas; claimintą tik claimeris (ir adminas)."""
    return (member.id == ticket["user"] or not ticket["claimed"]
            or ticket["claimed"] == member.id or is_admin(member))


CANT_CLOSE = "❌ This ticket is claimed. Only the claimer or the person who opened it can close it."


async def set_claim_perms(channel, ticket, member, claimed):
    role = get_role(channel.guild, ROUTE[ticket["type"]])
    if role:
        await channel.set_permissions(role, view_channel=True, read_message_history=True,
                                      send_messages=not claimed, attach_files=not claimed,
                                      create_public_threads=False, create_private_threads=False,
                                      send_messages_in_threads=not claimed)
    if member and member.id != ticket["user"]:
        if claimed:
            await channel.set_permissions(member, view_channel=True, send_messages=True, attach_files=True,
                                          read_message_history=True, embed_links=True)
        else:
            await channel.set_permissions(member, overwrite=None)


class ManageTicket(SafeView):
    def __init__(self):
        super().__init__(timeout=300)
        people = ui.UserSelect(placeholder="Add a person to this ticket")

        async def allowed(i):
            t = ticket_here(i.channel_id)
            if t and can_handle(i.user, t):
                return t
            await reply(i, "❌ Only the team responsible for this ticket.", RED)

        async def add(i):
            if not await allowed(i):
                return
            member = people.values[0]
            if not isinstance(member, discord.Member):
                return await reply(i, "❌ That person is not in this server.", RED)
            await i.channel.set_permissions(member, view_channel=True, send_messages=True,
                                            read_message_history=True)
            await reply(i, f"✅ Added {member.mention}", GREEN)

        def talk(allow):
            async def cb(i):
                t = await allowed(i)
                if not t:
                    return
                member = i.guild.get_member(t["user"])
                if not member:
                    return await reply(i, "❌ The customer left the server.", RED)
                await i.channel.set_permissions(
                    member, overwrite=ticket_overwrites(i.guild, member, allow, t["type"])[member])
                await reply(i, f"✅ {member.mention} can {'now' if allow else 'no longer'} write.", GREEN)
            return cb

        people.callback = add
        self.add_item(card(
            text(title("Ticket", "⚙️ Manage ticket")),
            ui.ActionRow(people),
            ui.ActionRow(btn("Allow customer to write", "man:allow", discord.ButtonStyle.success, "🗣️", talk(True)),
                         btn("Mute customer", "man:mute", discord.ButtonStyle.secondary, "🔇", talk(False)))))


class TicketCard(SafeView):
    """Žinutė ticketo viduje."""

    def __init__(self, header="## 🎫 Ticket", body="…", order=False, claimed=None, done=False, full=False):
        super().__init__(timeout=None)
        self.header, self.body, self.order = header, body, order
        if done:
            status, color = f"✅ **Completed**  ·  handled by <@{claimed}>", GREEN
        elif claimed:
            status, color = f"🔵 **In progress**  ·  claimed by <@{claimed}>", BLUE
        else:
            status, color = "🟡 **Waiting for the team**", COLOR
        items = [text(header), line(), text(body), line(), text(status)]
        row = []
        if order:
            row.append(btn("Request talk permission", "h4de:t:talk",
                           discord.ButtonStyle.success, "🗣️", self.talk))
        if full or not claimed:
            row.append(btn("Claim", "h4de:t:claim", discord.ButtonStyle.primary, "🙋", self.claim))
        if full or claimed:
            row.append(btn("Unclaim", "h4de:t:unclaim", discord.ButtonStyle.secondary, "↩️", self.unclaim))
        if order:
            row.append(btn("Order completed", "h4de:t:done", discord.ButtonStyle.success, "✅",
                           self.completed, done))
        tools = [btn("Manage", "h4de:t:manage", discord.ButtonStyle.secondary, "⚙️", self.manage),
                 btn("Close", "h4de:t:close", discord.ButtonStyle.danger, "🔒", self.close)]
        if row:
            items.append(ui.ActionRow(*row))
        items.append(ui.ActionRow(*tools))
        self.add_item(card(*items, color=color))

    async def redraw(self, i, ticket_id):
        """Perpiešia tą pačią kortelę (tekstas paimamas iš žinutės)."""
        t = one("SELECT * FROM tickets WHERE id=?", ticket_id)
        texts = [c.content for c in walk(i.message.components) if getattr(c, "content", None)]
        await i.edit_original_response(view=TicketCard(
            texts[0], texts[1], order=t["type"] == "order", claimed=t["claimed"], done=bool(t["done"])))

    async def claim(self, i):
        t = ticket_here(i.channel_id)
        if not t or not handles(i.user, t["type"]):
            return await reply(i, need_role(i.guild, t["type"]) if t else "❌ This ticket is closed.", RED)
        if not q("UPDATE tickets SET claimed=? WHERE id=? AND claimed IS NULL", i.user.id, t["id"]).rowcount:
            return await reply(i, "Already claimed.", GOLD)
        await i.response.defer()
        await set_claim_perms(i.channel, t, i.user, True)
        await self.redraw(i, t["id"])
        await i.channel.send(view=simple(f"🙋 {i.user.mention} will take care of this ticket.", GREEN))

    async def unclaim(self, i):
        t = ticket_here(i.channel_id)
        if not t or not t["claimed"]:
            return await reply(i, "This ticket is not claimed.", GOLD)
        if not can_handle(i.user, t):
            return await reply(i, "❌ Only the claimer or a manager can unclaim.", RED)
        await i.response.defer()
        await set_claim_perms(i.channel, t, i.guild.get_member(t["claimed"]), False)
        q("UPDATE tickets SET claimed=NULL WHERE id=?", t["id"])
        await self.redraw(i, t["id"])
        await i.channel.send(view=simple(f"↩️ {i.user.mention} unclaimed this ticket. All staff can reply.", GOLD))

    async def completed(self, i):
        t = ticket_here(i.channel_id)
        if not t or not handles(i.user, t["type"]):
            return await reply(i, need_role(i.guild, t["type"]), RED)
        if not t["claimed"]:
            return await reply(i, "⚠️ Claim the ticket first.", GOLD)
        if not can_handle(i.user, t):
            return await reply(i, "❌ Only the claimer or a manager can do this.", RED)
        buyer = i.guild.get_member(t["user"])
        if not buyer:
            return await reply(i, "❌ The customer left the server.", RED)
        if not q("UPDATE tickets SET done=1 WHERE id=? AND done=0", t["id"]).rowcount:
            return await reply(i, "Already marked as completed.", GOLD)
        await i.response.defer()
        await self.redraw(i, t["id"])
        await i.channel.send(view=HostingChoice(buyer.mention, fee(i.guild.id, buyer.id)),
                             allowed_mentions=discord.AllowedMentions(users=[buyer]))
        await send_log(i.guild, f"✅ Order **#{t['id']:04d}** completed by {i.user.mention}", GREEN)

    async def talk(self, i):
        t = ticket_here(i.channel_id)
        if not t or i.user.id != t["user"]:
            return await reply(i, "❌ Only the ticket owner can request this.", RED)
        if i.channel.permissions_for(i.user).send_messages:
            return await reply(i, "You can already write here.", GOLD)
        if t["talk_pending"]:
            return await reply(i, "⏳ Your request is already waiting for staff.", GOLD)
        q("UPDATE tickets SET talk_pending=1 WHERE id=?", t["id"])
        role = get_role(i.guild, ROUTE[t["type"]])
        ping = f"<@{t['claimed']}>" if t["claimed"] else (role.mention if role else "")
        await i.response.send_message(
            view=TalkRequest(f"{ping} {i.user.mention} requests permission to talk."),
            allowed_mentions=discord.AllowedMentions(users=True, roles=[role] if role else False))

    async def manage(self, i):
        t = ticket_here(i.channel_id)
        if not t or not can_handle(i.user, t):
            return await reply(i, "❌ Only the team responsible for this ticket.", RED)
        await i.response.send_message(view=ManageTicket(), ephemeral=True)

    async def close(self, i):
        t = ticket_here(i.channel_id)
        if not t:
            return await reply(i, "❌ This ticket is closed.", RED)
        if not can_close(i.user, t):
            return await reply(i, CANT_CLOSE, RED)
        await i.response.send_modal(CloseModal())


# ───────────────────────────── ORDER: HOSTING IR FAILAS ───────────────
def fee(guild_id, user_id):
    cur = get_currency(user_id)
    return money(get_price(guild_id, "hosting", cur), cur)


def buyer_ticket(i):
    t = ticket_here(i.channel_id)
    return t if t and t["done"] and not t["hosting"] and i.user.id == t["user"] else None


class HostingChoice(SafeView):
    def __init__(self, buyer="Customer", cost="…"):
        super().__init__(timeout=None)
        self.add_item(card(
            text(title("Order", "✅ Your order is ready", f"{buyer}, who should host it?")),
            line(),
            text(f"🖥️ **We host it**\n-# Extra {cost}\n📦 **I host it myself**\n-# You get the files"),
            ui.ActionRow(btn("We host it", "h4de:host:us", discord.ButtonStyle.primary, "🖥️", self.us),
                         btn("I host it myself", "h4de:host:me", discord.ButtonStyle.secondary, "📦", self.me)),
            color=GREEN))

    async def us(self, i):
        if not buyer_ticket(i):
            return await reply(i, "❌ Only the customer can choose, and only once.", RED)
        await i.response.edit_message(view=HostingConfirm(fee(i.guild_id, i.user.id)))

    async def me(self, i):
        t = buyer_ticket(i)
        if not t:
            return await reply(i, "❌ Only the customer can choose, and only once.", RED)
        q("UPDATE tickets SET hosting='self' WHERE id=?", t["id"])
        await i.response.edit_message(view=FileCard(t["claimed"]))
        if t["claimed"]:
            await i.channel.send(f"<@{t['claimed']}> the customer will self-host. Please attach the file.",
                                 allowed_mentions=discord.AllowedMentions(users=True))


class HostingConfirm(SafeView):
    def __init__(self, cost="…"):
        super().__init__(timeout=None)
        self.add_item(card(
            text(title("Order", "⚠️ Please confirm",
                       f"Hosting by us costs an **extra {cost}** on top of your order. Do you agree?")),
            ui.ActionRow(btn(f"Yes, +{cost}", "h4de:host:yes", discord.ButtonStyle.success, "✅", self.yes),
                         btn("Back", "h4de:host:back", discord.ButtonStyle.secondary, "↩️", self.back)),
            color=GOLD))

    async def yes(self, i):
        t = buyer_ticket(i)
        if not t:
            return await reply(i, "❌ Only the customer can choose, and only once.", RED)
        cost = fee(i.guild_id, i.user.id)
        q("UPDATE tickets SET hosting='us' WHERE id=?", t["id"])
        await i.response.edit_message(view=simple(
            f"## 🖥️ We will host it\n{i.user.mention} agreed to the extra **{cost}**.", GREEN))
        if t["claimed"]:
            await i.channel.send(f"<@{t['claimed']}> the customer chose our hosting (+{cost}).",
                                 allowed_mentions=discord.AllowedMentions(users=True))
        await send_log(i.guild, f"🖥️ Order **#{t['id']:04d}**: our hosting, +{cost}", GOLD)

    async def back(self, i):
        if not buyer_ticket(i):
            return await reply(i, "❌ Only the customer can choose.", RED)
        await i.response.edit_message(view=HostingChoice(i.user.mention, fee(i.guild_id, i.user.id)))


class FileCard(SafeView):
    def __init__(self, claimer=None):
        super().__init__(timeout=None)
        who = f"<@{claimer}>" if claimer else "Staff"
        self.add_item(card(
            text(title("Order", "📦 Self-hosting", f"{who}, attach the finished file for the customer.")),
            ui.ActionRow(btn("Attach file", "h4de:host:file", discord.ButtonStyle.success, "📎", self.attach)),
            color=BLUE))

    async def attach(self, i):
        t = ticket_here(i.channel_id)
        if not t or not can_handle(i.user, t):
            return await reply(i, "❌ Only the claimer or a manager can attach the file.", RED)
        await i.response.send_modal(FileModal())


class FileModal(SafeModal, title="Attach file"):
    upload = ui.Label(text="File (zip, rar...)", component=ui.FileUpload(min_values=1, max_values=5))

    async def on_submit(self, i):
        t = ticket_here(i.channel_id)
        if not t or not can_handle(i.user, t):
            return await reply(i, "❌ You can't do this.", RED)
        await i.response.defer(ephemeral=True, thinking=True)
        attachments = self.upload.component.values
        if any(a.size > i.guild.filesize_limit for a in attachments):
            return await reply(i, "❌ The file is too big for this server.", RED)
        await i.channel.send(f"<@{t['user']}> 📦 your files are here. Download them before the ticket is closed.",
                             files=[await a.to_file() for a in attachments],
                             allowed_mentions=discord.AllowedMentions(users=True))
        buyer = i.guild.get_member(t["user"])
        sent = buyer and await safe_dm(buyer, content=f"📦 Your {SHOP_NAME} order #{t['id']:04d}",
                                       files=[await a.to_file() for a in attachments])
        await reply(i, "✅ File sent" + (" (also by DM)." if sent else " (DM is closed)."), GREEN)


class TalkRequest(SafeView):
    def __init__(self, message="Talk request"):
        super().__init__(timeout=None)

        async def accept(i):
            await self.decide(i, True)

        async def deny(i):
            await self.decide(i, False)

        self.add_item(card(text(title("Ticket", "🗣️ Talk request", message)), ui.ActionRow(
            btn("Accept", "h4de:talk:yes", discord.ButtonStyle.success, "✅", accept),
            btn("Deny", "h4de:talk:no", discord.ButtonStyle.danger, "✖️", deny)), color=GOLD))

    async def decide(self, i, allowed):
        t = ticket_here(i.channel_id)
        if not t or not can_handle(i.user, t):
            return await reply(i, "❌ Only the claimer or a manager.", RED)
        member = i.guild.get_member(t["user"])
        if not member:
            return await reply(i, "❌ The customer left the server.", RED)
        await i.response.defer()
        if allowed:
            await i.channel.set_permissions(member, overwrite=ticket_overwrites(i.guild, member, True, t["type"])[member])
        q("UPDATE tickets SET talk_pending=0 WHERE id=?", t["id"])
        result = (f"✅ {i.user.mention} **accepted**. <@{t['user']}> can now write." if allowed
                  else f"✖️ {i.user.mention} **denied** the request.")
        await i.edit_original_response(view=simple(result, GREEN if allowed else RED))


class CloseModal(SafeModal, title="Close ticket"):
    reason = ui.TextInput(label="Reason", required=False, max_length=300)

    async def on_submit(self, i):
        await close_ticket(i, self.reason.value or "No reason given")


async def open_ticket(guild, user, kind, body, can_talk=None):
    """Grąžina (kanalas, None) arba (None, klaida)."""
    async with ticket_locks[(guild.id, user.id)]:
        mine = many("SELECT * FROM tickets WHERE guild=? AND user=? AND status='open'", guild.id, user.id)
        for t in mine:  # išvalom ranka ištrintus kanalus
            if not guild.get_channel(t["channel"]):
                q("UPDATE tickets SET status='closed' WHERE id=?", t["id"])
        if sum(1 for t in mine if guild.get_channel(t["channel"])) >= MAX_OPEN_TICKETS:
            return None, f"❌ You already have {MAX_OPEN_TICKETS} open tickets."

        is_order = kind == "order"
        category = discord.utils.get(guild.categories, name=CATEGORY_TICKETS)
        if not category:
            return None, "❌ Not set up yet. Ask an admin to run `/setup`."
        number = q("INSERT INTO tickets(guild,user,type,created) VALUES(?,?,?,?)",
                   guild.id, user.id, kind, int(time.time())).lastrowid
        try:
            channel = await guild.create_text_channel(
                f"{kind}-{number:04d}", category=category,
                overwrites=ticket_overwrites(guild, user, not is_order if can_talk is None else can_talk, kind))
            q("UPDATE tickets SET channel=? WHERE id=?", channel.id, number)
            label, emoji = TICKET_TYPES[kind]
            roles = [r for r in (get_role(guild, ROUTE[kind]),) if r]
            header = (f"-# {SHOP_NAME}  ›  Ticket #{number:04d}\n## {emoji} {label}\n👤 {user.mention}"
                      f"{''.join('  ·  🛎️ ' + r.mention for r in roles)}  ·  🕒 <t:{int(time.time())}:R>")
            await channel.send(view=TicketCard(header, body, order=is_order),
                               allowed_mentions=discord.AllowedMentions(users=[user], roles=roles))
        except discord.HTTPException:
            q("DELETE FROM tickets WHERE id=?", number)
            raise
        await send_log(guild, f"📩 {user.mention} opened **{label}** {channel.mention}")
        client.refresh_soon()
        return channel, None


async def close_ticket(i, reason):
    t = ticket_here(i.channel_id)
    if not t:
        return await reply(i, "❌ This is not an open ticket.", RED)
    if not can_close(i.user, t):
        return await reply(i, CANT_CLOSE, RED)
    q("UPDATE tickets SET status='closed' WHERE id=?", t["id"])
    await i.response.send_message(view=simple(title("Ticket", "🔒 Closing in 5 seconds", f"**Reason:** {reason}"), RED))

    rows = []
    async for m in i.channel.history(limit=2000, oldest_first=True):
        extra = " ".join(a.url for a in m.attachments)
        shown = m.content or "\n".join(
            c.content for c in walk(m.components) if getattr(c, "content", None))
        rows.append(f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author}: {shown} {extra}".rstrip())
    data = "\n".join(rows).encode()
    name = f"ticket-{t['id']:04d}.txt"
    await send_log(i.guild, f"🔒 Ticket **#{t['id']:04d}** closed by {i.user.mention}\n**Reason:** {reason}",
                   RED, discord.File(io.BytesIO(data), name))
    user = i.guild.get_member(t["user"])
    if user:
        await safe_dm(user, view=review_invite(i.guild, f"Ticket #{t['id']:04d} was closed."))
    client.refresh_soon()
    await asyncio.sleep(5)
    await i.channel.delete(reason=reason)


def walk(components):
    for c in components:
        yield c
        yield from walk(getattr(c, "children", []))


# ───────────────────────────── ATSILIEPIMAI (+rep / -rep) ─────────────
sticky_locks = defaultdict(asyncio.Lock)


STICKY_TITLE = "## ⭐ Leave a review"  # pagal tai randamos senos panelės


class ReviewModal(SafeModal, title="Leave a review"):
    kind = ui.Label(text="Your experience", component=ui.Select(options=[
        discord.SelectOption(label="Positive (+rep)", value="1", emoji="✅"),
        discord.SelectOption(label="Negative (-rep)", value="-1", emoji="❌")]))
    reason = ui.Label(text="Why?", component=ui.TextInput(
        style=discord.TextStyle.paragraph, min_length=3, max_length=500))

    async def on_submit(self, i):
        value = int(self.kind.component.values[0])
        reason = self.reason.component.value.strip()
        if not is_staff(i.user):
            if INVITE_RE.search(reason):
                return await reply(i, "❌ Invite links are not allowed.", RED)
            if rep_wait(i.guild_id, i.user.id):
                return await reply(i, "⏳ Please wait a bit before the next review.", GOLD)
        await i.response.defer(ephemeral=True, thinking=True)
        add_rep(i.guild_id, i.user.id, value, reason)
        review = ui.LayoutView(timeout=None)
        quote = discord.utils.escape_markdown(reason).replace("\n", "\n> ")
        review.add_item(card(hero(
            f"### {'✅ Positive review' if value == 1 else '❌ Negative review'}\n> {quote}\n"
            f"-# {i.user.mention}  ·  <t:{int(time.time())}:R>", i.user.display_avatar.url),
            color=GREEN if value == 1 else RED))
        await i.channel.send(view=review)
        await move_sticky(i.channel)
        await reply(i, "✅ Thank you for your review!", GREEN)


class StickyView(SafeView):
    def __init__(self, guild_id=0):
        super().__init__(timeout=None)

        async def write(i):
            await i.response.send_modal(ReviewModal())

        self.add_item(card(
            hero(f"-# {SHOP_NAME}  ›  Reviews\n{STICKY_TITLE}\n"
                 "Press the button, or write **+rep reason** / **-rep reason**.", guild_icon(guild_id)),
            line(),
            text(rep_summary(guild_id)),
            ui.ActionRow(btn("Write a review", "h4de:review", discord.ButtonStyle.primary, "✍️", write)),
            color=GOLD))


def rep_wait(guild_id, user_id):
    last = one("SELECT MAX(created) c FROM reps WHERE guild=? AND user=?", guild_id, user_id)["c"]
    return bool(last and time.time() - last < REP_COOLDOWN)


def add_rep(guild_id, user_id, value, reason):
    q("INSERT INTO reps(guild,user,value,reason,created) VALUES(?,?,?,?,?)",
      guild_id, user_id, value, reason, int(time.time()))


def review_invite(guild, intro):
    ch = discord.utils.get(guild.text_channels, name=CH_REVIEWS)
    where = ch.mention if ch else f"#{CH_REVIEWS}"
    return simple(title("Reviews", "⭐ How did we do?", f"{intro}\nLeave a review in {where}."), GOLD)


def is_sticky(message, me):
    return message.author == me and any(
        STICKY_TITLE in str(getattr(c, "content", "")) for c in walk(message.components))


async def move_sticky(channel):
    """Palieka lygiai vieną review panelę: ištrina visas senas ir atsiunčia naują į apačią."""
    g = channel.guild
    async with sticky_locks[g.id]:
        old = one("SELECT value FROM settings WHERE guild=? AND key='sticky'", g.id)
        where = one("SELECT value FROM settings WHERE guild=? AND key='sticky_channel'", g.id)
        if old:
            previous = (g.get_channel(where["value"]) if where else None) or channel
            try:
                await previous.get_partial_message(old["value"]).delete()
            except discord.HTTPException:
                pass
        try:  # dublikatai, likę iš anksčiau
            async for message in channel.history(limit=100):
                if is_sticky(message, g.me):
                    await message.delete()
        except discord.HTTPException as e:
            log.warning("Sticky valymas: %s", e)
        sent = await channel.send(view=StickyView(g.id))
        q("INSERT OR REPLACE INTO settings VALUES(?,'sticky',?)", g.id, sent.id)
        q("INSERT OR REPLACE INTO settings VALUES(?,'sticky_channel',?)", g.id, channel.id)


async def handle_rep(m):
    staff = is_staff(m.author)
    match = REP_RE.match(m.content)

    async def refuse(why):
        try:
            await m.delete()
            await m.channel.send(view=simple(f"{m.author.mention} {why}", RED), delete_after=6)
        except discord.HTTPException as e:
            log.warning("Rep: %s", e)

    if not match:
        if not staff:
            await refuse("only **+rep reason** or **-rep reason** here.")
        return
    value = 1 if match[1] == "+" else -1
    reason = match[2].strip()[:500]
    if not staff:
        if INVITE_RE.search(m.content):
            return await refuse("invite links are not allowed.")
        if rep_wait(m.guild.id, m.author.id):
            return await refuse("please wait a bit before the next review.")
    add_rep(m.guild.id, m.author.id, value, reason)
    try:
        await m.add_reaction("✅" if value == 1 else "❌")
    except discord.HTTPException:
        pass
    await move_sticky(m.channel)


class WipeConfirm(SafeView):
    def __init__(self):
        super().__init__(timeout=60)
        self.add_item(card(
            text("## ⚠️ Ištrinti VISUS repus?\nVidurkis bus nunulintas ir reviews kanalas išvalytas. "
                 "Atkurti nebus galima."),
            ui.ActionRow(btn("Taip, ištrinti", "h4de:wipe:yes", discord.ButtonStyle.danger, "🗑️", self.wipe)),
            color=RED))

    async def wipe(self, i):
        if not i.user.guild_permissions.administrator:
            return await reply(i, "❌ Tik administratoriui.", RED)
        await i.response.defer(ephemeral=True, thinking=True)
        q("DELETE FROM reps WHERE guild=?", i.guild_id)
        q("DELETE FROM ratings WHERE guild=?", i.guild_id)
        channel = discord.utils.get(i.guild.text_channels, name=CH_REVIEWS)
        if channel:
            await channel.purge(limit=None)
            await move_sticky(channel)
        await send_log(i.guild, f"🗑️ {i.user.mention} ištrynė visus repus.", RED)
        await reply(i, "✅ Repai ištrinti, vidurkis nunulintas.", GREEN)


# ───────────────────────────── SHOP + KREPŠELIS ───────────────────────
last_slide = {}  # (guild, user) -> paskutinė rodyta skaidrė (tik patogumui grįžtant iš krepšelio)


def cart_total(guild_id, items, cur, addons=()):
    fixed = [k for k in items if not k.endswith("_custom")]
    amount = cart_amount(guild_id, items, cur, addons)
    total = money(amount, cur)
    if len(fixed) == len(items):
        return total
    return f"{total} + custom quote" if amount else "Custom quote"


class CurrencySelect(ui.Select):
    def __init__(self, current, page):
        super().__init__(custom_id=f"h4de:cur:{page}", placeholder="Currency", options=[
            discord.SelectOption(label=f"{c} ({s})", value=c, default=c == current)
            for c, s in CURRENCIES.items()])
        self.page = page

    async def callback(self, i):
        q("INSERT INTO prefs VALUES(?,?) ON CONFLICT(user) DO UPDATE SET currency=excluded.currency",
          i.user.id, self.values[0])
        if self.page.startswith("shop:"):
            view = ShopView(i.guild_id, i.user.id, self.page.split(":", 1)[1])
        else:
            view = CartView(i.guild_id, i.user.id)
        await i.response.edit_message(view=view)


def slide_body(slide, cur, guild_id=0):
    info = GROUPS[slide]
    head = f"## {info['emoji']} {info['title']}\n{info['blurb']}\n\n"
    if slide == "platinum":
        price = money(get_price(guild_id, "platinum", cur), cur)
        how = ("is added to you automatically at checkout" if PLATINUM_AUTO_ROLE and platinum_is_free(guild_id)
               else "is given after your order is paid")
        return head + f"✨ The **Platinum** role {how}.\n\n### {price}"
    extra = "\n🧩 Optional add-on systems" if slide == "bot" else ""
    return head + f"🎯 Made around your request{extra}\n\n-# You choose the type in your cart."


class ShopView(SafeView):
    """Karuselė: 💎 Platinum ⬅️ ➡️ 🌐 Website ⬅️ ➡️ 🤖 Bot. Kiekviena skaidrė turi savo mygtukų ID."""

    def __init__(self, guild_id=0, user_id=0, slide="platinum"):
        super().__init__(timeout=None)
        cur, groups = get_currency(user_id), get_cart_groups(guild_id, user_id)
        info, pos = GROUPS[slide], SLIDES.index(slide)
        if user_id:
            last_slide[(guild_id, user_id)] = slide

        def step(delta):
            async def cb(i):
                target = SLIDES[(SLIDES.index(slide) + delta) % len(SLIDES)]
                await i.response.edit_message(view=ShopView(i.guild_id, i.user.id, target))
            return cb

        async def toggle(i):
            if slide in get_cart_groups(i.guild_id, i.user.id):
                cart_drop(i.guild_id, i.user.id, slide)
            else:
                q("INSERT OR IGNORE INTO cart VALUES(?,?,?)", i.guild_id, i.user.id, slide)
            await i.response.edit_message(view=ShopView(i.guild_id, i.user.id, slide))

        async def view_cart(i):
            await i.response.edit_message(view=CartView(i.guild_id, i.user.id))

        added, count = slide in groups, cart_count(groups)
        dots = " ".join("▰▰" if s == slide else "▱▱" for s in SLIDES)
        self.add_item(card(
            text(f"-# {SHOP_NAME}  ›  Shop"),
            text(slide_body(slide, cur, guild_id)),
            line(),
            text(f"-# {dots}   ·   {pos + 1} / {len(SLIDES)}"),
            ui.ActionRow(
                btn(None, f"h4de:shop:prev:{slide}", emoji="⬅️", callback=step(-1)),
                btn("Remove" if added else "Add to cart", f"h4de:shop:add:{slide}",
                    discord.ButtonStyle.secondary if added else discord.ButtonStyle.success,
                    "✅" if added else "➕", toggle),
                btn(None, f"h4de:shop:next:{slide}", emoji="➡️", callback=step(1)),
                btn(f"Cart ({count})" if count else "Cart", "h4de:cart:view",
                    discord.ButtonStyle.primary, "🛒", view_cart)),
            ui.ActionRow(CurrencySelect(cur, f"shop:{slide}")),
            color=info["color"],
        ))


class TypeSelect(ui.Select):
    def __init__(self, group, chosen):
        options = [discord.SelectOption(label=p["short"], value=k, default=k in chosen,
                                        description="Your own idea, describe it in detail"
                                   if k.endswith("_custom") else p["name"])
                   for k, p in PRODUCTS.items() if p["group"] == group]
        super().__init__(custom_id=f"h4de:cart:type:{group}", min_values=1, max_values=len(options),
                         placeholder=f"Choose {GROUPS[group]['title']} type (you can pick more)",
                         options=options)
        self.group = group

    async def callback(self, i):
        cart_set_types(i.guild_id, i.user.id, self.group, self.values)
        await i.response.edit_message(view=CartView(i.guild_id, i.user.id))


async def grant_platinum(i):
    """Duoda Platinum rolę pirkėjui. Grąžina (pavyko, žinutė)."""
    role = get_role(i.guild, "platinum")
    if not role:
        return False, "❌ The Platinum role isn't set up yet. Ask an admin to pick it in `/setup` → Roles."
    if role in i.user.roles:
        return True, f"💎 You already have {role.mention}."
    if role.is_default() or role.managed or role >= i.guild.me.top_role:
        return False, "❌ I can't give the Platinum role (my role must be above it). Ask an admin."
    try:
        await i.user.add_roles(role, reason="H4DE Platinum checkout")
    except discord.HTTPException:
        return False, "❌ I couldn't give the Platinum role. Ask an admin to check my permissions."
    await send_log(i.guild, f"💎 {i.user.mention} received {role.mention} (Platinum checkout).", GOLD)
    return True, f"💎 {role.mention} was added to you automatically. Enjoy!"


class AddonSelect(ui.Select):
    def __init__(self, chosen, guild_id=0, cur="EUR"):
        super().__init__(custom_id="h4de:cart:addons", min_values=0, max_values=len(ADDONS),
                         placeholder="Add-on systems for your bot (optional)",
                         options=[discord.SelectOption(label=label, value=k, emoji=emoji, default=k in chosen,
                                                      description="+" + money(get_price(guild_id, f"addon_{k}", cur), cur))
                                  for k, (label, emoji) in ADDONS.items()])

    async def callback(self, i):
        set_addons(i.guild_id, i.user.id, picked=self.values)
        await i.response.edit_message(view=CartView(i.guild_id, i.user.id))


class AddonModal(SafeModal, title="Other add-on systems"):
    other = ui.TextInput(label="What else should it have?", style=discord.TextStyle.paragraph,
                         required=False, max_length=300, placeholder="e.g. giveaways, levels, applications...")

    def __init__(self, current=""):
        super().__init__()
        self.other.default = current

    async def on_submit(self, i):
        set_addons(i.guild_id, i.user.id, other=self.other.value.strip())
        await i.response.edit_message(view=CartView(i.guild_id, i.user.id))


class CodeApplyModal(SafeModal, title="Discount code"):
    code = ui.TextInput(label="Enter your code", min_length=3, max_length=20)

    async def on_submit(self, i):
        found = find_code(i.guild_id, self.code.value.strip().upper())
        if found:
            q("INSERT OR REPLACE INTO cart_code VALUES(?,?,?)", i.guild_id, i.user.id, found["code"])
            note = f"✅ Code `{found['code']}` applied: **-{found['percent']}%**"
        else:
            note = "❌ That code is invalid or expired."
        await i.response.edit_message(view=CartView(i.guild_id, i.user.id, note=note))


class CartView(SafeView):
    def __init__(self, guild_id=0, user_id=0, note="", full=False):
        super().__init__(timeout=None)
        cur, groups = get_currency(user_id), get_cart_groups(guild_id, user_id)
        if full:  # naudojama tik registruoti visus mygtukus po restarto
            groups = {"platinum": ["platinum"], "website": [], "bot": []}
        flat = [k for chosen in groups.values() for k in chosen]
        ready = bool(groups) and all(chosen for g, chosen in groups.items() if g != "platinum")

        def remover(group):
            async def cb(i):
                cart_drop(i.guild_id, i.user.id, group)
                await i.response.edit_message(view=CartView(i.guild_id, i.user.id))
            return cb

        async def pay(i):
            now = get_cart_groups(i.guild_id, i.user.id)
            if not now:
                return await reply(i, "🛒 Your cart is empty.", GOLD)
            if any(g != "platinum" and not chosen for g, chosen in now.items()):
                return await reply(i, "⚠️ Choose a type for every Website / Bot in your cart first.", GOLD)
            if PLATINUM_AUTO_ROLE and set(now) == {"platinum"} and platinum_is_free(i.guild_id):
                await i.response.defer()
                ok, msg = await grant_platinum(i)
                if ok:
                    cart_drop(i.guild_id, i.user.id, "platinum")
                return await i.edit_original_response(view=CartView(i.guild_id, i.user.id, note=msg))
            await i.response.edit_message(view=MethodView())

        async def discount(i):
            if cart_code(i.guild_id, i.user.id):
                drop_code(i.guild_id, i.user.id)
                return await i.response.edit_message(view=CartView(i.guild_id, i.user.id))
            await i.response.send_modal(CodeApplyModal())

        async def other_addon(i):
            await i.response.send_modal(AddonModal(get_addons(i.guild_id, i.user.id)[1]))

        async def clear(i):
            clear_cart(i.guild_id, i.user.id)
            await i.response.edit_message(view=CartView(i.guild_id, i.user.id))

        async def back(i):
            slide = last_slide.get((i.guild_id, i.user.id), "platinum")
            await i.response.edit_message(view=ShopView(i.guild_id, i.user.id, slide))

        count = f" ({cart_count(groups)})" if groups else ""
        items = [text(title("Cart", f"🛒 Your cart{count}", note)), line()]
        if not groups and not note:
            items.append(text("*Your cart is empty. Go back to the shop and add something.*"))
        for group, chosen in groups.items():
            info = GROUPS[group]
            if group == "platinum":
                detail = f"**{cart_total(guild_id, chosen, cur)}**"
                if PLATINUM_AUTO_ROLE and platinum_is_free(guild_id):
                    detail += "\n-# The role is added automatically"
            elif chosen:
                detail = f"{', '.join(PRODUCTS[k]['short'] for k in chosen)} · **{cart_total(guild_id, chosen, cur)}**"
            else:
                detail = "⚠️ *Choose a type below*"
            items.append(ui.Section(
                f"### {info['emoji']} {info['title']}\n{detail}",
                accessory=btn("Remove", f"h4de:cart:rm:{group}", discord.ButtonStyle.danger, "✖️",
                              remover(group))))
            if group != "platinum":
                items.append(ui.ActionRow(TypeSelect(group, chosen)))
        if "bot" in groups:
            picked, other = get_addons(guild_id, user_id)
            shown = discord.utils.escape_markdown(other) if other else "*nothing written*"
            items += [line(), ui.ActionRow(AddonSelect(picked, guild_id, cur)),
                      ui.Section(f"**Other add-ons:** {shown}", accessory=btn(
                          "Write", "h4de:cart:other", emoji="✏️", callback=other_addon))]
        if groups:
            extra = get_addons(guild_id, user_id)[0] if "bot" in groups else []
            code = cart_code(guild_id, user_id)
            items += [line(), ui.Section(
                f"**🏷️ {code[0]}** · -{code[1]}%" if code else "**🏷️ Have a discount code?**",
                accessory=btn("Remove code" if code else "Apply code", "h4de:cart:code",
                              discord.ButtonStyle.secondary, callback=discount))]
            before = cart_total(guild_id, flat, cur, extra)
            after = price_text(guild_id, flat, cur, extra, code)
            if after != before:
                saved = cart_amount(guild_id, flat, cur, extra) * code[1] / 100
                summary = (f"-# Subtotal ~~{before}~~  ·  you save {money(round(saved, 2), cur)}\n"
                           f"## {after}")
            else:
                summary = f"-# TOTAL\n## {before}"
            items.append(text(summary))
        items.append(ui.ActionRow(CurrencySelect(cur, "cart")))
        items.append(ui.ActionRow(
            btn("Proceed", "h4de:cart:pay", discord.ButtonStyle.success, "💳", pay, not ready),
            btn("Clear", "h4de:cart:clear", discord.ButtonStyle.danger, "🗑️", clear, not groups),
            btn("Back to shop", "h4de:cart:back", discord.ButtonStyle.secondary, "↩️", back)))
        self.add_item(card(*items, color=GOLD if note else COLOR))


METHODS = {  # raktas -> (mygtukas, emoji, paaiškinimas)
    "form": ("Fill a form", "📝", "answer a few questions"),
    "file": ("Upload a file", "📎", "attach your own brief, pictures or examples"),
    "chat": ("Explain in ticket", "💬", "short summary now, talk with the manager in the ticket"),
}


class MethodView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)

        def choose(method):
            async def cb(i):
                if not get_cart(i.guild_id, i.user.id):
                    return await reply(i, "🛒 Your cart is empty.", GOLD)
                await i.response.send_modal(OrderModal(i.guild_id, i.user.id, method))
            return cb

        async def back(i):
            await i.response.edit_message(view=CartView(i.guild_id, i.user.id))

        items = [text(title("Checkout", "✏️ Tell us what you need", "Pick the way that suits you.")), line()]
        for key, (label, emoji, info) in METHODS.items():
            items.append(ui.Section(f"**{emoji} {label}**\n-# {info.capitalize()}", accessory=btn(
                "Choose", f"h4de:order:{key}", discord.ButtonStyle.primary, callback=choose(key))))
        items += [line(), ui.ActionRow(btn("Back to cart", "h4de:order:back", emoji="↩️", callback=back))]
        self.add_item(card(*items))


class OrderModal(SafeModal, title="Order details"):
    def __init__(self, guild_id=0, user_id=0, method="form"):
        super().__init__()
        self.method = method
        cart = get_cart(guild_id, user_id)
        custom = any(k.endswith("_custom") for k in cart)
        draft = one("SELECT * FROM drafts WHERE guild=? AND user=?", guild_id, user_id)
        saved = dict(draft) if draft else {}  # tai, ką žmogus rašė praeitą kartą
        para = discord.TextStyle.paragraph

        def field(label, key, **kw):
            item = ui.TextInput(default=saved.get(key) or None, **kw)
            self.add_item(ui.Label(text=label, component=item))
            return item

        self.link = field("Your Discord server invite", "link",
                          placeholder="https://discord.gg/...", max_length=100)
        self.info = self.upload = None
        if method == "form":
            self.info = field("About your server", "info", style=para, max_length=800,
                              placeholder="Theme, member count, language...")
        hint = ("Custom: describe every feature, how it works, examples" if custom else
                "Short summary, details in the ticket" if method == "chat" else "What exactly do you need?")
        self.need = field("Describe your custom idea in detail" if custom else "What do you need?",
                          "need", style=para, max_length=1400, placeholder=hint,
                          min_length=CUSTOM_MIN_CHARS if custom else None)
        if method == "file":
            self.upload = ui.FileUpload(min_values=1, max_values=3)
            self.add_item(ui.Label(text="Your brief, pictures or examples", component=self.upload))
        self.deadline = field("Deadline (optional)", "deadline", required=False, max_length=80,
                              placeholder="e.g. within 1 week")

    async def on_submit(self, i):
        info = self.info.value if self.info else ""
        if not info:  # nepametam anksčiau formoje rašyto teksto
            old = one("SELECT info FROM drafts WHERE guild=? AND user=?", i.guild_id, i.user.id)
            saved_info = old["info"] if old else ""
        else:
            saved_info = info
        q("INSERT OR REPLACE INTO drafts VALUES(?,?,?,?,?,?)", i.guild_id, i.user.id,
          self.link.value, saved_info, self.need.value, self.deadline.value)
        if not INVITE_RE.search(self.link.value):
            return await reply(i, "❌ That is not a Discord invite link. Press the button again, "
                                  "your answers are saved.", RED)
        groups = get_cart_groups(i.guild_id, i.user.id)
        cart = get_cart(i.guild_id, i.user.id)
        if not cart:
            return await reply(i, "🛒 Your cart is empty.", GOLD)
        if any(g != "platinum" and not chosen for g, chosen in groups.items()):
            return await reply(i, "⚠️ Choose a type for every Website / Bot in your cart first.", GOLD)
        if any(k.endswith("_custom") for k in cart) and len(self.need.value.strip()) < CUSTOM_MIN_CHARS:
            return await reply(i, f"✏️ Custom orders need at least **{CUSTOM_MIN_CHARS}** characters. "
                                  "Press the button again, your answers are saved.", GOLD)
        uploads = self.upload.values if self.upload else []
        if any(a.size > i.guild.filesize_limit for a in uploads):
            return await reply(i, "❌ The file is too big for this server.", RED)
        await i.response.defer()  # be naujos žinutės, vėliau redaguojam esamą
        cur = get_currency(i.user.id)
        extra = get_addons(i.guild_id, i.user.id)[0] if "bot" in groups else []
        price = f"**Total: {cart_total(i.guild_id, cart, cur, extra)}**"
        applied = one("SELECT code FROM cart_code WHERE guild=? AND user=?", i.guild_id, i.user.id)
        code = applied["code"] if applied else None
        if code:  # panaudojimas rezervuojamas iš karto, kad neviršytų limito
            pct = store.use_code(code) if main_guild(i.guild_id) else None
            if pct is None:
                drop_code(i.guild_id, i.user.id)
                return await reply(i, "❌ Your discount code is no longer valid and was removed. "
                                      "Your cart is saved, choose again.", RED)
            price = (f"Code `{code}` (-{pct}%)\n"
                     f"**Total: {price_text(i.guild_id, cart, cur, extra, (code, pct))}** "
                     f"(was {cart_total(i.guild_id, cart, cur, extra)})")
        esc = discord.utils.escape_markdown
        lines = "\n".join(
            f"• {PRODUCTS[k]['name']} · "
            + ("custom quote" if k.endswith("_custom") else money(get_price(i.guild_id, k, cur), cur))
            for k in cart)
        head = f"### 🛒 Items\n{lines}\n{price}\n\n### 🌐 Server\n{self.link.value.strip()[:100]}\n"
        if self.deadline.value:
            head += f"⏰ **Deadline:** {esc(self.deadline.value)}\n"
        if "bot" in groups:
            picked, other = get_addons(i.guild_id, i.user.id)
            if picked:
                head += "🧩 **Add-ons:** " + ", ".join(
                    f"{ADDONS[k][0]} ({money(get_price(i.guild_id, f'addon_{k}', cur), cur)})"
                    for k in picked) + "\n"
            if other:
                head += f"➕ **Other add-ons:** {esc(other)}\n"
        label, emoji, _ = METHODS[self.method]
        head += f"{emoji} **Brief:** {label}\n"
        details = (f"### 📝 About\n{esc(info)}\n\n" if info else "") + f"### 🎯 Needed\n{esc(self.need.value)}"
        chat = self.method == "chat"
        foot = "" if chat else "\n\n-# To write here, press Request talk permission."
        body = head + details[:3600 - len(head) - len(foot)] + foot
        channel = None
        try:
            channel, error = await open_ticket(i.guild, i.user, "order", body, can_talk=chat)
        finally:
            if code and not channel:
                store.release_code(code)
        if error:
            return await reply(i, error, RED)
        clear_cart(i.guild_id, i.user.id)
        note = ""
        if uploads:
            try:
                await channel.send(f"📎 Brief from <@{i.user.id}>",
                                   files=[await a.to_file() for a in uploads])
            except discord.HTTPException as e:
                log.warning("Brief failas: %s", e)
                note += "\n⚠️ Your file could not be attached, please send it in the ticket."
        if PLATINUM_AUTO_ROLE and "platinum" in cart and platinum_is_free(i.guild_id):
            ok, msg = await grant_platinum(i)
            note += f"\n{msg}"
            await channel.send(view=simple(msg, GOLD if ok else RED))
        done = ui.LayoutView(timeout=None)
        done.add_item(card(
            text(title("Checkout", "💜 Thank you for your order!", f"Your order ticket: {channel.mention}{note}")),
            ui.ActionRow(ui.Button(label="Open ticket", url=channel.jump_url, emoji="🎫")),
            color=GREEN))
        await i.edit_original_response(view=done)


class ShopPanel(SafeView):
    def __init__(self, guild_id=0):
        super().__init__(timeout=None)

        async def browse(i):
            await i.response.send_message(view=ShopView(i.guild_id, i.user.id), ephemeral=True)

        self.add_item(card(
            hero(title("Shop", "🛍️ Build your order", "Browse, add to cart, checkout."), guild_icon(guild_id)),
            line(),
            text("\n".join(f"**{g['emoji']} {g['title']}**\n-# {g['blurb']}" for g in GROUPS.values())),
            line(),
            ui.ActionRow(btn("Browse shop", "h4de:browse", discord.ButtonStyle.success, "🛍️", browse)),
        ))


# ───────────────────────────── AUTOMOD ────────────────────────────────
recent = defaultdict(lambda: deque(maxlen=6))


def automod_reason(content, mention_count=0):
    if INVITE_RE.search(content):
        return "Invite link"
    if mention_count >= 6 or content.count("<@") >= 6:
        return "Mass mention"
    letters = [c for c in content if c.isalpha()]
    if len(letters) >= 20 and sum(c.isupper() for c in letters) / len(letters) > 0.8:
        return "Too many CAPS"
    return None


# ───────────────────────────── TEST SKYDELIS ──────────────────────────
class ModTestModal(SafeModal, title="Moderation test"):
    sample = ui.TextInput(label="Type a message to check", style=discord.TextStyle.paragraph, max_length=1000)

    async def on_submit(self, i):
        reason = automod_reason(self.sample.value)
        await reply(i, f"🛡️ Would be **deleted**: {reason}" if reason else "✅ Message would be **allowed**.",
                    RED if reason else GREEN)


class TestPanel(SafeView):
    """Viskas čia tik peržiūra: nieko nebaudžia ir nekuria."""

    def __init__(self):
        super().__init__(timeout=None)

        def test_btn(label, key, emoji, fn):
            async def cb(i):
                if not is_staff(i.user):
                    return await reply(i, "❌ Staff only.", RED)
                await fn(i)
            return btn(label, f"h4de:test:{key}", emoji=emoji, callback=cb)

        async def ticket(i):
            await i.response.send_message(view=preview_ticket(i.user, False), ephemeral=True)

        async def order(i):
            await i.response.send_message(view=preview_ticket(i.user, True), ephemeral=True)

        async def talk(i):
            await i.response.send_message(
                view=disabled(TalkRequest(f"{i.user.mention} requests permission to talk.")), ephemeral=True)

        async def captcha(i):
            await start_captcha(i, test=True)

        async def mod(i):
            await i.response.send_modal(ModTestModal())

        async def punish_preview(i):
            await reply(i, f"## 🔨 Preview (nothing happened)\n⚠️ {i.user.mention} was warned\n"
                           f"🔇 {i.user.mention} was timed out for 10 min\n👢 Kick · 🔨 Ban look the same in logs",
                        GOLD)

        async def rating(i):
            await i.response.send_message(view=disabled(StickyView(i.guild_id)), ephemeral=True)

        async def shop(i):
            await i.response.send_message(view=ShopView(i.guild_id, i.user.id), ephemeral=True)

        self.add_item(card(
            text(title("Admin", "🧪 Test panel", "Previews only. Nobody gets punished.")),
            line(), text("**Tickets**"),
            ui.ActionRow(test_btn("Ticket", "ticket", "🎫", ticket), test_btn("Order ticket", "order", "🛒", order),
                         test_btn("Talk request", "talk", "🗣️", talk), test_btn("Rating", "rating", "⭐", rating)),
            text("**Moderation and security**"),
            ui.ActionRow(test_btn("Automod", "mod", "🛡️", mod),
                         test_btn("Punishments", "punish", "🔨", punish_preview),
                         test_btn("Captcha", "captcha", "🔐", captcha), test_btn("Shop", "shop", "🛍️", shop)),
        ))


def disabled(view):
    for item in view.walk_children():
        if isinstance(item, ui.DynamicItem):
            item.item.disabled = True
        elif isinstance(item, ui.Button):
            item.disabled = True
    return view


def preview_ticket(user, order):
    label = "Order" if order else "Bug report"
    body = ("**Items:**\n• H4DE Platinum\n**Total: 0 €**\n\n**Server:** https://discord.gg/example" if order
            else "**Subject:** Example\n\nThis is how a ticket looks.")
    view = TicketCard(title("Ticket #0000 (preview)", f"🎫 {label}", f"👤 {user.mention}"), body, order=order)
    return disabled(view)


# ───────────────────────────── VALDYMO SKYDELIS ───────────────────────
def make_panel(kind, guild_id):
    if kind == "tickets":
        return TicketPanel(guild_id)
    if kind == "reviews":
        return StickyView(guild_id)
    return VerifyPanel(guild_id) if kind == "verify" else ShopPanel(guild_id)


async def send_panel(channel, kind):
    if kind == "reviews":  # review panelė visada tik viena
        await move_sticky(channel)
    else:
        await channel.send(view=make_panel(kind, channel.guild.id))


async def build_server(i):
    """Sukuria trūkstamas roles ir kanalus, sutvarko teises."""
    await i.response.defer(ephemeral=True, thinking=True)
    g = i.guild
    roles = {}
    for key, (name, _) in ROLES.items():
        roles[key] = get_role(g, key) or await g.create_role(
            name=name, mentionable=key in ("support", "manager"),
            **({"colour": GOLD} if key == "platinum" else {}))
        set_role(g, key, roles[key])
    P = discord.PermissionOverwrite
    team = (roles["support"], roles["manager"])
    bot = P(view_channel=True, send_messages=True, attach_files=True, read_message_history=True)
    open_ro = {g.default_role: P(view_channel=True, send_messages=False), g.me: bot}
    member_ro = {g.default_role: P(view_channel=False), g.me: bot,
                 roles["verified"]: P(view_channel=True, send_messages=False),
                 **{r: P(view_channel=True, send_messages=True) for r in team}}
    private = {g.default_role: P(view_channel=False), g.me: bot, **{r: P(view_channel=True) for r in team}}

    reviews = {**member_ro, roles["verified"]: P(view_channel=True, send_messages=True,
                                                 read_message_history=True)}

    async def fix(channel, perms):
        for target, overwrite in perms.items():
            await channel.set_permissions(target, overwrite=overwrite)

    public = (discord.utils.get(g.categories, name=CATEGORY_PUBLIC)
              or await g.create_category(CATEGORY_PUBLIC))
    tickets = discord.utils.get(g.categories, name=CATEGORY_TICKETS)
    if tickets:
        await fix(tickets, private)
    else:
        await g.create_category(CATEGORY_TICKETS, overwrites=private)

    for name, perms in ((CH_WELCOME, open_ro), (CH_VERIFY, open_ro), (CH_SHOP, member_ro),
                        (CH_TICKETS, member_ro), (CH_REVIEWS, reviews), (CH_LOGS, private)):
        channel = discord.utils.get(public.text_channels, name=name)
        if channel:
            await fix(channel, perms)
            continue
        channel = await public.create_text_channel(name, overwrites=perms)
        if name in PANELS and name != CH_REVIEWS:
            await channel.send(view=make_panel(name, g.id))
    channel = discord.utils.get(g.text_channels, name=CH_REVIEWS)
    if channel:
        await move_sticky(channel)
    await reply(i, "✅ Serveris sutvarkytas.", GREEN)


class CodeModal(SafeModal, title="Naujas nuolaidos kodas"):
    code = ui.TextInput(label="Kodas (raidės ir skaičiai)", min_length=3, max_length=20)
    percent = ui.TextInput(label="Nuolaida % (1-100)", max_length=3)
    uses = ui.TextInput(label="Panaudojimų limitas (0 = be ribų)", default="0", max_length=6)
    days = ui.TextInput(label="Galioja dienų (0 = neribotai)", default="0", max_length=4)

    async def on_submit(self, i):
        code = self.code.value.strip().upper()
        try:
            pct, uses, days = int(self.percent.value), int(self.uses.value), int(self.days.value)
        except ValueError:
            pct = uses = days = -1
        if not re.fullmatch(r"[A-Z0-9_-]{3,20}", code) or not 1 <= pct <= 100 or uses < 0 or days < 0:
            return await reply(i, "❌ Neteisingai užpildyta.", RED)
        if not main_guild(i.guild_id):
            return await reply(i, "❌ Tik pagrindiniame serveryje.", RED)
        store.create_code(code, pct, uses, days)
        await i.response.edit_message(view=AdminView(i.guild, "codes", f"✅ Sukurtas `{code}` (-{pct}%)"))


class PriceModal(SafeModal, title="Keisti kainą"):
    def __init__(self, guild_id, item):
        super().__init__(title=price_items()[item][:45])
        self.item, self.fields = item, {}
        for cur, sign in CURRENCIES.items():
            box = ui.TextInput(default=f"{get_price(guild_id, item, cur):g}", max_length=9)
            self.fields[cur] = box
            self.add_item(ui.Label(text=f"Kaina {cur} ({sign})", component=box))

    async def on_submit(self, i):
        try:
            values = {c: round(float(f.value.strip().replace(",", ".")), 2) for c, f in self.fields.items()}
        except ValueError:
            values = {}
        if not values or not all(0 <= v <= 100000 for v in values.values()):
            return await reply(i, "❌ Įrašyk skaičius nuo 0 iki 100000.", RED)
        if not main_guild(i.guild_id):
            return await reply(i, "❌ Tik pagrindiniame serveryje.", RED)
        store.set_prices(self.item, values["EUR"], values["USD"], values["GBP"])
        load_prices()
        shown = " · ".join(money(v, c) for c, v in values.items())
        await i.response.edit_message(view=AdminView(i.guild, "prices", f"✅ {price_items()[self.item]}: {shown}"))
        await send_log(i.guild, f"💰 {i.user.mention} pakeitė kainą: **{price_items()[self.item]}** → {shown}", GOLD)


ADMIN_PAGES = {  # puslapis -> (emoji, pavadinimas, aprašymas)
    "prices": ("💰", "Kainos", "Produktai, add-on sistemos ir hosting"),
    "codes": ("🏷️", "Nuolaidos", "Kodai, limitai, galiojimas"),
    "roles": ("🎭", "Rolės", "Verified, Support, Manager, Platinum"),
    "people": ("👥", "Komanda", "Duoti arba nuimti roles"),
    "panels": ("📨", "Panelės", "Verify, tickets, shop, reviews"),
    "mod": ("🛡️", "Moderacija", "Warn, timeout, kick, ban"),
    "channel": ("💬", "Šis kanalas", "Purge, slowmode, lock"),
}
MOD_PERMS = ("moderate_members", "kick_members", "ban_members")
CHANNEL_PERMS = ("manage_messages", "manage_channels")


def has_perm(i, *names):
    """Ar turi bent vieną iš šių teisių (kanale, kuriame spaudžia)."""
    return i.permissions.administrator or any(getattr(i.permissions, n) for n in names)


def can_open(i, page):
    if page == "home":
        return is_staff(i.user) or has_perm(i, *MOD_PERMS, *CHANNEL_PERMS)
    if page == "mod":
        return has_perm(i, *MOD_PERMS)
    if page == "channel":
        return has_perm(i, *CHANNEL_PERMS)
    return i.permissions.administrator


class ReasonModal(SafeModal, title="Moderacija"):
    def __init__(self, action, member):
        super().__init__(title=f"{ACTIONS[action][0]}: {member.display_name}"[:45])
        self.action, self.member, self.minutes = action, member, None
        if action == "timeout":
            self.minutes = ui.TextInput(default="10", max_length=5)
            self.add_item(ui.Label(text="Minutės (1-40320)", component=self.minutes))
        self.reason = ui.TextInput(required=False, max_length=300)
        self.add_item(ui.Label(text="Priežastis", component=self.reason))

    async def on_submit(self, i):
        minutes = 0
        if self.minutes:
            try:
                minutes = int(self.minutes.value)
            except ValueError:
                minutes = 0
            if not 1 <= minutes <= 40320:
                return await reply(i, "❌ Minutės turi būti nuo 1 iki 40320.", RED)
        await moderate(i, self.action, self.member, self.reason.value.strip() or "No reason", minutes)


ACTIONS = {  # raktas -> (mygtukas, emoji, reikalinga teisė)
    "warn": ("Warn", "⚠️", "moderate_members"),
    "timeout": ("Timeout", "🔇", "moderate_members"),
    "untimeout": ("Untimeout", "🔊", "moderate_members"),
    "kick": ("Kick", "👢", "kick_members"),
    "ban": ("Ban", "🔨", "ban_members"),
    "clear": ("Išvalyti įspėjimus", "🧹", "moderate_members"),
}


def cant_punish(i, member):
    if member == i.user or member == i.guild.owner or member == i.guild.me:
        return "❌ Šio nario bausti negalima."
    if i.user != i.guild.owner and member.top_role >= i.user.top_role:
        return "❌ Jo rolė lygi tavo rolei arba aukštesnė."
    if member.top_role >= i.guild.me.top_role:
        return "❌ Jo rolė aukštesnė už boto rolę."
    return None


async def moderate(i, action, member, reason="No reason", minutes=0):
    label, _, perm = ACTIONS[action]
    if not has_perm(i, perm):
        return await reply(i, "❌ Neturi teisės šiam veiksmui.", RED)
    error = cant_punish(i, member)
    if error:
        return await reply(i, error, RED)
    await i.response.defer()
    verb = {"warn": "warned", "timeout": f"timed out ({minutes} min)", "kick": "kicked", "ban": "banned"}.get(action)
    if verb:
        await safe_dm(member, view=simple(title(
            "Moderation", f"⚠️ You were {verb}", f"Server: **{i.guild.name}**\n**Reason:** {reason}"), RED))
    if action == "warn":
        q("INSERT INTO warns(guild,user,mod,reason,created) VALUES(?,?,?,?,?)",
          i.guild.id, member.id, i.user.id, reason[:300], int(time.time()))
        await escalate(member)
    elif action == "timeout":
        await member.timeout(timedelta(minutes=minutes), reason=reason)
    elif action == "untimeout":
        await member.timeout(None)
    elif action == "kick":
        await member.kick(reason=reason)
    elif action == "ban":
        await member.ban(reason=reason)
    elif action == "clear":
        q("DELETE FROM warns WHERE guild=? AND user=?", i.guild.id, member.id)
    done = f"{ACTIONS[action][1]} **{label}** · {member.mention}"
    await send_log(i.guild, f"{done}\n🛡️ {i.user.mention}\n📝 {reason}", GOLD)
    await i.edit_original_response(view=AdminView(i.guild, "mod", f"✅ {done}", i.user, member))


async def escalate(member):
    """Surinkus tam tikrą įspėjimų skaičių narys nutildomas automatiškai."""
    g = member.guild
    count = one("SELECT COUNT(*) c FROM warns WHERE guild=? AND user=?", g.id, member.id)["c"]
    minutes = WARN_TIMEOUTS.get(count)
    if not minutes:
        return
    try:
        await member.timeout(timedelta(minutes=minutes), reason=f"{count} warnings")
    except discord.HTTPException as e:
        return log.warning("Auto timeout: %s", e)
    await send_log(g, f"🔇 {member.mention} timed out for {minutes} min ({count} warnings)", GOLD)


class AdminView(SafeView):
    def __init__(self, guild, page="home", note="", viewer=None, target=None):
        super().__init__(timeout=900)
        self.picked, self.page, self.viewer, self.target = {}, page, viewer, target
        emoji, title, about = ADMIN_PAGES.get(page, ("⚙️", "Valdymo skydelis", "Viskas vienoje vietoje"))
        items = [text(f"-# {SHOP_NAME} · /setup\n## {emoji} {title}\n-# {about}")]
        if note:
            items.append(text(f"> {note}"))
        items.append(line())
        items += getattr(self, f"page_{page}")(guild)
        if page != "home":
            items += [line(), ui.ActionRow(self.button("Atgal į meniu", "back", self.go("home"), "↩️"))]
        self.add_item(card(*items))

    async def interaction_check(self, i):
        if can_open(i, self.page):
            return True
        await reply(i, "❌ Neturi teisės.", RED)
        return False

    def button(self, label, cid, cb, emoji=None, style=discord.ButtonStyle.secondary):
        return btn(label, f"adm:{cid}", style, emoji, cb)

    def go(self, page):
        async def cb(i):
            if not can_open(i, page):
                return await reply(i, "❌ Neturi teisės.", RED)
            await i.response.edit_message(view=AdminView(i.guild, page, viewer=i.user))
        return cb

    def pick(self, name, select):
        async def cb(i):
            self.picked[name] = select.values
            await i.response.defer()
        select.callback = cb
        return ui.ActionRow(select)

    def page_home(self, g):
        codes = len(store.codes()) if main_guild(g.id) else 0
        items = [text(f"📂 Atviri ticketai **{open_count(g.id)}**  ·  🏷️ Kodai **{codes}**\n{rep_summary(g.id)}"),
                 line()]
        perms = self.viewer.guild_permissions if self.viewer else discord.Permissions.all()
        admin = perms.administrator
        visible = {"mod": admin or any(getattr(perms, n) for n in MOD_PERMS),
                   "channel": admin or any(getattr(perms, n) for n in CHANNEL_PERMS)}
        for page, (emoji, name, about) in ADMIN_PAGES.items():
            if visible.get(page, admin):
                items.append(ui.Section(f"**{emoji} {name}**\n-# {about}",
                                        accessory=self.button("Atidaryti", page, self.go(page))))

        def private(make, admin_only=False):
            async def cb(i):
                if admin_only and not i.permissions.administrator:
                    return await reply(i, "❌ Tik administratoriui.", RED)
                await i.response.send_message(view=make(i), ephemeral=True)
            return cb

        row = [self.button("Shop", "shop", private(lambda i: ShopView(i.guild_id, i.user.id)), "🛍️")]
        if admin:
            row += [self.button("Testai", "test", private(lambda i: TestPanel(), True), "🧪"),
                    self.button("Ištrinti repus", "wipe", private(lambda i: WipeConfirm(), True), "🗑️",
                                discord.ButtonStyle.danger),
                    self.button("Sutvarkyti serverį", "build", build_server, "🛠️", discord.ButtonStyle.success)]
        items += [line(), ui.ActionRow(*row)]
        return items

    def page_mod(self, g):
        member = self.target
        select = ui.UserSelect(placeholder="Pasirink narį", default_values=[member] if member else [])

        async def chosen(i):
            picked = select.values[0]
            if not isinstance(picked, discord.Member):
                return await reply(i, "❌ Šio žmogaus serveryje nėra.", RED)
            await i.response.edit_message(view=AdminView(i.guild, "mod", viewer=i.user, target=picked))

        select.callback = chosen
        items = [ui.ActionRow(select)]
        if not member:
            return items + [text("-# Pasirinkus narį atsiras veiksmai ir jo įspėjimai.")]

        def act(key):
            async def cb(i):
                if not has_perm(i, ACTIONS[key][2]):
                    return await reply(i, "❌ Neturi teisės šiam veiksmui.", RED)
                if key in ("untimeout", "clear"):
                    return await moderate(i, key, member)
                await i.response.send_modal(ReasonModal(key, member))
            return cb

        rows = many("SELECT * FROM warns WHERE guild=? AND user=? ORDER BY id DESC LIMIT 5", g.id, member.id)
        listing = "\n".join(f"<t:{r['created']}:d> · {r['reason'][:100]}" for r in rows) or "✅ Įspėjimų nėra."
        items.append(text(f"**{member.mention}**\n{listing}"))
        for keys in (("warn", "timeout", "untimeout"), ("kick", "ban", "clear")):
            items.append(ui.ActionRow(*[self.button(ACTIONS[k][0], k, act(k), ACTIONS[k][1]) for k in keys]))
        if rows:
            remove = ui.Select(placeholder="Ištrinti vieną įspėjimą", options=[
                discord.SelectOption(label=r["reason"][:90] or "-", value=str(r["id"])) for r in rows])

            async def unwarn(i):
                if not has_perm(i, "moderate_members"):
                    return await reply(i, "❌ Neturi teisės.", RED)
                q("DELETE FROM warns WHERE guild=? AND id=?", i.guild_id, int(remove.values[0]))
                await i.response.edit_message(
                    view=AdminView(i.guild, "mod", "🗑️ Įspėjimas ištrintas.", i.user, member))

            remove.callback = unwarn
            items.append(ui.ActionRow(remove))
        return items

    def page_channel(self, g):
        def choose(placeholder, options, perm, action):
            select = ui.Select(placeholder=placeholder, options=[
                discord.SelectOption(label=label, value=str(v)) for label, v in options])

            async def cb(i):
                if not has_perm(i, perm):
                    return await reply(i, "❌ Neturi teisės.", RED)
                await action(i, int(select.values[0]))

            select.callback = cb
            return ui.ActionRow(select)

        async def purge(i, amount):
            await i.response.defer(ephemeral=True, thinking=True)
            deleted = await i.channel.purge(limit=amount)
            await reply(i, f"🧹 Ištrinta žinučių: {len(deleted)}", GREEN)

        async def slow(i, seconds):
            await i.channel.edit(slowmode_delay=seconds)
            await reply(i, f"🐢 Slowmode: {seconds}s", GREEN)

        def lock(locked):
            async def cb(i):
                if not has_perm(i, "manage_channels"):
                    return await reply(i, "❌ Neturi teisės.", RED)
                await set_lock(i, locked)
            return cb

        return [text("Veiksmai taikomi kanalui, kuriame atidarei `/setup`."),
                choose("🧹 Ištrinti žinutes", [(f"{n} žinučių", n) for n in (5, 10, 25, 50, 100, 200)],
                       "manage_messages", purge),
                choose("🐢 Slowmode", [("Išjungti", 0), ("5 s", 5), ("10 s", 10), ("30 s", 30),
                                      ("1 min", 60), ("5 min", 300)], "manage_channels", slow),
                ui.ActionRow(self.button("Užrakinti", "lock", lock(True), "🔒", discord.ButtonStyle.danger),
                             self.button("Atrakinti", "unlock", lock(False), "🔓", discord.ButtonStyle.success))]

    def page_prices(self, g):
        def row(key, name):
            prices = "  ·  ".join(money(get_price(g.id, key, c), c) for c in CURRENCIES)
            return f"{name} — **{prices}**"

        names = price_items()
        products = [row(k, n) for k, n in names.items() if k in PRODUCTS]
        addons = [row(k, n.removeprefix("Add-on · ")) for k, n in names.items() if k.startswith("addon_")]
        select = ui.Select(placeholder="Kurią kainą keisti?",
                           options=[discord.SelectOption(label=n, value=k) for k, n in names.items()])

        async def edit(i):
            await i.response.send_modal(PriceModal(i.guild_id, select.values[0]))

        select.callback = edit
        return [text("### 🛍️ Produktai\n" + "\n".join(products)),
                text("### 🧩 Add-on sistemos\n" + "\n".join(addons)),
                text(f"### 🖥️ Hosting\n{row('hosting', names['hosting'])}\n"
                     "-# Custom užsakymų kaina sutariama tickete."),
                ui.ActionRow(select)]

    def page_roles(self, g):
        items = []
        for key, (_, label) in ROLES.items():
            current = get_role(g, key)
            select = ui.RoleSelect(placeholder=label, default_values=[current] if current else [])

            async def cb(i, key=key, select=select, label=label):
                role = select.values[0]
                error = bad_role(i, role, key)
                if not error:
                    set_role(i.guild, key, role)
                note = error or f"✅ {label}: {role.mention}. Dabar spausk „Sukurti / sutvarkyti serverį“."
                await i.response.edit_message(view=AdminView(i.guild, "roles", note))

            select.callback = cb
            items += [text(f"**{label}**"), ui.ActionRow(select)]
        return items

    def page_people(self, g):
        users = ui.UserSelect(placeholder="Pasirink žmones", max_values=10)
        kind = ui.Select(placeholder="Pasirink rolę", options=[
            discord.SelectOption(label=label, value=k) for k, (_, label) in ROLES.items()])

        def change(give):
            async def cb(i):
                members, key = self.picked.get("users"), self.picked.get("role")
                if not members or not key:
                    return await reply(i, "Pirma pasirink žmones ir rolę.", GOLD)
                role = get_role(i.guild, key[0])
                error = "❌ Rolė nesukurta." if not role else bad_role(i, role, key[0])
                if error:
                    return await reply(i, error, RED)
                await i.response.defer(ephemeral=True, thinking=True)
                done = [m for m in members if isinstance(m, discord.Member)]
                for m in done:
                    await (m.add_roles if give else m.remove_roles)(role, reason=f"/setup: {i.user}")
                msg = f"{role.mention} {'duota' if give else 'nuimta'}: {', '.join(m.mention for m in done)}"
                await reply(i, f"✅ {msg}", GREEN)
                await send_log(i.guild, f"👥 {i.user.mention}: {msg}")
            return cb

        team = []
        for key in ("support", "manager"):
            role = get_role(g, key)
            names = ", ".join(m.mention for m in role.members[:20]) if role else "rolė nesukurta"
            team.append(f"**{ROLES[key][1]}:** {names or 'nėra'}")
        return [text("\n".join(team)), self.pick("users", users), self.pick("role", kind),
                ui.ActionRow(self.button("Duoti", "give", change(True), "➕", discord.ButtonStyle.success),
                             self.button("Nuimti", "take", change(False), "➖", discord.ButtonStyle.danger))]

    def page_panels(self, g):
        kind = ui.Select(placeholder="Kurią panelę?", options=[discord.SelectOption(label=p) for p in PANELS])
        where = ui.ChannelSelect(placeholder="Į kurį kanalą?", channel_types=[discord.ChannelType.text])

        async def send(i):
            what, chosen = self.picked.get("kind"), self.picked.get("channel")
            if not what or not chosen:
                return await reply(i, "Pasirink panelę ir kanalą.", GOLD)
            await i.response.defer(ephemeral=True, thinking=True)
            channel = chosen[0].resolve() or await chosen[0].fetch()
            await send_panel(channel, what[0])
            await reply(i, f"✅ Išsiųsta į {channel.mention}", GREEN)

        return [self.pick("kind", kind), self.pick("channel", where),
                ui.ActionRow(self.button("Išsiųsti", "send", send, "📨", discord.ButtonStyle.success))]

    def page_codes(self, g):
        rows = store.codes()[:25] if main_guild(g.id) else []
        listing = "\n".join(
            f"`{r['code']}` -{r['percent']}% · panaudota {r['uses']}/{r['max_uses'] or '∞'} · "
            + (f"iki <t:{r['expires']}:d>" if r["expires"] else "neribotai") for r in rows)

        async def new(i):
            await i.response.send_modal(CodeModal())

        items = [text(listing or "*Kodų dar nėra.*"),
                 ui.ActionRow(self.button("Naujas kodas", "new", new, "➕", discord.ButtonStyle.success))]
        if rows:
            delete = ui.Select(placeholder="Ištrinti kodą",
                               options=[discord.SelectOption(label=r["code"]) for r in rows])

            async def remove(i):
                if main_guild(i.guild_id):
                    store.delete_code(delete.values[0])
                await i.response.edit_message(view=AdminView(i.guild, "codes", "🗑️ Ištrinta."))

            delete.callback = remove
            items.append(ui.ActionRow(delete))
        return items


# ───────────────────────────── BOTAS ──────────────────────────────────
class H4DE(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents,
                         status=discord.Status.dnd, help_command=None,
                         allowed_mentions=discord.AllowedMentions.none())
        self.synced = False
        self._refresh_task = None

    async def setup_hook(self):
        for view in (VerifyPanel(), TicketPanel(), ShopPanel(), CartView(full=True), MethodView(), StickyView(), LegacyTicketButton(), PaymentCard(),
                     *[ShopView(slide=k) for k in SLIDES],
                     TicketCard(order=True, full=True), TalkRequest(), TestPanel(),
                     HostingChoice(), HostingConfirm(), FileCard()):
            self.add_view(view)
        self.presence_loop.start()
        self.price_loop.start()

    async def on_ready(self):
        if not self.synced:
            for guild in self.guilds:
                await self.sync_guild(guild)
            self.synced = True
        await self.update_presence()
        log.info("Prisijungta kaip %s", self.user)

    async def sync_guild(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_guild_join(self, guild):
        await self.sync_guild(guild)

    async def update_presence(self):
        members = sum(g.member_count or 0 for g in self.guilds)
        opened = sum(open_count(g.id) for g in self.guilds)
        await self.change_presence(status=discord.Status.dnd, activity=discord.Activity(
            type=discord.ActivityType.watching, name=f"{members} members | {opened} open tickets"))

    @tasks.loop(seconds=30)
    async def price_loop(self):
        """Pasiima kainas, pakeistas svetainėje."""
        try:
            await asyncio.to_thread(load_prices)
        except Exception:
            log.exception("Nepavyko atnaujinti kainų")

    @tasks.loop(seconds=60)
    async def presence_loop(self):
        await self.update_presence()

    @presence_loop.before_loop
    async def before_presence(self):
        await self.wait_until_ready()

    def refresh_soon(self):
        """Atnaujina statusą po 5 s (kad neviršytume Discord limitų)."""
        async def later():
            await asyncio.sleep(5)
            await self.update_presence()
        if not self._refresh_task or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(later())

    async def on_member_join(self, member):
        ch = discord.utils.get(member.guild.text_channels, name=CH_WELCOME)
        if ch:
            welcome = ui.LayoutView(timeout=None)
            welcome.add_item(card(hero(
                title("Welcome", f"👋 Hey, {discord.utils.escape_markdown(member.display_name)}!",
                      f"{member.mention}, you are member **#{member.guild.member_count}**.\n"
                      "Head to the verify channel to get access."),
                member.display_avatar.url), color=GREEN))
            await ch.send(view=welcome, allowed_mentions=discord.AllowedMentions(users=[member]))
        self.refresh_soon()

    async def on_member_remove(self, member):
        self.refresh_soon()

    async def on_message(self, m):
        if m.author.bot or not m.guild:
            return
        word, _, rest = m.content.strip().partition(" ")
        if word.lower() == "!atsiskaityti":
            return await pay_command(m, rest.strip())
        if getattr(m.channel, "name", None) == CH_REVIEWS:
            return await handle_rep(m)
        if not AUTOMOD or is_staff(m.author) or ticket_here(m.channel.id):
            return
        stamps = recent[(m.guild.id, m.author.id)]
        stamps.append(time.monotonic())
        spam = len(stamps) == stamps.maxlen and stamps[-1] - stamps[0] < 7
        reason = "Spam" if spam else automod_reason(m.content, len(m.mentions))
        if not reason:
            return
        try:
            await m.delete()
            if spam:
                stamps.clear()
                await m.author.timeout(timedelta(minutes=5), reason="Automod: spam")
            await m.channel.send(view=simple(f"### 🛡️ Message removed\n{m.author.mention} · **{reason}**", RED),
                                 delete_after=6)
            await send_log(m.guild, f"🛡️ Automod: {m.author.mention} in {m.channel.mention}: **{reason}**", RED)
        except discord.HTTPException as e:
            log.warning("Automod: %s", e)


seed_products()
client = H4DE()
tree = client.tree


@tree.error
async def on_app_error(i, error):
    log.exception("Komandos klaida", exc_info=error)
    await reply(i, "❌ Command failed. Check the bot's permissions and role position.", RED)


async def set_lock(i, locked):
    role = get_role(i.guild, "verified") or i.guild.default_role
    ow = i.channel.overwrites_for(role)
    ow.send_messages = False if locked else None
    await i.channel.set_permissions(role, overwrite=ow)
    await i.response.send_message(view=simple("🔒 Channel locked." if locked else "🔓 Channel unlocked.",
                                              RED if locked else GREEN))


@tree.command(name="setup", description="H4DE valdymo panelė")
@app_commands.guild_only()
async def setup_cmd(i: discord.Interaction):
    if not can_open(i, "home"):
        return await reply(i, "❌ Staff only.", RED)
    await i.response.send_message(view=AdminView(i.guild, viewer=i.user), ephemeral=True)


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Nėra DISCORD_TOKEN. Sukurk .env failą: DISCORD_TOKEN=tavo_tokenas")
    if store.postgres and not GUILD_ID:
        raise SystemExit("Į .env įrašyk GUILD_ID (tavo Discord serverio ID).")
    client.run(token, root_logger=True)
