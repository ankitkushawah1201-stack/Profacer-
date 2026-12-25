#!/usr/bin/env python3
"""
Krishna Forwarder Bot
---------------------
Ek Telegram user-account based auto-forwarder bot.

Flow (bilkul @Testsbeushbot jaisa):
  /start -> Phone Number (+country code) -> OTP (space ke saath) -> 2FA Password (agar on hai)
  -> Panel: Add Source / Add Dest / Engine Toggle / Delete Sync Toggle / System Status / Logout

Source channel/group ke naye messages tumhare Dest channel/group me auto-copy hote hain.
Delete Sync ON hone par source se message delete hote hi dest wala copy bhi delete ho jata hai.

Setup ke liye README.md dekho.
"""

import asyncio
import inspect
import json
import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
)
from pyrogram.handlers import MessageHandler, DeletedMessagesHandler
from pyrogram.errors import (
    FloodWait,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    PasswordHashInvalid,
    SessionPasswordNeeded,
)

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
API_ID = os.getenv("API_ID", "").strip()
API_HASH = os.getenv("API_HASH", "").strip()
# Sabhi log use kar sakte hain. ALLOWED_USER_IDS sirf tab kaam karega jab
# OPEN_FOR_ALL=0 set ho — warna sab allowed rahenge.
OPEN_FOR_ALL = os.getenv("OPEN_FOR_ALL", "1").strip() not in ("0", "false", "False", "no")
ALLOWED_RAW = os.getenv("ALLOWED_USER_IDS", "").strip()
ALLOWED_USER_IDS = {int(x) for x in re.findall(r"\d+", ALLOWED_RAW)} if ALLOWED_RAW else set()

# --- Session storage (Railway Volume par permanent) ---
# Railway Volume mount path /data hota hai. Agar /data exist kare to
# sessions wahi store honge, warna bot folder me. DATA_DIR env var se
# manually bhi set kar sakte ho. Isse code update / redeploy par
# koi user logout nahi hoga — session_string data.json me bachi rehti hai.
_data_dir_raw = os.getenv("DATA_DIR", "").strip()
if _data_dir_raw:
    DATA_DIR = Path(_data_dir_raw)
elif Path("/data").exists():
    DATA_DIR = Path("/data")
else:
    DATA_DIR = BASE_DIR
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    DATA_DIR = BASE_DIR
DATA_FILE = DATA_DIR / "data.json"
BACKUP_FILE = DATA_DIR / "data.backup.json"

if not BOT_TOKEN or not API_ID or not API_HASH:
    raise SystemExit(
        "❌ .env file me BOT_TOKEN, API_ID, API_HASH teeno bharna zaroori hai.\n"
        "README.md dekho — 2 minute lagega."
    )
API_ID = int(API_ID)

# ---------------------------------------------------------------------------
# Storage (simple JSON — chhote private bot ke liye kaafi hai)
# ---------------------------------------------------------------------------

def load_db() -> dict:
    # Pehle main file, phir backup — dono kharab ho jayein to khaali.
    for path in (DATA_FILE, BACKUP_FILE):
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    return data
            except Exception:
                continue
    return {}


def save_db(db: dict):
    text = json.dumps(db, ensure_ascii=False, indent=2)
    # 1) Backup pehle rakho (purani achhi copy)
    try:
        if DATA_FILE.exists():
            BACKUP_FILE.write_text(DATA_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception:
        pass
    # 2) Atomic write: tmp file + fsync + rename — crash par bhi file safe
    tmp = DATA_DIR / "data.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(DATA_FILE)
    try:
        BACKUP_FILE.write_text(text, encoding="utf-8")
    except Exception:
        pass


DB = load_db()
DB_LOCK = asyncio.Lock()

# user_id -> {"stage": ..., "phone": ..., "phone_code_hash": ...}
STATES: dict[int, dict] = {}
# user_id -> temporary (login wala) Pyrogram client
TEMP_CLIENTS: dict[int, Client] = {}
# user_id -> running (logged-in) Pyrogram client
USER_CLIENTS: dict[int, Client] = {}
# user_id -> start time (uptime ke liye)
STARTED_AT: dict[int, float] = {}


def get_user(user_id: int) -> dict:
    uid = str(user_id)
    if uid not in DB:
        DB[uid] = {
            "phone": "",
            "session_string": "",
            "sources": [],   # [{"id": int, "title": str, "username": str}]
            "dests": [],     # [{"id": int, "title": str, "username": str}]
            "engine_running": False,
            "delete_sync": True,
            "forwarded": 0,
            "deleted_synced": 0,
            # "source_id:msg_id" -> [[dest_id, dest_msg_id], ...]
            "msg_map": {},
        }
    return DB[uid]


async def persist():
    async with DB_LOCK:
        save_db(DB)


def is_allowed(user_id: int) -> bool:
    if OPEN_FOR_ALL:
        return True
    return (not ALLOWED_USER_IDS) or (user_id in ALLOWED_USER_IDS)


# ---------------------------------------------------------------------------
# Panels / Keyboards
# ---------------------------------------------------------------------------

def panel_text(u: dict) -> str:
    connected = bool(u.get("session_string"))
    engine = "🟢 Running" if u.get("engine_running") else "🔴 Paused"
    if u.get("delete_sync"):
        delete_line = "🟢 ON | Mode: 🟢 Strict Mono Only"
    else:
        delete_line = "🔴 OFF | Mode: 🔴 Strict Mono Only"
    return (
        "⚡ **KRISHNA FORWARDER** ⚡\n"
        "\n"
        f"Account: {'🟢 Connected' if connected else '🔴 Not Connected'}\n"
        f"Engine State: {engine}\n"
        f"Delete Sync: {delete_line}\n"
        f"Sources: {len(u.get('sources', []))} | Dests: {len(u.get('dests', []))}\n"
        "\n"
        "*Neeche Se Option Choose Karein:*"
    )


def panel_keyboard(u: dict) -> InlineKeyboardMarkup:
    engine_label = "🟢 Running" if u.get("engine_running") else "🔴 Paused"
    delete_label = "🟢 ON" if u.get("delete_sync") else "🔴 OFF"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Add Source", callback_data="panel:add_source"),
             InlineKeyboardButton("➕ Add Dest", callback_data="panel:add_dest")],
            [InlineKeyboardButton("➖ Del Source", callback_data="panel:del_source"),
             InlineKeyboardButton("➖ Del Dest", callback_data="panel:del_dest")],
            [InlineKeyboardButton(f"⚡ Engine Toggle [{engine_label}]", callback_data="panel:engine")],
            [InlineKeyboardButton(f"🗑 Delete Sync Toggle [{delete_label}]", callback_data="panel:delete_sync")],
            [InlineKeyboardButton("📊 System Status", callback_data="panel:status")],
            [InlineKeyboardButton("🚪 Logout Account", callback_data="panel:logout")],
        ]
    )


