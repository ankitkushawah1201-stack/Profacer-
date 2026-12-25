#!/usr/bin/env python3
"""
Krishna Forwarder Bot
---------------------
Ek Telegram user-account based auto-forwarder bot.

Flow (bilkul @Testsbeushbot jaisa):
  /start -> Phone Number (+country code) -> OTP (space ke saath) -> 2FA Password (agar on hai)
  -> Panel: Add Source / Add Dest / Engine Toggle / Delete Sync Toggle / System Status / Logout

Source channel/group ke naye messages tumhare Dest channel/group me auto-copy hote hain.
MONO-ONLY mode: pure text me jo hissa mono (code/pre) format me hoga sirf wahi forward hoga.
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
from pyrogram import Client, enums, filters
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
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

def _entity_type_str(ent) -> str:
    try:
        return str(getattr(ent.type, "value", ent.type)).lower()
    except Exception:
        return ""


def _is_mono_entity(ent) -> bool:
    """CODE ya PRE entity ho to True (Telegram mono/code formatting)."""
    try:
        if ent.type in (enums.MessageEntityType.CODE, enums.MessageEntityType.PRE):
            return True
    except Exception:
        pass
    s = _entity_type_str(ent)
    return ("code" in s) or ("pre" in s)


def _utf16_slice(text: str, offset: int, length: int) -> str:
    """Telegram entities UTF-16 code units me offset/length dete hain.
    Emoji wale text par Python slicing galat padegi, isliye UTF-16 se kaato."""
    try:
        raw = text.encode("utf-16-le", errors="ignore")
        chunk = raw[offset * 2:(offset + length) * 2]
        return chunk.decode("utf-16-le", errors="ignore")
    except Exception:
        return text[offset:offset + length]


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le", errors="ignore")) // 2


def extract_mono_only(full_text: str, entities):
    """Pure text se sirf mono (code/pre) wale hisse nikalo.
    Return: (mono_text, [MessageEntity...]) ya (None, []) agar kuch mono na mile."""
    if not full_text or not entities:
        return None, []
    mono = [e for e in entities if _is_mono_entity(e)]
    if not mono:
        return None, []
    # order maintain karo, overlap hatao
    mono = sorted(mono, key=lambda e: getattr(e, "offset", 0))
    parts = []
    new_entities = []
    cursor = 0  # utf16 cursor in new text
    for ent in mono:
        off = int(getattr(ent, "offset", 0))
        ln = int(getattr(ent, "length", 0))
        if ln <= 0:
            continue
        piece = _utf16_slice(full_text, off, ln)
        if not piece:
            continue
        if parts:
            parts.append("\n")
            cursor += 1
        parts.append(piece)
        new_entities.append(
            MessageEntity(type=enums.MessageEntityType.CODE, offset=cursor, length=_utf16_len(piece))
        )
        cursor += _utf16_len(piece)
    mono_text = "".join(parts).strip()
    if not mono_text:
        return None, []
    # strip ke baad offsets adjust karne ki zaroorat nahi kyunki piece khud trim nahi hue;
    # lekin agar leading/trailing space aaya ho to entities phir bhi valid rahenge.
    return mono_text, new_entities


def _sent_id(copied) -> int | None:
    if copied is None:
        return None
    if hasattr(copied, "id"):
        return copied.id
    try:
        return copied[0].id
    except Exception:
        return None


def mono_to_markdown(mono_text: str, mono_entities) -> str:
    """Mono hisso ko backtick me lapet kar Markdown text banao.
    Ye fallback hai — entities kabhi fail ho jayein to bhi mono text
    dest par mono format me hi jayega."""
    if not mono_entities:
        return "`" + mono_text.replace("`", "") + "`"
    # entities offset/length utf16 me hain; pieces ko order me nikalo
    pieces = []
    # mono_text me hisse "\n" se jude hain, entities unhi positions par hain.
    # Simple tareeka: har entity ka piece mono_text se utf16 slice karke lo.
    for ent in mono_entities:
        try:
            off = int(getattr(ent, "offset", 0)); ln = int(getattr(ent, "length", 0))
            piece = _utf16_slice(mono_text, off, ln)
        except Exception:
            piece = ""
        if piece:
            pieces.append("`" + piece.replace("`", "") + "`")
    if pieces:
        return "\n".join(pieces)
    return "`" + mono_text.replace("`", "") + "`"


async def _send_mono_text_plain(client: Client, dest_id: int, mono_text: str, mono_entities):
    """Mono text bhejne ke 3 tareeke try karo — entities, markdown, plain."""
    # 1) entities ke saath
    try:
        return await client.send_message(
            chat_id=dest_id,
            text=mono_text,
            entities=mono_entities,
            disable_web_page_preview=True,
        )
    except Exception as e1:
        print(f"[mono] entities send fail dest={dest_id}: {e1}", flush=True)
    # 2) markdown backtick ke saath
    try:
        md = mono_to_markdown(mono_text, mono_entities)
        return await client.send_message(
            chat_id=dest_id,
            text=md,
            parse_mode=enums.ParseMode.MARKDOWN,
            disable_web_page_preview=True,
        )
    except Exception as e2:
        print(f"[mono] markdown send fail dest={dest_id}: {e2}", flush=True)
    # 3) bilkul plain mono text (backtick ke bina)
    return await client.send_message(
        chat_id=dest_id,
        text=mono_text,
        disable_web_page_preview=True,
    )


async def _send_mono_to_dest(client: Client, dest_id: int, message: Message, mono_text: str, mono_entities):
    """Mono text dest par bhejo. Agar original message me media hai to media
    ke saath mono caption bhej do, warna plain text message."""
    caption_limit = 1024
    is_caption = bool(
        getattr(message, "photo", None) or getattr(message, "video", None)
        or getattr(message, "document", None) or getattr(message, "animation", None)
        or getattr(message, "audio", None) or getattr(message, "voice", None)
        or getattr(message, "video_note", None)
    )
    # Caption limit se lamba ho to caption me pura nahi jayega — pehle text
    # alag se bhejkar phir bina caption media bhejna safe rahega. Simple rakho:
    # caption_entities ke saath copy_message caption override use karo.
    if is_caption and _utf16_len(mono_text) <= caption_limit:
        try:
            return await client.copy_message(
                chat_id=dest_id,
                from_chat_id=message.chat.id,
                message_id=message.id,
                caption=mono_text,
                caption_entities=mono_entities,
            )
        except Exception as e_cap:
            print(f"[mono] copy caption fail dest={dest_id}: {e_cap}", flush=True)
            # caption entities fail hue to markdown caption try karo
            try:
                return await client.copy_message(
                    chat_id=dest_id,
                    from_chat_id=message.chat.id,
                    message_id=message.id,
                    caption=mono_to_markdown(mono_text, mono_entities),
                    parse_mode=enums.ParseMode.MARKDOWN,
                )
            except Exception as e_cap2:
                print(f"[mono] markdown caption fail dest={dest_id}: {e_cap2}", flush=True)
            # dono fail — neeche text+media wale raste par gir jao
    if is_caption:
        # pehle mono text, phir media bina caption
        sent_text = await _send_mono_text_plain(client, dest_id, mono_text, mono_entities)
        copied_media = await client.copy_message(
            chat_id=dest_id,
            from_chat_id=message.chat.id,
            message_id=message.id,
            caption="",
            caption_entities=[],
        )
        # caller ko text wala id map karega; media id bhi map karna hai —
        # isliye ek chhota wrapper type mat banao, dono ids tuple me return
        # karne ke liye attribute lagao.
        try:
            sent_text._extra_media_id = _sent_id(copied_media)
        except Exception:
            pass
        return sent_text
    return await _send_mono_text_plain(client, dest_id, mono_text, mono_entities)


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

        # ---- MONO ONLY: pure text me sirf mono (code/pre) wala hissa forward hoga ----
        full_text = ""
        full_entities = []
        if getattr(message, "text", None):
            full_text = str(message.text)
            full_entities = list(getattr(message, "entities", None) or [])
        elif getattr(message, "caption", None):
            full_text = str(message.caption)
            full_entities = list(getattr(message, "caption_entities", None) or [])
        mono_text, mono_entities = extract_mono_only(full_text, full_entities)
        if not mono_text:
            # Debug: kya entities aayi thi, taaki Railway logs me dikhe
            try:
                dbg = [(str(getattr(e, "type", "?")), getattr(e, "offset", None), getattr(e, "length", None)) for e in full_entities]
            except Exception:
                dbg = []
            print(f"[mono] skip: mono nahi mila chat={message.chat.id} text={full_text[:60]!r} entities={dbg}", flush=True)
            return
        print(f"[mono] mila chat={message.chat.id} mono={mono_text[:60]!r}", flush=True)

        for dest in u["dests"]:
            dest_id = dest["id"]
            copied = None
            try:
                copied = await _send_mono_to_dest(client, dest_id, message, mono_text, mono_entities)
            except FloodWait as e:
                await asyncio.sleep(min(e.value, 60))
                try:
                    copied = await _send_mono_to_dest(client, dest_id, message, mono_text, mono_entities)
                except Exception:
                    continue
            except Exception as e_send:
                print(f"[mono] send fail dest={dest_id} err={e_send}", flush=True)
                continue

            if copied:
                dest_msg_id = _sent_id(copied)
                key = f"{message.chat.id}:{message.id}"
                if dest_msg_id:
                    u.setdefault("msg_map", {}).setdefault(key, []).append([dest_id, dest_msg_id])
                # caption limit case me media wala extra message bhi map karo
                extra_id = getattr(copied, "_extra_media_id", None)
                if extra_id:
                    u.setdefault("msg_map", {}).setdefault(key, []).append([dest_id, extra_id])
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

# Bot session DATA_DIR (/data volume) par save hoga — pehle BASE_DIR (/app)
# me tha jo har deploy par udd jata tha, isliye har restart par bot dobara
# login karta tha aur FLOOD_WAIT crash loop ban gaya tha.
bot = Client(
    name="krishna_forwarder_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=str(DATA_DIR),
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
    # FloodWait par crash mat karo — Telegram ne rok lagayi hai to utna
    # wait karke dobara try karo. Pehle restart loop se wait badhta gaya.
    for _attempt in range(30):
        try:
            await bot.start()
            break
        except FloodWait as e:
            wait_s = int(getattr(e, "value", 60) or 60)
            print(f"[flood] Bot login par {wait_s} sec FloodWait — wait karke retry...", flush=True)
            await asyncio.sleep(wait_s + 5)
        except Exception as e:
            print(f"[warn] bot.start fail (attempt {_attempt+1}): {e}", flush=True)
            await asyncio.sleep(10)
    else:
        raise RuntimeError("Bot start nahi hua — FloodWait retry khatm.")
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
