# 🚂 Railway par Deploy — Step by Step (Hindi)

## Pehle ye samajh lo

Railway par bot 2 tarike se chal sakta hai:

1. **Bina Volume (free test)** — Bot chalega, login ho jayega, forwarding bhi karega. **Lekin** Railway jab bhi restart/redeploy karega, tumhara `data.json` (login session, sources, dests) **ud jayega** — phir dobara login karna padega.
2. **Volume ke saath (pakka solution)** — Ek baar 2-minute ka setup, phir kabhi data nahi udega. Railway Volume free trial credits me bhi milta hai (chhota sa 0.5 GB kaafi hai).

Pehle bina Volume test karo, jab sab sahi chal raha ho to Volume add kar lena. Dono ke steps neeche hain.

---

## PART A — Deploy (pehle se kar liya hai to PART B par jao)

1. Is folder (`telegram-forwarder-bot`) ko **GitHub** par upload karo (naya repo banao, saari files daal do — `venv/` folder **mat** daalna).
2. https://railway.app par login karo → **New Project** → **Deploy from GitHub repo** → apna repo select karo.
3. Railway khud detect kar lega (`railway.json` / `Procfile` laga hua hai) aur `python bot.py` chalana shuru kar dega.

## PART B — Variables set karo (sabse zaroori)

Apne project me jao → **Variables** tab → **New Variable**:

| Name | Value kahan se milega |
|---|---|
| `BOT_TOKEN` | @BotFather se mila bot token |
| `API_ID` | my.telegram.org se |
| `API_HASH` | my.telegram.org se |
| `ALLOWED_USER_IDS` | Apna Telegram user-id (jaise `123456789`) — @userinfobot se pata chalta hai |

- Har variable add karke **Redeploy** karo (ya Railway khud redeploy karega).
- ⚠️ In variables ko **kisi ke saath share mat karo**, khaaskar Telegram par screenshot me mat bhejna.

## PART C — Logs check karo

Project → **Deployments** → latest deployment par click → **Logs** dekho. Sahi chal raha hai to ye dikhega:

```
[info] Bot start: @TumharaBotUsername
[info] 0 account(s) reconnect hue.
[info] Krishna Forwarder chal raha hai. Band karne ke liye Ctrl+C.
```

Agar logs me `❌ .env file me BOT_TOKEN...` aaye to matlab Variables set nahi hue — PART B dobara check karo.

## PART D — Telegram par test karo

1. Apne bot ko Telegram me kholo → `/start`
2. Phone number bhejo country code ke saath: `+919876543210`
3. OTP bhejo — har digit ke beech space: `1 2 3 4 5`
4. 2FA password maange to wo bhejo
5. "✅ Login Successful!" ke baad panel aayega:
   - **➕ Add Source** → dusre channel ka @username
   - **➕ Add Dest** → apne channel ka @username
   - **⚡ Engine Toggle** → 🟢 Running karo
6. Source channel me koi message daalo — dest me auto-copy ho jana chahiye ✅

## PART E — Volume add karo (taaki login kabhi na ude) ⭐

Ye karna bahut zaroori hai, warna har restart par dobara login:

1. Railway project me → **+ New** → **Volume**
2. Mount Path me ye daalo: `/data`
3. Apni service (bot wali) select karo
4. Phir **Variables** me ek aur variable add karo:
   - Name: `DATA_DIR`
   - Value: `/data`
5. Redeploy karo → logs me bot start hona chahiye
6. Ab **ek baar dobara login** karo (phone + OTP) — iske baad data `/data` volume me save hoga aur restart par bhi nahi udega 🎉

> Volume lagane se pehle wala purana login isme nahi aayega, isliye Volume lagane ke baad ek baar naya login karna padega. Uske baad tension khatm.

## PART F — Agar bot so jata hai / band ho jata hai to?

- Railway ka free plan kabhi service ko **sleep** kar sakta hai ya credits khatm hone par band ho jata hai.
- Agar logs me bot band dikhe to project → **Deployments** → **Redeploy** dabao.
- Credits khatm ho jayein to dusra free account ya upar wala Volume wala setup dusre VPS (Oracle free) par le jana best rahega — code wahi chalega, bas `.env` ki jagah wahan Variables/files set karni hongi.

## Common galtiyaan

| Galti | Solution |
|---|---|
| `/start` par kuch reply nahi | Logs dekho — BOT_TOKEN sahi hai? Bot username sahi khola hai? |
| "Ye bot tumhare liye authorized nahi hai" | `ALLOWED_USER_IDS` me apna sahi user-id daalo |
| OTP nahi aa raha | Sahi number daala? Country code `+91` ke saath? |
| Source add nahi ho raha | Pehle apne account se us channel ko join karo |
| Forward nahi ho raha | Engine 🟢 Running? Source + Dest dono add? Dest me admin ho? |
| Har restart par dobara login | PART E (Volume) nahi lagaya — laga lo |
