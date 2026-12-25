# ⚡ Krishna Forwarder Bot

Dusre channel/group se tumhare channel/group mein **auto-forward** karne wala Telegram bot — bilkul `@Testsbeushbot` (Test) jaisi style mein.

- 📱 Phone number + OTP login (bilkul waisa hi flow — OTP space ke saath, jaise `1 2 3 4 5`)
- 🔐 2FA / Cloud Password support
- ➕ Add Source / ➕ Add Dest (multiple sources aur dests)
- ⚡ Engine Toggle (forwarding ON/OFF)
- 🗑 Delete Sync — source se message delete = dest wali copy bhi delete (Strict Mono Only mode)
- 📊 System Status, 🚪 Logout Account

## Ye bot kaise kaam karta hai?

Ye normal Bot API bot nahi hai — ye **tumhare Telegram account** mein login hokar kaam karta hai (Pyrogram library). Isi liye ye un channels se bhi forward kar sakta hai jahan normal bots member nahi hote.

Flow:

1. Tum apne naye bot ko `/start` karte ho
2. Bot tumhara phone number, OTP, aur 2FA password maangta hai
3. Login ke baad panel khulta hai — Add Source, Add Dest, Engine ON
4. Source channel mein jo naya message aayega, wo Dest mein auto-copy ho jayega (bina "Forwarded from" tag ke)
5. Source se koi message delete hua to Dest wali copy bhi delete ho jayegi (Delete Sync ON hone par)

## Setup (sirf ek baar — 5 minute)

### Step 1: Apna naya bot banao (BotFather)

1. Telegram mein `@BotFather` kholo → `/newbot`
2. Bot ka naam aur username rakho (jaise `KrishnaForwarderBot`)
3. BotFather jo **token** dega, use copy kar lo

### Step 2: API ID aur API Hash lo

1. Browser mein https://my.telegram.org/apps kholo
2. Apne number se login karo → "Create new application"
3. **api_id** aur **api_hash** copy kar lo

### Step 3: .env file bharo

`.env.example` file ko copy karke uska naam `.env` rakho, aur teeno values daal do:

```
BOT_TOKEN=BotFather wala token
API_ID=12345678
API_HASH=0123456789abcdef...
ALLOWED_USER_IDS=apna_user_id
```

> `ALLOWED_USER_IDS` mein apna Telegram user-id daalo (pata karne ke liye `@userinfobot` par `/start` karo). Isse sirf tum hi bot use kar paoge. Khali chhoda to koi bhi use kar sakta hai — **mat khali chhodna.**

### Step 4: Bot chalao

**Windows / Mac / Linux (apne computer par):**

```bash
pip install -r requirements.txt
python bot.py
```

**VPS / server par 24×7 chalane ke liye (Linux):**

```bash
# screen install karo (agar nahi hai): sudo apt install screen
screen -S forwarder
python3 bot.py
# Ctrl+A phir Ctrl+D dabao — bot background me chalta rahega
# Wapas aane ke liye: screen -r forwarder
```

Bot ko **24×7 online** rakhna zaroori hai — jab tak bot.py chal raha hai, tabhi forwarding hogi. Computer band = forwarding band.

## Use kaise karein?

1. Apne bot ko `/start` karo
2. Phone number bhejo country code ke saath — jaise `+919876543210`
3. Telegram par aaya OTP bhejo, **har digit ke beech space** rakhkar: `1 2 3 4 5`
4. Agar 2FA password on hai to wo bhi bhejo
5. "✅ Login Successful!" ke baad panel aayega:
   - **➕ Add Source** → source channel ka `@username` ya link bhejo
   - **➕ Add Dest** → apne channel ka `@username` ya link bhejo
   - **⚡ Engine Toggle** → ON karo (🟢 Running)
6. Bas! Ab source mein jo aayega, dest mein jayega.

### Dhyaan dene wali baatein

- Tumhara logged-in account **Source mein member** hona chahiye (private channel hai to member hona lazmi hai)
- **Dest mein tumhara account admin** hona chahiye (message post karne ki permission ke saath)
- Public channel ka `@username` kaafi hai; private channel/group ke liye bot khud uska ID nikal lega jab tum account se member ho
- Ek saath **kitne bhi Source aur Dest** add kar sakte ho
- Delete Sync sirf un messages par kaam karega jo bot ke ON hone ke baad forward hue hain

## Files

| File | Kaam |
|---|---|
| `bot.py` | Poora bot code |
| `.env` | Tumhare secrets (BOT_TOKEN, API_ID, API_HASH) — **kabhi share mat karo** |
| `.env.example` | .env ka khaali template |
| `data.json` | Bot khud banayega — sources, dests, settings, message map |

## Safety ⚠️

- **`.env` aur `data.json` kabhi kisi ke saath share mat karna** — inme tumhara account login (session) hota hai. Agar leak ho gaya to koi bhi tumhare account se login kar sakta hai.
- OTP aur 2FA password sirf **apne** bot ko bhejo, kisi aur bot ko kabhi nahi.
- Agar kisi aur ko apna bot diya hai to turant Telegram Settings → Devices me jaakar unknown session terminate kar do.

## Problem aayi to?

| Problem | Solution |
|---|---|
| "OTP expire ho gaya" | Dobara phone number bhejo, naya OTP aayega |
| "Galat OTP hai" | Har digit ke beech space rakho: `1 2 3 4 5` |
| Source add nahi ho raha | Pehle apne account se us channel ko join karo |
| Forward nahi ho raha | Engine 🟢 Running hai? Source aur Dest dono add hain? Dest me admin ho? |
| Bot band ho gaya | `python bot.py` dobara chalao — purane sessions auto-reconnect ho jayenge |