CANCEL_KB = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel")]])
REMOVE_KB_HINT = "❌ Cancel dabane se ye process ruk jayegi."


async def show_panel(bot: Client, user_id: int, chat_id: int, edit_msg_id: int | None = None):
    u = get_user(user_id)
    await persist()
    text = panel_text(u)
    kb = panel_keyboard(u)
    if edit_msg_id:
        try:
            await bot.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
            return
        except Exception:
            pass
    await bot.send_message(chat_id, text, reply_markup=kb)


def ask_phone_text() -> str:
    return (
        "📱 **TELEGRAM PHONE LOGIN**\n"
        "\n"
        "Apna Phone Number Country Code Ke Sath Bhejiye:\n"
        "Example: `+919876543210`"
    )


# ---------------------------------------------------------------------------
# User-client (forwarding engine)
# ---------------------------------------------------------------------------

async def make_user_handler(owner_id: int):
    """Har logged-in user ke liye forwarding + delete-sync handler."""

    async def on_new_message(client: Client, message: Message):
        u = get_user(owner_id)
        if not u.get("engine_running"):
            return
        if not message or message.service or not message.chat:
            return
        source_ids = {s["id"] for s in u.get("sources", [])}
        if message.chat.id not in source_ids:
            return
        if not u.get("dests"):
            return

        for dest in u["dests"]:
            dest_id = dest["id"]
            try:
                # "Mono Only" = copy_message (bina 'Forwarded from' tag ke saaf copy)
                copied = await client.copy_message(
                    chat_id=dest_id,
                    from_chat_id=message.chat.id,
                    message_id=message.id,
                )
            except FloodWait as e:
                await asyncio.sleep(min(e.value, 60))
                try:
                    copied = await client.copy_message(dest_id, message.chat.id, message.id)
                except Exception:
                    continue
            except Exception:
                # Kuch channels copy allow nahi karte — original forward try karo
                try:
                    copied = await client.forward_messages(dest_id, message.chat.id, message.id)
                except Exception:
                    continue

            if copied:
                dest_msg_id = copied.id if hasattr(copied, "id") else copied[0].id
                key = f"{message.chat.id}:{message.id}"
                u.setdefault("msg_map", {}).setdefault(key, []).append([dest_id, dest_msg_id])
                u["forwarded"] = u.get("forwarded", 0) + 1
                await persist()

    async def on_deleted(client: Client, deleted_messages):
        u = get_user(owner_id)
        if not u.get("delete_sync"):
            return
        for msg in deleted_messages or []:
            if not msg.chat or not msg.id:
                continue
            key = f"{msg.chat.id}:{msg.id}"
            targets = u.get("msg_map", {}).pop(key, None)
            if not targets:
                continue
            # dest ke hisaab se group karke delete karo
            by_dest: dict[int, list[int]] = {}
            for dest_id, dest_msg_id in targets:
                by_dest.setdefault(dest_id, []).append(dest_msg_id)
            for dest_id, ids in by_dest.items():
                try:
                    await client.delete_messages(chat_id=dest_id, message_ids=ids)
                    u["deleted_synced"] = u.get("deleted_synced", 0) + len(ids)
                except Exception:
                    pass
            await persist()

    return on_new_message, on_deleted


