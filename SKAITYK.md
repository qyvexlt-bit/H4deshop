# H4DE SHOP: botas ir svetainė

## 1. Neon duomenų bazė
1. neon.tech → sukurk projektą.
2. Connect → nukopijuok „connection string“ į `.env` eilutę `DATABASE_URL`.
Lenteles botas ir svetainė susikuria patys.

## 2. Discord
discord.com/developers/applications → tavo boto aplikacija → OAuth2:
- `Client ID` → `DISCORD_CLIENT_ID`, `Client Secret` → `DISCORD_CLIENT_SECRET`
- Redirects: pridėk lygiai tą patį adresą, kaip `DISCORD_REDIRECT_URI`

Discord nustatymai → Advanced → Developer Mode. Tada:
- dešinys paspaudimas ant serverio → Copy Server ID → `GUILD_ID`
- dešinys paspaudimas ant savęs → Copy User ID → `ADMIN_IDS` (keli per kablelį)

`SECRET_KEY`: `python -c "import secrets;print(secrets.token_hex(32))"`

## 3. Paleidimas
    pip install -r requirements.txt
    python h4de_bot.py     # botas
    python web.py          # svetainė: http://localhost:5000

Kad svetainę matytų kiti, ją reikia įkelti į hostingą (pvz. Render, Railway, VPS):
start komanda `gunicorn web:app`, tie patys `.env` kintamieji,
`DISCORD_REDIRECT_URI=https://tavo-adresas/callback`.

## 4. Kaip veikia
1. Admin svetainėje nustato prekių kainas (prekės su kaina 0 nerodomos).
2. Klientas prisijungia su Discord. Gavęs iš jo pinigus, adminas prideda kreditų (Admin → Kreditai).
3. Klientas deda į krepšelį, pritaiko kodą ir gauna atsiskaitymo ID `H4-XXXX-XXXX`.
4. Discord: ticket panelė → **Pay order** → įklijuoja ID → **Pay with credits**.
5. Manageris klientui atidarytame tickete gali rašyti `!atsiskaityti H4-XXXX-XXXX`.

Ticket panelę reikia išsiųsti iš naujo (`/setup` → Panelės), kad atsirastų „Pay order“.
Senus nuolaidų kodus ir kainas reikia suvesti iš naujo, nes dabar jie laikomi Neon bazėje.