async def start_user_client(owner_id: int) -> Client:
    """Saved session se user-account ko connect karke forwarding shuru karo."""
    u = get_user(owner_id)
    session_string = u.get("session_string", "")
    if not session_string:
        raise RuntimeError("Session string nahi mili — pehle login karo.")

    if owner_id in USER_CLIENTS:
        try:
            await USER_CLIENTS[owner_id].stop()
        except Exception:
            pass
        USER_CLIENTS.pop(owner_id, None)

    client = Client(
        name=f"user_{owner_id}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True,
    )
    on_new, on_deleted = await make_user_handler(owner_id)
    client.add_handler(MessageHandler(on_new))
    client.add_handler(DeletedMessagesHandler(on_deleted))
    await client.start()
    USER_CLIENTS[owner_id] = client
    STARTED_AT[owner_id] = time.time()
    return client


async def stop_user_client(owner_id: int):
    client = USER_CLIENTS.pop(owner_id, None)
    STARTED_AT.pop(owner_id, None)
    if client:
        try:
            await client.stop()
        except Exception:
            pass


async def drop_temp_client(user_id: int):
    client = TEMP_CLIENTS.pop(user_id, None)
    if client:
        try:
            await client.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Bot client
# ---------------------------------------------------------------------------

bot = Client(
    name="krishna_forwarder_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=str(BASE_DIR),
)


# NOTE: Catch-all logger group=-1 par tha — Pyrogram me ek group se sirf
# PEHLA matching handler chalta hai, isliye logger saare messages kha raha
# tha aur /start kabhi handler tak pahuncha hi nahi. Logger hata diya.
# Ab sirf /start par ek line print hoti hai (neeche cmd_start me dekho).


@bot.on_message(filters.command("start") & filters.private)
async def cmd_start(client: Client, message: Message):
    print(f"[start] user_id={message.from_user.id} username=@{message.from_user.username} allowed={is_allowed(message.from_user.id)}", flush=True)
    if not is_allowed(message.from_user.id):
        await message.reply("⛔ Ye bot tumhare liye authorized nahi hai.\nALLOWED_USER_IDS me apna user-id daalo.")
        return
    u = get_user(message.from_user.id)
    await persist()
    if u.get("session_string"):
        await show_panel(client, message.from_user.id, message.chat.id)
    else:
        STATES[message.from_user.id] = {"stage": "phone"}
        await message.reply(ask_phone_text(), reply_markup=CANCEL_KB)


@bot.on_message(filters.command("panel") & filters.private)
async def cmd_panel(client: Client, message: Message):
    u = get_user(message.from_user.id)
    if not u.get("session_string"):
        STATES[message.from_user.id] = {"stage": "phone"}
        await message.reply(ask_phone_text(), reply_markup=CANCEL_KB)
        return
    await show_panel(client, message.from_user.id, message.chat.id)


@bot.on_message(filters.command("status") & filters.private)
async def cmd_status(client: Client, message: Message):
    u = get_user(message.from_user.id)
    if not u.get("session_string"):
        STATES[message.from_user.id] = {"stage": "phone"}
        await message.reply(ask_phone_text(), reply_markup=CANCEL_KB)
        return
    await send_status(client, message.from_user.id, message.chat.id)


@bot.on_message(filters.command("help") & filters.private)
async def cmd_help(client: Client, message: Message):
    await message.reply(
        "⚡ **KRISHNA FORWARDER — Help**\n"
        "\n"
        "1. `/start` — login karo (Phone → OTP → 2FA password)\n"
        "2. **➕ Add Source** — jahan se messages aayenge (channel/group)\n"
        "3. **➕ Add Dest** — jahan messages jayenge (tumhara channel/group)\n"
        "4. **⚡ Engine Toggle** — forwarding ON/OFF\n"
        "5. **🗑 Delete Sync Toggle** — source se delete = dest se bhi delete\n"
        "6. **📊 System Status** — poori jaankari\n"
        "7. **🚪 Logout Account** — account disconnect\n"
        "\n"
        "OTP bhejte time har digit ke beech space rakho, jaise: `1 2 3 4 5`\n"
        "Note: Source aur Dest dono me tumhara logged-in account member/admin hona chahiye."
    )


@bot.on_message(filters.command("cancel") & filters.private)
async def cmd_cancel(client: Client, message: Message):
    uid = message.from_user.id
    STATES.pop(uid, None)
    await drop_temp_client(uid)
    u = get_user(uid)
    if u.get("session_string"):
        await show_panel(client, uid, message.chat.id)
    else:
        await message.reply("❌ Process cancel ho gaya.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
        STATES[uid] = {"stage": "phone"}


def parse_chat_target(raw: str):
    """Username / link / id ko Pyrogram ke liye sahi target banao."""
    t = raw.strip()
    t = t.replace("https://", "").replace("http://", "")
    if t.startswith("t.me/"):
        t = t[len("t.me/"):]
    if "/" in t:
        t = t.split("/")[-1]
    t = t.strip()
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if t.startswith("@"):
        t = t[1:]
    return t


async def resolve_and_save(owner_id: int, kind: str, raw: str) -> str:
    """kind = 'sources' ya 'dests'. Return: success message ya error string."""
    u = get_user(owner_id)
    client = USER_CLIENTS.get(owner_id)
    if not client:
        return "❌ Account connected nahi hai. Pehle login karo (`/start`)."
    target = parse_chat_target(raw)
    try:
        chat = await client.get_chat(target)
    except FloodWait as e:
        return f"⏳ Thoda ruko, Telegram ne rate-limit lagaya hai. {e.value} sec baad try karo."
    except Exception as e:
        return (
            "❌ Ye channel/group nahi mila ya tumhara account iska member nahi hai.\n"
            "Pehle apne account se us channel ko join karo, phir sahi @username bhejo.\n"
            f"Error: `{e}`"
        )
    entry = {
        "id": chat.id,
        "title": chat.title or (chat.first_name or ""),
        "username": chat.username or "",
    }
    if any(x["id"] == entry["id"] for x in u[kind]):
        return "⚠️ Ye pehle se added hai."
    u[kind].append(entry)
    await persist()
    label = "Source" if kind == "sources" else "Dest"
    name = entry["title"] or entry["username"] or str(entry["id"])
    return f"✅ {label} add ho gaya: **{name}** (`{entry['id']}`)"


async def save_chat_entry(owner_id: int, kind: str, chat) -> str:
    """Chat object ko sources/dests me add karo (picker + typing dono ke liye)."""
    u = get_user(owner_id)
    entry = {
        "id": chat.id,
        "title": chat.title or (chat.first_name or ""),
        "username": chat.username or "",
    }
    if any(x["id"] == entry["id"] for x in u[kind]):
        return "⚠️ Ye pehle se added hai."
    u[kind].append(entry)
    await persist()
    label = "Source" if kind == "sources" else "Dest"
    name = entry["title"] or entry["username"] or str(entry["id"])
    return f"✅ {label} add ho gaya: **{name}** (`{entry['id']}`)"


async def send_channel_picker(client: Client, uid: int, chat_id: int, kind: str, edit_msg_id: int | None = None):
    """Top 10 pinned channels/groups ko inline buttons me dikhao.

    Telegram me pinned chats hamesha dialogs list ke sabse upar aate hain,
    isliye get_dialogs(limit=30) ke pehle 30 dialogs me se pinned jaisi
    chats (channel/group) uthakar top 10 dikha dete hain.
    Agar pinned na mile to recent 10 channels/groups dikhenge.
    """
    label = "Source" if kind == "sources" else "Dest"
    uclient = USER_CLIENTS.get(uid)
    if not uclient:
        await client.send_message(chat_id, "❌ Account connected nahi hai. Pehle login karo (`/start`).")
        return
    await client.send_message(chat_id, "⏳ Tumhare channels/groups load ho rahe hain...")

    picked = []          # (chat, is_pinned)
    seen = set()
    try:
        async for dlg in uclient.get_dialogs(limit=30):
            chat = dlg.chat
            if not chat or chat.id in seen:
                continue
            seen.add(chat.id)
            ctype = str(getattr(chat, "type", "")).lower()
            if "channel" not in ctype and "group" not in ctype:
                continue
            if "private" in ctype or "bot" in ctype:
                continue
            picked.append((chat, bool(getattr(dlg, "is_pinned", False))))
            if len(picked) >= 10:
                break
    except Exception as e:
        await client.send_message(
            chat_id,
            f"❌ Channels load nahi hue. Error: `{e}`\n"
            "Chaho to @username type karke bhi add kar sakte ho — pehle Add button dabao.",
        )
        return

    if not picked:
        await client.send_message(
            chat_id,
            "⚠️ Koi channel/group nahi mila. Pehle apne account se channel join karo, "
            "ya @username type karke add karo (Add button dabakar).",
        )
        return

    pinned = [c for c, p in picked if p]
    rest = [c for c, p in picked if not p]
    ordered = pinned + rest

    rows = []
    for idx, chat in enumerate(ordered):
        name = chat.title or (chat.first_name or "") or str(chat.id)
        is_pin = chat in pinned
        mark = "📌 " if is_pin else ""
        rows.append([InlineKeyboardButton(f"{mark}{name[:40]}", callback_data=f"pick:{kind}:{chat.id}")])
    rows.append([InlineKeyboardButton("◀️ Back", callback_data="back:panel")])

    head = "📌 **Tumhare Top Pinned Channels**" if pinned else "📋 **Tumhare Recent Channels**"
    picker_text = f"{head} ({label} ke liye)\n\nJispar tap karoge wahi {label} ban jayega:"
    picker_kb = InlineKeyboardMarkup(rows)
    if edit_msg_id:
        try:
            await client.edit_message_text(chat_id, edit_msg_id, picker_text, reply_markup=picker_kb)
            return
        except Exception:
            pass
    await client.send_message(chat_id, picker_text, reply_markup=picker_kb)


# ---------------------------------------------------------------------------
# Main text handler (login flow + panel buttons)
# ---------------------------------------------------------------------------

@bot.on_message(filters.private & filters.text)
async def on_text(client: Client, message: Message):
    uid = message.from_user.id
    chat_id = message.chat.id
    text = (message.text or "").strip()
    # Har incoming private message ki ek log line (diagnosis ke liye)
    print(f"[msg] user_id={uid} text={text[:80]!r}", flush=True)

    # ---- Command fallback: filters.command fail ho to bhi kaam kare ----
    # (Menu button se aane wale /start, /panel aadi yahan pakde jayenge)
    low = text.lower().split()[0] if text else ""
    low = low.split("@")[0]
    if low in ("/start", "/panel", "/status", "/cancel", "/help"):
        if low == "/start":
            await cmd_start(client, message)
        elif low == "/panel":
            await cmd_panel(client, message)
        elif low == "/status":
            await cmd_status(client, message)
        elif low == "/cancel":
            await cmd_cancel(client, message)
        elif low == "/help":
            await cmd_help(client, message)
        return
    u = get_user(uid)
    state = STATES.get(uid, {})
    stage = state.get("stage")

    # ---- Cancel (kabhi bhi) ----
    if text == "❌ Cancel":
        STATES.pop(uid, None)
        await drop_temp_client(uid)
        if u.get("session_string"):
            await show_panel(client, uid, chat_id)
        else:
            STATES[uid] = {"stage": "phone"}
            await client.send_message(chat_id, "❌ Process cancel ho gaya.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
        return

    # ---- Login: phone ----
    if stage == "phone":
        phone = text.replace(" ", "")
        if not re.fullmatch(r"\+\d{8,15}", phone):
            await message.reply(
                "⚠️ Sahi format me bhejo — country code ke saath.\nExample: `+919876543210`",
                reply_markup=CANCEL_KB,
            )
            return
        await drop_temp_client(uid)
        temp = Client(
            name=f"temp_{uid}",
            api_id=API_ID,
            api_hash=API_HASH,
            in_memory=True,
        )
        TEMP_CLIENTS[uid] = temp
        try:
            await temp.connect()
            sent = await temp.send_code(phone)
        except PhoneNumberInvalid:
            await drop_temp_client(uid)
            await message.reply("❌ Galat phone number hai. Dobara sahi number bhejo.", reply_markup=CANCEL_KB)
            return
        except FloodWait as e:
            await drop_temp_client(uid)
            await message.reply(f"⏳ Zyada try ho gaya. {e.value} sec baad dobara try karo.", reply_markup=CANCEL_KB)
            return
        except Exception as e:
            await drop_temp_client(uid)
            await message.reply(f"❌ OTP nahi gaya. Error: `{e}`\nDobara try karo.", reply_markup=CANCEL_KB)
            return
        STATES[uid] = {"stage": "otp", "phone": phone, "phone_code_hash": sent.phone_code_hash}
        await message.reply(
            "📩 **ENTER OTP:**\n"
            "\n"
            "Kripya Telegram Par Aaya Hua OTP Enter Karein.\n"
            "\n"
            "📌 Note: Har Digit Ke Beech Space (Gap) Rakhna Zaroori Hai.\n"
            "👉 Example: `1 2 3 4 5`",
            reply_markup=CANCEL_KB,
        )
        return

    # ---- Login: OTP ----
    if stage == "otp":
        code = text.replace(" ", "")
        if not re.fullmatch(r"\d{4,8}", code):
            await message.reply("⚠️ OTP sahi format me bhejo. Example: `1 2 3 4 5`", reply_markup=CANCEL_KB)
            return
        temp = TEMP_CLIENTS.get(uid)
        if not temp:
            STATES[uid] = {"stage": "phone"}
            await message.reply("❌ Session expire ho gaya. Dobara phone number bhejo.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
            return
        try:
            signed = await temp.sign_in(
                phone_number=state["phone"],
                phone_code_hash=state["phone_code_hash"],
                phone_code=code,
            )
        except SessionPasswordNeeded:
            STATES[uid] = {"stage": "password", "phone": state["phone"]}
            await message.reply(
                "🔐 **2FA PASSWORD REQUIRED**\n"
                "\n"
                "Apna Cloud Password Enter Karein:",
                reply_markup=CANCEL_KB,
            )
            return
        except PhoneCodeInvalid:
            await message.reply("❌ Galat OTP hai. Dobara sahi OTP bhejo.", reply_markup=CANCEL_KB)
            return
        except PhoneCodeExpired:
            STATES[uid] = {"stage": "phone"}
            await drop_temp_client(uid)
            await message.reply("❌ OTP expire ho gaya. Dobara phone number bhejo.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
            return
        except FloodWait as e:
            await message.reply(f"⏳ {e.value} sec ruko, phir try karo.", reply_markup=CANCEL_KB)
            return
        except Exception as e:
            await message.reply(f"❌ Login fail. Error: `{e}`", reply_markup=CANCEL_KB)
            return
        await finish_login(client, uid, chat_id, temp)
        return

    # ---- Login: 2FA password ----
    if stage == "password":
        temp = TEMP_CLIENTS.get(uid)
        if not temp:
            STATES[uid] = {"stage": "phone"}
            await message.reply("❌ Session expire ho gaya. Dobara phone number bhejo.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
            return
        try:
            await temp.check_password(password=text)
        except PasswordHashInvalid:
            await message.reply("❌ Galat 2FA password hai. Dobara try karo.", reply_markup=CANCEL_KB)
            return
        except FloodWait as e:
            await message.reply(f"⏳ {e.value} sec ruko, phir try karo.", reply_markup=CANCEL_KB)
            return
        except Exception as e:
            await message.reply(f"❌ Login fail. Error: `{e}`", reply_markup=CANCEL_KB)
            return
        await finish_login(client, uid, chat_id, temp)
        return

    # ---- Add Source / Add Dest (typing wala backup tareeka) ----
    # Picker se select karne par stage clear ho jata hai, lekin agar user
    # @username type kare to ye purana tareeka bhi kaam karega.
    if stage in ("add_source", "add_dest"):
        kind = "sources" if stage == "add_source" else "dests"
        result = await resolve_and_save(uid, kind, text)
        STATES.pop(uid, None)
        await message.reply(result)
        await show_panel(client, uid, chat_id)
        return

    # ---- Panel buttons (logged-in users) ----
    if not u.get("session_string"):
        STATES[uid] = {"stage": "phone"}
        await message.reply("Pehle login karo.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
        return

    if text.startswith("➕ Add Source"):
        STATES[uid] = {"stage": "add_source"}
        await send_channel_picker(client, uid, chat_id, "sources")
        return

    if text.startswith("➕ Add Dest"):
        STATES[uid] = {"stage": "add_dest"}
        await send_channel_picker(client, uid, chat_id, "dests")
        return

    if text.startswith("➖ Del Source"):
        await send_delete_list(client, uid, chat_id, "sources")
        return

    if text.startswith("➖ Del Dest"):
        await send_delete_list(client, uid, chat_id, "dests")
        return

    if text.startswith("⚡ Engine Toggle"):
        u["engine_running"] = not u.get("engine_running", False)
        await persist()
        state_word = "🟢 Running" if u["engine_running"] else "🔴 Paused"
        if u["engine_running"] and (not u.get("sources") or not u.get("dests")):
            await message.reply(
                f"⚡ Engine {state_word}\n"
                "⚠️ Lekin Source ya Dest khaali hai — pehle Add Source / Add Dest karo, tabhi forwarding hogi."
            )
        else:
            await message.reply(f"⚡ Engine {state_word}")
        await show_panel(client, uid, chat_id)
        return

    if text.startswith("🗑 Delete Sync Toggle"):
        u["delete_sync"] = not u.get("delete_sync", True)
        await persist()
        state_word = "🟢 ON" if u["delete_sync"] else "🔴 OFF"
        await message.reply(
            f"🗑 Delete Sync {state_word}\n"
            + ("Ab source se delete hone par dest wali copy bhi delete hogi." if u["delete_sync"] else "Ab dest wali copies delete nahi hongi.")
        )
        await show_panel(client, uid, chat_id)
        return

    if text.startswith("📊 System Status"):
        await send_status(client, uid, chat_id)
        return

    if text.startswith("🚪 Logout Account"):
        await stop_user_client(uid)
        u["session_string"] = ""
        u["phone"] = ""
        u["engine_running"] = False
        u["msg_map"] = {}
        STATES.pop(uid, None)
        await persist()
        STATES[uid] = {"stage": "phone"}
        await message.reply(
            "🚪 **Logout Successful**\n\nAccount disconnect ho gaya hai. Dobara login ke liye phone number bhejo.\n\n"
            + ask_phone_text(),
            reply_markup=CANCEL_KB,
        )
        return

    # Kuch aur text aaya to panel dikha do
    await show_panel(client, uid, chat_id)


async def finish_login(bot_client: Client, uid: int, chat_id: int, temp: Client):
    """OTP/Password ke baad session save karke forwarding engine start karo."""
    try:
        result = temp.export_session_string()
        if inspect.isawaitable(result):
            session_string = await result
        else:
            session_string = result
    except Exception as e:
        await bot_client.send_message(chat_id, f"❌ Session save nahi hua. Error: `{e}`")
        return

    u = get_user(uid)
    u["session_string"] = session_string
    u["phone"] = STATES.get(uid, {}).get("phone", "")
    # Purana msg_map naye session par kaam nahi karega — saaf rakho
    u.setdefault("msg_map", {})
    await persist()

    await drop_temp_client(uid)
    STATES.pop(uid, None)

    try:
        await start_user_client(uid)
    except Exception as e:
        await bot_client.send_message(
            chat_id,
            f"⚠️ Login ho gaya lekin engine start nahi hua: `{e}`\nBot restart par dobara try hoga.",
        )
        await show_panel(bot_client, uid, chat_id)
        return

    await bot_client.send_message(
        chat_id,
        "✅ **Login Successful!**\n\nAccount connected hai. Ab Add Source aur Add Dest karke Engine ON karo.",
    )
    await show_panel(bot_client, uid, chat_id)


async def send_delete_list(client: Client, uid: int, chat_id: int, kind: str, edit_msg_id: int | None = None):
    u = get_user(uid)
    items = u.get(kind, [])
    label = "Source" if kind == "sources" else "Dest"
    if not items:
        await client.send_message(chat_id, f"⚠️ Koi {label} add nahi hai.")
        return
    rows = []
    for idx, item in enumerate(items):
        name = item.get("title") or item.get("username") or str(item.get("id"))
        rows.append([InlineKeyboardButton(f"❌ {name}", callback_data=f"del:{kind}:{idx}")])
    rows.append([InlineKeyboardButton("◀️ Back", callback_data="back:panel")])
    del_text = f"➖ **Del {label}**\n\nJise hatana hai, uspar tap karo:"
    del_kb = InlineKeyboardMarkup(rows)
    if edit_msg_id:
        try:
            await client.edit_message_text(chat_id, edit_msg_id, del_text, reply_markup=del_kb)
            return
        except Exception:
            pass
    await client.send_message(chat_id, del_text, reply_markup=del_kb)


async def send_status(client: Client, uid: int, chat_id: int, edit_msg_id: int | None = None):
    u = get_user(uid)
    started = STARTED_AT.get(uid)
    uptime = ""
    if started:
        secs = int(time.time() - started)
        h, rem = divmod(secs, 3600)
        m, s = divmod(rem, 60)
        uptime = f"{h}h {m}m {s}s"
    else:
        uptime = "—"

    def fmt(items):
        if not items:
            return "  (koi nahi)"
        lines = []
        for it in items:
            name = it.get("title") or it.get("username") or str(it.get("id"))
            uname = f" @{it['username']}" if it.get("username") else ""
            lines.append(f"  • {name}{uname} (`{it['id']}`)")
        return "\n".join(lines)

    engine = "🟢 Running" if u.get("engine_running") else "🔴 Paused"
    delete_sync = "🟢 ON" if u.get("delete_sync") else "🔴 OFF"
    text = (
        "📊 **SYSTEM STATUS**\n"
        "\n"
        f"Account: {'🟢 Connected' if u.get('session_string') else '🔴 Not Connected'}\n"
        f"Phone: `{u.get('phone') or '—'}`\n"
        f"Engine: {engine}\n"
        f"Delete Sync: {delete_sync} | Mode: Strict Mono Only\n"
        f"Uptime: {uptime}\n"
        f"Forwarded Messages: {u.get('forwarded', 0)}\n"
        f"Delete-Synced: {u.get('deleted_synced', 0)}\n"
        "\n"
        f"**Sources ({len(u.get('sources', []))}):**\n{fmt(u.get('sources', []))}\n"
        "\n"
        f"**Dests ({len(u.get('dests', []))}):**\n{fmt(u.get('dests', []))}"
    )
    kb = panel_keyboard(u)
    if edit_msg_id:
        try:
            await client.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
            return
        except Exception:
            pass
    await client.send_message(chat_id, text, reply_markup=kb)


@bot.on_callback_query()
async def on_callback(client: Client, query):
    uid = query.from_user.id
    data = query.data or ""
    u = get_user(uid)

    if data.startswith("pick:"):
        _, kind, chat_id_raw = data.split(":", 2)
        uclient = USER_CLIENTS.get(uid)
        if not uclient:
            await query.answer("❌ Account connected nahi hai.", show_alert=True)
            return
        try:
            chat = await uclient.get_chat(int(chat_id_raw))
        except Exception as e:
            await query.answer(f"❌ Channel nahi mila: {e}", show_alert=True)
            return
        result = await save_chat_entry(uid, kind, chat)
        STATES.pop(uid, None)
        await query.answer(result.replace("**", "")[:180])
        try:
            await query.message.edit_text(result)
        except Exception:
            pass
        await show_panel(client, uid, query.message.chat.id)
        return

    if data == "back:panel":
        try:
            await query.answer()
        except Exception:
            pass
        await show_panel(client, uid, query.message.chat.id, edit_msg_id=query.message.id)
        return

    if data.startswith("del:"):
        _, kind, idx_raw = data.split(":", 2)
        try:
            idx = int(idx_raw)
            removed = u[kind].pop(idx)
        except Exception:
            await query.answer("⚠️ Ye item pehle hi hat gaya hai.", show_alert=True)
            return
        await persist()
        name = removed.get("title") or removed.get("username") or str(removed.get("id"))
        await query.answer(f"✅ Hataya gaya: {name}")
        try:
            await query.message.edit_text(f"✅ **{name}** hata diya gaya.")
        except Exception:
            pass
        await show_panel(client, uid, query.message.chat.id)
        return

    # ---- Inline panel buttons ----
    if data == "cancel":
        STATES.pop(uid, None)
        await drop_temp_client(uid)
        try:
            await query.answer("❌ Cancel ho gaya")
        except Exception:
            pass
        if u.get("session_string"):
            await show_panel(client, uid, query.message.chat.id, edit_msg_id=query.message.id)
        else:
            STATES[uid] = {"stage": "phone"}
            try:
                await query.message.edit_text("❌ Process cancel ho gaya.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
            except Exception:
                await client.send_message(query.message.chat.id, "❌ Process cancel ho gaya.\n\n" + ask_phone_text(), reply_markup=CANCEL_KB)
        return

    if data.startswith("panel:"):
        action = data.split(":", 1)[1]
        chat_id = query.message.chat.id
        edit_id = query.message.id
        if not u.get("session_string"):
            await query.answer("Pehle login karo", show_alert=True)
            STATES[uid] = {"stage": "phone"}
            try:
                await query.message.edit_text(ask_phone_text(), reply_markup=CANCEL_KB)
            except Exception:
                pass
            return
        if action == "add_source":
            STATES[uid] = {"stage": "add_source"}
            await query.answer("⏳ Channels load ho rahe hain...")
            await send_channel_picker(client, uid, chat_id, "sources", edit_msg_id=edit_id)
            return
        if action == "add_dest":
            STATES[uid] = {"stage": "add_dest"}
            await query.answer("⏳ Channels load ho rahe hain...")
            await send_channel_picker(client, uid, chat_id, "dests", edit_msg_id=edit_id)
            return
        if action == "del_source":
            await query.answer()
            await send_delete_list(client, uid, chat_id, "sources", edit_msg_id=edit_id)
            return
        if action == "del_dest":
            await query.answer()
            await send_delete_list(client, uid, chat_id, "dests", edit_msg_id=edit_id)
            return
        if action == "engine":
            u["engine_running"] = not u.get("engine_running", False)
            await persist()
            word = "🟢 Running" if u["engine_running"] else "🔴 Paused"
            extra = ""
            if u["engine_running"] and (not u.get("sources") or not u.get("dests")):
                extra = " | ⚠️ Source/Dest khaali hai"
            await query.answer(f"⚡ Engine {word}{extra}", show_alert=bool(extra))
            await show_panel(client, uid, chat_id, edit_msg_id=edit_id)
            return
        if action == "delete_sync":
            u["delete_sync"] = not u.get("delete_sync", True)
            await persist()
            word = "🟢 ON" if u["delete_sync"] else "🔴 OFF"
            await query.answer(f"🗑 Delete Sync {word}")
            await show_panel(client, uid, chat_id, edit_msg_id=edit_id)
            return
        if action == "status":
            await query.answer()
            await send_status(client, uid, chat_id, edit_msg_id=edit_id)
            return
        if action == "logout":
            await query.answer("🚪 Logout ho raha hai...")
            await stop_user_client(uid)
            u["session_string"] = ""
            u["phone"] = ""
            u["engine_running"] = False
            u["msg_map"] = {}
            STATES.pop(uid, None)
            await persist()
            STATES[uid] = {"stage": "phone"}
            logout_text = "🚪 **Logout Successful**\n\nAccount disconnect ho gaya hai. Dobara login ke liye phone number bhejo.\n\n" + ask_phone_text()
            try:
                await query.message.edit_text(logout_text, reply_markup=CANCEL_KB)
            except Exception:
                await client.send_message(chat_id, logout_text, reply_markup=CANCEL_KB)
            return

    await query.answer()


# ---------------------------------------------------------------------------
# Startup: purane sessions dobara connect karo
# ---------------------------------------------------------------------------

async def reconnect_all():
    ok = 0
    for uid_raw, u in list(DB.items()):
        if not u.get("session_string"):
            continue
        try:
            await start_user_client(int(uid_raw))
            ok += 1
        except Exception as e:
            print(f"[warn] User {uid_raw} reconnect fail: {e}")
    print(f"[info] {ok} account(s) reconnect hue.")


async def main():
    await bot.start()
    me = await bot.get_me()
    print(f"[info] Bot start: @{me.username}")
    print(f"[info] DATA_DIR={DATA_DIR} DATA_FILE={DATA_FILE} /data_exists={Path('/data').exists()} data_file_exists={DATA_FILE.exists()}", flush=True)
    # Startup par hi file bana do taaki /data volume par data.json turant
    # persist ho jaye (sessions baad me isi file me save hote hain).
    try:
        save_db(DB)
    except Exception as e:
        print(f"[warn] Startup save_db fail: {e}", flush=True)
    print(f"[info] ALLOWED_USER_IDS = {sorted(ALLOWED_USER_IDS) if ALLOWED_USER_IDS else 'KHAAALI (sab allowed)'}", flush=True)
    # /start par Menu button me commands dikhane ke liye
    try:
        from pyrogram.types import BotCommand
        await bot.set_bot_commands(
            [
                BotCommand("start", "Login / Panel kholo"),
                BotCommand("panel", "Panel dikhao"),
                BotCommand("status", "System status"),
                BotCommand("cancel", "Process cancel karo"),
                BotCommand("help", "Help"),
            ]
        )
    except Exception:
        pass
    await reconnect_all()
    print("[info] Krishna Forwarder chal raha hai. Band karne ke liye Ctrl+C.", flush=True)
    # Process ko zinda rakho — main() return kiya to bot band ho jayega.
    # idle() signal (SIGINT/SIGTERM) tak rukta hai, ye official tareeka hai.
    from pyrogram import idle
    await idle()


if __name__ == "__main__":
    # Official Pyrogram flow: run() hi loop + dispatcher + idle sambhalta hai.
    # (Pehle custom asyncio.run(main()) + Event.wait par handlers kabhi
    # register hi nahi ho rahe the, isliye koi command reply nahi karta tha.)
    bot.run(main())
