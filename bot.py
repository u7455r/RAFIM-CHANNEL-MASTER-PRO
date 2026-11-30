import os
import json
import sqlite3
import logging
import threading
import time
import random
from datetime import datetime, timedelta, timezone

from flask import Flask
from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, ReactionTypeEmoji, MessageOriginChannel
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)

# =========================================================
# RAFIM CHANNEL MASTER PRO
# Python + python-telegram-bot + SQLite + Render
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "8968939053:AAEzn0OnkcomEkqXuKgv8amRh1wlSpzBVJQ")
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "8298133943")
ADMIN_IDS = {int(x.strip()) for x in ADMIN_IDS_RAW.split(",") if x.strip().isdigit()}
DB_FILE = os.getenv("DB_FILE", "rafim_channel_master.db")
PORT = int(os.getenv("PORT", "10000"))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
log = logging.getLogger("rafim-channel-master")
app_web = Flask(__name__)

@app_web.get("/")
def home():
    return "RAFIM CHANNEL MASTER PRO is running ✅"

@app_web.get("/health")
def health():
    return {"status": "ok", "bot": "RAFIM CHANNEL MASTER PRO"}

def db():
    con = sqlite3.connect(DB_FILE, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
            joined_at TEXT
        );
        CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS channels(
            chat_id INTEGER PRIMARY KEY, title TEXT, username TEXT,
            owner_id INTEGER, added_at TEXT
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS auto_replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            keyword TEXT, reply TEXT
        );
        CREATE TABLE IF NOT EXISTS forward_rules(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            source_id INTEGER, destination_id INTEGER, enabled INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS scheduled_posts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            channel_id INTEGER, text TEXT, run_at TEXT, status TEXT DEFAULT 'pending'
        );
        CREATE TABLE IF NOT EXISTS posts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            channel_id INTEGER, message_id INTEGER, created_at TEXT, kind TEXT
        );
        CREATE TABLE IF NOT EXISTS giveaways(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            channel_id INTEGER, prize TEXT, message_id INTEGER,
            status TEXT DEFAULT 'active', created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS giveaway_entries(
            giveaway_id INTEGER, user_id INTEGER,
            PRIMARY KEY(giveaway_id,user_id)
        );
        CREATE TABLE IF NOT EXISTS templates(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER,
            name TEXT, body TEXT
        );
        CREATE TABLE IF NOT EXISTS audit(
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER,
            action TEXT, details TEXT, created_at TEXT
        );
        """)
        for aid in ADMIN_IDS:
            c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (aid,))
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('maintenance','0')")
        c.commit()

def is_admin(uid):
    with db() as c:
        return uid in ADMIN_IDS or c.execute(
            "SELECT 1 FROM admins WHERE user_id=?", (uid,)
        ).fetchone() is not None

def audit(uid, action, details=""):
    with db() as c:
        c.execute("INSERT INTO audit(actor_id,action,details,created_at) VALUES(?,?,?,?)",
                  (uid, action, details, datetime.now().isoformat(timespec="seconds")))
        c.commit()

def get_channels(uid):
    with db() as c:
        return c.execute(
            "SELECT * FROM channels WHERE owner_id=? OR ? IN (SELECT user_id FROM admins)",
            (uid, uid)
        ).fetchall()

def get_channel(chat_id):
    with db() as c:
        return c.execute("SELECT * FROM channels WHERE chat_id=?", (chat_id,)).fetchone()

def main_keyboard(uid):
    rows = [
        [KeyboardButton("📨 Auto Post"), KeyboardButton("⏰ Schedule Post")],
        [KeyboardButton("🔁 Auto Forward"), KeyboardButton("🎨 Post Designer")],
        [KeyboardButton("🎁 Giveaway"), KeyboardButton("❤️ Reaction Manager")],
        [KeyboardButton("📌 Pin & Post Manager"), KeyboardButton("📊 Analytics")],
        [KeyboardButton("🗑 Auto Delete"), KeyboardButton("👋 Welcome Message")],
        [KeyboardButton("💬 Auto Reply"), KeyboardButton("🧩 Post Templates")],
        [KeyboardButton("🗂 Schedule History"), KeyboardButton("📦 Backup")],
        [KeyboardButton("📢 My Channels"), KeyboardButton("⚙️ Settings")],
    ]
    if is_admin(uid):
        rows.append([KeyboardButton("🛡 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def admin_keyboard():
    return ReplyKeyboardMarkup([
        [KeyboardButton("➕ Add Channel Help"), KeyboardButton("➕ Add Admin")],
        [KeyboardButton("➖ Remove Admin"), KeyboardButton("📣 Broadcast")],
        [KeyboardButton("📈 Bot Statistics"), KeyboardButton("🔧 Maintenance")],
        [KeyboardButton("⬅️ Main Menu")]
    ], resize_keyboard=True)

def set_state(context, state, **data):
    context.user_data["state"] = state
    context.user_data["data"] = data

def clear_state(context):
    context.user_data.pop("state", None)
    context.user_data.pop("data", None)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    with db() as c:
        c.execute("INSERT OR IGNORE INTO users(user_id,username,first_name,joined_at) VALUES(?,?,?,?)",
                  (u.id, u.username or "", u.first_name or "", datetime.now().isoformat(timespec="seconds")))
        c.commit()
        maintenance = c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
    if maintenance == "1" and not is_admin(u.id):
        await update.message.reply_text("🛠 বটটি সাময়িক Maintenance Mode-এ আছে। পরে চেষ্টা করুন।")
        return
    await update.message.reply_text(
        "🚀 *RAFIM CHANNEL MASTER PRO*\\n\\nআপনার Telegram Channel পরিচালনার স্মার্ট কন্ট্রোল প্যানেল।\\n\\nপ্রথমে বটকে আপনার চ্যানেলে Admin করুন, তারপর চ্যানেলে `/addchannel` লিখুন।",
        reply_markup=main_keyboard(u.id), parse_mode="Markdown"
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📌 ব্যবহার:\\n"
        "1) বটকে চ্যানেলে Admin করুন।\\n"
        "2) চ্যানেলে /addchannel পাঠান।\\n"
        "3) ব্যক্তিগত চ্যাটে ফিরে ফিচার ব্যবহার করুন।\\n\\n"
        "চ্যানেল পোস্ট করার জন্য Post Messages, Pin করার জন্য Pin Messages, "
        "Forward-এর জন্য source ও destination channel-এ Admin permission দিন।"
    )

async def addchannel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("বটের Private Chat-এ /addchannel লিখুন, তারপর Channel-এর একটি Post Forward করুন।")
        return
    set_state(context, "add_channel_forward")
    await update.effective_message.reply_text(
        "আপনার Channel-এ বটকে Admin করার পর সেই Channel-এর একটি Post এখানে Forward করুন।\n"
        "Forward করা Post থেকে Channel শনাক্ত করে যুক্ত করা হবে।"
    )

async def register_forwarded_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid = update.effective_user.id
    if context.user_data.get("state") != "add_channel_forward":
        return
    origin = getattr(msg, "forward_origin", None)
    if not isinstance(origin, MessageOriginChannel):
        await msg.reply_text("এটি Channel Post থেকে Forward করা মেসেজ নয়। আবার Channel Post Forward করুন।")
        return
    chat = origin.chat
    try:
        member = await context.bot.get_chat_member(chat.id, context.bot.id)
        if member.status not in ("administrator", "creator"):
            await msg.reply_text("আগে বটকে এই Channel-এর Admin করুন, তারপর আবার Forward করুন।")
            return
    except Exception as e:
        await msg.reply_text(f"Channel যাচাই করা যায়নি: {e}")
        return
    with db() as c:
        c.execute("""INSERT INTO channels(chat_id,title,username,owner_id,added_at)
                     VALUES(?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET
                     title=excluded.title, username=excluded.username""",
                  (chat.id, chat.title or "", chat.username or "", uid,
                   datetime.now().isoformat(timespec="seconds")))
        c.commit()
    clear_state(context)
    await msg.reply_text(f"✅ Channel যুক্ত হয়েছে: {chat.title or chat.id}", reply_markup=main_keyboard(uid))

async def channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return
    source = get_channel(msg.chat_id)
    if not source:
        return
    with db() as c:
        rules = c.execute(
            "SELECT destination_id FROM forward_rules WHERE source_id=? AND enabled=1",
            (msg.chat_id,)
        ).fetchall()
    for r in rules:
        try:
            await context.bot.copy_message(
                chat_id=r["destination_id"], from_chat_id=msg.chat_id,
                message_id=msg.message_id
            )
        except Exception as e:
            log.warning("Auto-forward failed: %s", e)

async def my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Registration is done explicitly with /addchannel after bot is promoted.
    pass

async def choose_channel(update, context, purpose, extra=None):
    uid = update.effective_user.id
    channels = get_channels(uid)
    if not channels:
        await update.message.reply_text(
            "❗ এখনো কোনো Channel যুক্ত করা হয়নি।\\n"
            "বটকে Channel Admin করুন, তারপর Channel-এর মধ্যে /addchannel পাঠান।"
        )
        return
    buttons = []
    for ch in channels:
        label = (ch["title"] or str(ch["chat_id"]))[:30]
        buttons.append([InlineKeyboardButton(label, callback_data=f"pick:{purpose}:{ch['chat_id']}")])
    if extra:
        context.user_data["data"] = extra
    await update.message.reply_text("একটি Channel নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(buttons))

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data
    if data.startswith("pick:"):
        _, purpose, raw_id = data.split(":")
        channel_id = int(raw_id)
        ch = get_channel(channel_id)
        if not ch or (ch["owner_id"] != uid and not is_admin(uid)):
            await q.edit_message_text("এই Channel ব্যবহারের অনুমতি নেই।")
            return
        context.user_data["data"] = {"channel_id": channel_id}
        if purpose == "post":
            set_state(context, "post_text", channel_id=channel_id)
            await q.edit_message_text("এখন Channel-এ পাঠানোর Text লিখুন অথবা একটি ছবি/ভিডিও Caption সহ পাঠান। (বর্তমান ভার্সনে Text Post সমর্থিত)")
        elif purpose == "schedule":
            set_state(context, "schedule_text", channel_id=channel_id)
            await q.edit_message_text("Scheduled Post-এর Text পাঠান।")
        elif purpose == "delete":
            set_state(context, "delete_minutes", channel_id=channel_id)
            await q.edit_message_text("পোস্ট পাঠানোর কত মিনিট পর Auto Delete হবে? সংখ্যা লিখুন।")
        elif purpose == "pin":
            set_state(context, "pin_message", channel_id=channel_id)
            await q.edit_message_text("Pin করতে Channel-এর Message ID লিখুন।")
        elif purpose == "giveaway":
            set_state(context, "giveaway_prize", channel_id=channel_id)
            await q.edit_message_text("Giveaway-এর Prize/বিবরণ লিখুন।")
        elif purpose == "react":
            set_state(context, "react_message", channel_id=channel_id)
            await q.edit_message_text("যে পোস্টে Reaction দিতে চান তার Message ID লিখুন।")
        elif purpose == "forward_source":
            context.user_data["forward_source"] = channel_id
            await q.edit_message_text("এখন Destination Channel নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton((x["title"] or str(x["chat_id"]))[:30],
                 callback_data=f"pick:forward_dest:{x['chat_id']}")]
                for x in get_channels(uid) if x["chat_id"] != channel_id
            ]))
        elif purpose == "forward_dest":
            source_id = context.user_data.pop("forward_source", None)
            if not source_id:
                await q.edit_message_text("Source Channel পাওয়া যায়নি। আবার চেষ্টা করুন।")
                return
            with db() as c:
                c.execute("INSERT INTO forward_rules(owner_id,source_id,destination_id) VALUES(?,?,?)",
                          (uid, source_id, channel_id))
                c.commit()
            audit(uid, "forward_rule_added", f"{source_id}->{channel_id}")
            await q.edit_message_text("✅ Auto Forward Rule চালু হয়েছে।")
        elif purpose == "welcome":
            set_state(context, "welcome_text", channel_id=channel_id)
            await q.edit_message_text("Linked Discussion Group-এর জন্য Welcome Message লিখুন। Channel নয়, Group যুক্ত করুন।")
        elif purpose == "analytics":
            with db() as c:
                total = c.execute("SELECT COUNT(*) n FROM posts WHERE channel_id=?", (channel_id,)).fetchone()["n"]
                scheduled = c.execute("SELECT COUNT(*) n FROM scheduled_posts WHERE channel_id=? AND status='pending'", (channel_id,)).fetchone()["n"]
                giveaways = c.execute("SELECT COUNT(*) n FROM giveaways WHERE channel_id=?", (channel_id,)).fetchone()["n"]
            await q.edit_message_text(
                f"📊 Channel Analytics\\n\\nPost sent by bot: {total}\\nPending schedules: {scheduled}\\nGiveaways created: {giveaways}\\n\\nনোট: Telegram-এর প্রকৃত View Count সব পোস্টের জন্য Bot API থেকে পাওয়া যায় না।"
            )
        elif purpose == "designer":
            set_state(context, "designer_text", channel_id=channel_id)
            await q.edit_message_text("পোস্টের মূল Text লিখুন।")
        elif purpose == "template":
            set_state(context, "template_name", channel_id=channel_id)
            await q.edit_message_text("Template-এর নাম লিখুন।")
        return

    if data.startswith("give:"):
        gid = int(data.split(":")[1])
        with db() as c:
            g = c.execute("SELECT * FROM giveaways WHERE id=? AND status='active'", (gid,)).fetchone()
            if not g:
                await q.edit_message_text("এই Giveaway আর সক্রিয় নেই।")
                return
            c.execute("INSERT OR IGNORE INTO giveaway_entries(giveaway_id,user_id) VALUES(?,?)",
                      (gid, uid))
            c.commit()
            count = c.execute("SELECT COUNT(*) n FROM giveaway_entries WHERE giveaway_id=?", (gid,)).fetchone()["n"]
        await q.answer("আপনার অংশগ্রহণ রেকর্ড হয়েছে!", show_alert=True)
        try:
            await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"🎉 Join Giveaway ({count})", callback_data=f"give:{gid}")]
            ]))
        except Exception:
            pass
        return

async def schedule_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    payload = job.data
    try:
        sent = await context.bot.send_message(chat_id=payload["channel_id"], text=payload["text"])
        with db() as c:
            c.execute("UPDATE scheduled_posts SET status='sent' WHERE id=?", (payload["id"],))
            c.execute("INSERT INTO posts(owner_id,channel_id,message_id,created_at,kind) VALUES(?,?,?,?,?)",
                      (payload["owner_id"], payload["channel_id"], sent.message_id,
                       datetime.now().isoformat(timespec="seconds"), "scheduled"))
            c.commit()
    except Exception as e:
        log.exception("Scheduled post failed")
        with db() as c:
            c.execute("UPDATE scheduled_posts SET status='failed' WHERE id=?", (payload["id"],))
            c.commit()

def restore_scheduled_jobs(application):
    with db() as c:
        rows = c.execute("SELECT * FROM scheduled_posts WHERE status='pending'").fetchall()
    now = datetime.now()
    for row in rows:
        try:
            run_at = datetime.fromisoformat(row["run_at"])
            delay = max(1, (run_at - now).total_seconds())
            application.job_queue.run_once(
                schedule_job, delay,
                data={"id": row["id"], "owner_id": row["owner_id"],
                      "channel_id": row["channel_id"], "text": row["text"]}
            )
        except Exception as e:
            log.warning("Could not restore scheduled post %s: %s", row["id"], e)

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    text = update.message.text or ""
    state = context.user_data.get("state")
    data = context.user_data.get("data", {})

    with db() as c:
        maintenance = c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
    if maintenance == "1" and not is_admin(uid):
        await update.message.reply_text("🛠 বট Maintenance Mode-এ আছে।")
        return

    if text in ("⬅️ Main Menu", "🏠 Main Menu", "/cancel"):
        clear_state(context)
        await update.message.reply_text("Main Menu", reply_markup=main_keyboard(uid))
        return

    if text == "📨 Auto Post":
        await choose_channel(update, context, "post"); return
    if text == "⏰ Schedule Post":
        await choose_channel(update, context, "schedule"); return
    if text == "🔁 Auto Forward":
        await choose_channel(update, context, "forward_source"); return
    if text == "🎨 Post Designer":
        await choose_channel(update, context, "designer"); return
    if text == "🎁 Giveaway":
        await choose_channel(update, context, "giveaway"); return
    if text == "❤️ Reaction Manager":
        await choose_channel(update, context, "react"); return
    if text == "📌 Pin & Post Manager":
        await choose_channel(update, context, "pin"); return
    if text == "📊 Analytics":
        await choose_channel(update, context, "analytics"); return
    if text == "🗑 Auto Delete":
        await choose_channel(update, context, "delete"); return
    if text == "👋 Welcome Message":
        await choose_channel(update, context, "welcome"); return
    if text == "🧩 Post Templates":
        await choose_channel(update, context, "template"); return
    if text == "🗂 Schedule History":
        with db() as c:
            rows = c.execute("SELECT id,channel_id,run_at,status FROM scheduled_posts WHERE owner_id=? ORDER BY id DESC LIMIT 15", (uid,)).fetchall()
        if not rows:
            await update.message.reply_text("এখনো কোনো Scheduled Post নেই।"); return
        lines = ["🗂 আপনার Scheduled Post History:"]
        lines += [f"#{r['id']} | {r['channel_id']} | {r['run_at']} | {r['status']}" for r in rows]
        await update.message.reply_text("\\n".join(lines)); return
    if text == "📦 Backup":
        if not is_admin(uid):
            await update.message.reply_text("শুধু Admin Backup নিতে পারবেন।"); return
        await send_backup(update, context); return
    if text == "📢 My Channels":
        rows = get_channels(uid)
        if not rows:
            await update.message.reply_text("কোনো Channel যুক্ত নেই।"); return
        await update.message.reply_text("\\n".join([f"• {r['title']} ({r['chat_id']})" for r in rows])); return
    if text == "⚙️ Settings":
        await update.message.reply_text("⚙️ Settings\\n/addchannel — Channel-এর ভিতরে পাঠান\\n/cancel — চলমান কাজ বাতিল"); return
    if text == "🛡 Admin Panel":
        if is_admin(uid):
            await update.message.reply_text("🛡 Admin Panel", reply_markup=admin_keyboard())
        else:
            await update.message.reply_text("Access denied.")
        return

    # Admin panel actions
    if text == "➕ Add Channel Help" and is_admin(uid):
        await update.message.reply_text("বটকে আপনার Channel-এ Admin করুন, তারপর Channel-এর ভিতরে /addchannel পাঠান।")
        return
    if text == "➕ Add Admin" and is_admin(uid):
        set_state(context, "add_admin")
        await update.message.reply_text("নতুন Admin-এর Telegram numeric User ID পাঠান।")
        return
    if text == "➖ Remove Admin" and is_admin(uid):
        set_state(context, "remove_admin")
        await update.message.reply_text("যে Admin সরাবেন তার numeric User ID পাঠান।")
        return
    if text == "📣 Broadcast" and is_admin(uid):
        set_state(context, "broadcast")
        await update.message.reply_text("সব বট ব্যবহারকারীকে পাঠানোর Text লিখুন।")
        return
    if text == "📈 Bot Statistics" and is_admin(uid):
        with db() as c:
            users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            channels = c.execute("SELECT COUNT(*) n FROM channels").fetchone()["n"]
            posts = c.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"]
            admins = c.execute("SELECT COUNT(*) n FROM admins").fetchone()["n"]
        await update.message.reply_text(f"📈 Bot Statistics\\nUsers: {users}\\nChannels: {channels}\\nBot-sent posts: {posts}\\nAdmins: {admins}")
        return
    if text == "🔧 Maintenance" and is_admin(uid):
        with db() as c:
            current = c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
            new = "0" if current == "1" else "1"
            c.execute("UPDATE settings SET value=? WHERE key='maintenance'", (new,))
            c.commit()
        await update.message.reply_text("Maintenance Mode: " + ("ON" if new == "1" else "OFF"))
        return

    if state == "post_text":
        channel_id = data["channel_id"]
        try:
            sent = await context.bot.send_message(channel_id, text)
            with db() as c:
                c.execute("INSERT INTO posts(owner_id,channel_id,message_id,created_at,kind) VALUES(?,?,?,?,?)",
                          (uid, channel_id, sent.message_id, datetime.now().isoformat(timespec="seconds"), "manual"))
                c.commit()
            audit(uid, "post_sent", str(channel_id))
            clear_state(context)
            await update.message.reply_text("✅ পোস্ট সফলভাবে প্রকাশিত হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception as e:
            await update.message.reply_text(f"❌ পোস্ট করা যায়নি: {e}")
        return

    if state == "schedule_text":
        context.user_data["data"]["text"] = text
        set_state(context, "schedule_minutes", **context.user_data["data"])
        await update.message.reply_text("কত মিনিট পরে পোস্ট হবে? শুধু সংখ্যা লিখুন।")
        return
    if state == "schedule_minutes":
        try:
            minutes = int(text)
            if minutes < 1 or minutes > 43200:
                raise ValueError()
            run_at = datetime.now() + timedelta(minutes=minutes)
            with db() as c:
                cur = c.execute("INSERT INTO scheduled_posts(owner_id,channel_id,text,run_at,status) VALUES(?,?,?,?,?)",
                                (uid, data["channel_id"], data["text"], run_at.isoformat(timespec="seconds"), "pending"))
                pid = cur.lastrowid
                c.commit()
            context.application.job_queue.run_once(
                schedule_job, minutes * 60,
                data={"id": pid, "owner_id": uid, "channel_id": data["channel_id"], "text": data["text"]}
            )
            clear_state(context)
            await update.message.reply_text(f"⏰ Scheduled! পোস্টটি {minutes} মিনিট পরে প্রকাশিত হবে।", reply_markup=main_keyboard(uid))
        except ValueError:
            await update.message.reply_text("১ থেকে ৪৩২০০ মিনিটের মধ্যে একটি সংখ্যা দিন।")
        return

    if state == "delete_minutes":
        try:
            mins = int(text)
            if mins < 1 or mins > 10080: raise ValueError()
            channel_id = data["channel_id"]
            sent = await context.bot.send_message(channel_id, "🗑 Auto-delete test post (আপনার নির্ধারিত সময়ে মুছে যাবে)।")
            context.job_queue.run_once(delete_message_job, mins*60,
                                       data={"chat_id": channel_id, "message_id": sent.message_id})
            clear_state(context)
            await update.message.reply_text(f"✅ পরীক্ষামূলক Auto Delete Post পাঠানো হয়েছে; {mins} মিনিট পরে মুছবে।", reply_markup=main_keyboard(uid))
        except ValueError:
            await update.message.reply_text("১ থেকে ১০০৮০ মিনিটের সংখ্যা দিন।")
        except Exception as e:
            await update.message.reply_text(f"❌ Auto Delete চালু হয়নি: {e}")
        return

    if state == "pin_message":
        try:
            mid = int(text)
            await context.bot.pin_chat_message(data["channel_id"], mid, disable_notification=True)
            clear_state(context)
            await update.message.reply_text("📌 পোস্ট Pin করা হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception as e:
            await update.message.reply_text(f"❌ Pin করা যায়নি: {e}")
        return

    if state == "giveaway_prize":
        channel_id = data["channel_id"]
        with db() as c:
            cur = c.execute("INSERT INTO giveaways(owner_id,channel_id,prize,created_at) VALUES(?,?,?,?)",
                            (uid, channel_id, text, datetime.now().isoformat(timespec="seconds")))
            gid = cur.lastrowid
            c.commit()
        sent = await context.bot.send_message(
            channel_id, f"🎁 GIVEAWAY\\n\\n🏆 Prize: {text}\\n\\nঅংশগ্রহণ করতে নিচের বাটনে চাপ দিন!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎉 Join Giveaway (0)", callback_data=f"give:{gid}")]])
        )
        with db() as c:
            c.execute("UPDATE giveaways SET message_id=? WHERE id=?", (sent.message_id, gid)); c.commit()
        clear_state(context)
        await update.message.reply_text("✅ Giveaway প্রকাশিত হয়েছে। Winner নির্বাচন করতে Admin-কে /pickwinner GIVEAWAY_ID ব্যবহার করতে হবে।", reply_markup=main_keyboard(uid))
        return

    if state == "react_message":
        try:
            mid = int(text)
            set_state(context, "react_emoji", channel_id=data["channel_id"], message_id=mid)
            await update.message.reply_text("একটি Emoji দিন (যেমন 👍 অথবা ❤️)।")
        except ValueError:
            await update.message.reply_text("সঠিক Message ID দিন।")
        return
    if state == "react_emoji":
        try:
            await context.bot.set_message_reaction(
                chat_id=data["channel_id"], message_id=data["message_id"],
                reaction=[ReactionTypeEmoji(emoji=text[:8])]
            )
            clear_state(context)
            await update.message.reply_text("❤️ Reaction সেট করা হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception as e:
            await update.message.reply_text(f"❌ Reaction সেট করা যায়নি: {e}")
        return

    if state == "designer_text":
        body = f"✨━━━━━━━━━━━━✨\\n{text}\\n✨━━━━━━━━━━━━✨\\n\\n📢 @YourChannel"
        try:
            sent = await context.bot.send_message(data["channel_id"], body)
            with db() as c:
                c.execute("INSERT INTO posts(owner_id,channel_id,message_id,created_at,kind) VALUES(?,?,?,?,?)",
                          (uid, data["channel_id"], sent.message_id, datetime.now().isoformat(timespec="seconds"), "designer"))
                c.commit()
            clear_state(context)
            await update.message.reply_text("🎨 Styled post published.", reply_markup=main_keyboard(uid))
        except Exception as e:
            await update.message.reply_text(f"❌ {e}")
        return

    if state == "welcome_text":
        with db() as c:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                      (f"welcome:{data['channel_id']}", text))
            c.commit()
        clear_state(context)
        await update.message.reply_text("✅ Welcome Message সংরক্ষিত। এটি Linked Group-এ কাজ করবে; বটকে সেখানে Admin করুন।", reply_markup=main_keyboard(uid))
        return

    if state == "template_name":
        set_state(context, "template_body", channel_id=data["channel_id"], name=text)
        await update.message.reply_text("এখন Template-এর Text লিখুন।")
        return
    if state == "template_body":
        with db() as c:
            c.execute("INSERT INTO templates(owner_id,name,body) VALUES(?,?,?)",
                      (uid, data["name"], text)); c.commit()
        clear_state(context)
        await update.message.reply_text("✅ Template সংরক্ষিত হয়েছে।", reply_markup=main_keyboard(uid))
        return

    if state == "add_admin" and is_admin(uid):
        try:
            new_id = int(text)
            with db() as c:
                c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (new_id,)); c.commit()
            clear_state(context)
            await update.message.reply_text("✅ Admin যুক্ত হয়েছে।")
        except ValueError:
            await update.message.reply_text("Numeric User ID দিন।")
        return
    if state == "remove_admin" and is_admin(uid):
        try:
            remove_id = int(text)
            if remove_id in ADMIN_IDS:
                await update.message.reply_text("Primary Admin সরানো যাবে না।"); return
            with db() as c:
                c.execute("DELETE FROM admins WHERE user_id=?", (remove_id,)); c.commit()
            clear_state(context)
            await update.message.reply_text("✅ Admin সরানো হয়েছে।")
        except ValueError:
            await update.message.reply_text("Numeric User ID দিন।")
        return
    if state == "broadcast" and is_admin(uid):
        with db() as c:
            users = c.execute("SELECT user_id FROM users").fetchall()
        ok = 0
        for row in users:
            try:
                await context.bot.send_message(row["user_id"], text)
                ok += 1
                await asyncio_sleep(0.04)
            except Exception:
                pass
        clear_state(context)
        await update.message.reply_text(f"📣 Broadcast সম্পন্ন। সফল: {ok}/{len(users)}")
        return

    # Auto-reply keywords for private bot chat
    with db() as c:
        replies = c.execute("SELECT keyword,reply FROM auto_replies").fetchall()
    for r in replies:
        if r["keyword"].lower() in text.lower():
            await update.message.reply_text(r["reply"])
            return

    await update.message.reply_text("মেনু থেকে একটি ফিচার নির্বাচন করুন।", reply_markup=main_keyboard(uid))

async def asyncio_sleep(seconds):
    import asyncio
    await asyncio.sleep(seconds)

async def delete_message_job(context: ContextTypes.DEFAULT_TYPE):
    d = context.job.data
    try:
        await context.bot.delete_message(d["chat_id"], d["message_id"])
    except Exception as e:
        log.warning("Auto-delete failed: %s", e)

async def new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.new_chat_members:
        return
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (f"welcome:{msg.chat_id}",)).fetchone()
    if row:
        for member in msg.new_chat_members:
            try:
                await msg.reply_text(row["value"].replace("{name}", member.first_name or "বন্ধু"))
            except Exception:
                pass

async def pickwinner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("ব্যবহার: /pickwinner GIVEAWAY_ID")
        return
    try:
        gid = int(context.args[0])
        with db() as c:
            entries = c.execute("SELECT user_id FROM giveaway_entries WHERE giveaway_id=?", (gid,)).fetchall()
            if not entries:
                await update.message.reply_text("এই Giveaway-তে কেউ অংশ নেয়নি।"); return
            winner = random.choice(entries)["user_id"]
            c.execute("UPDATE giveaways SET status='completed' WHERE id=?", (gid,))
            c.commit()
        await update.message.reply_text(f"🏆 Giveaway #{gid} Winner User ID: {winner}")
    except Exception as e:
        await update.message.reply_text(f"ত্রুটি: {e}")

async def addreply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("শুধু Admin এই কমান্ড ব্যবহার করতে পারবেন।"); return
    if len(context.args) < 2:
        await update.message.reply_text("ব্যবহার: /addreply keyword উত্তর")
        return
    keyword = context.args[0]
    reply = " ".join(context.args[1:])
    with db() as c:
        c.execute("INSERT INTO auto_replies(owner_id,keyword,reply) VALUES(?,?,?)",
                  (update.effective_user.id, keyword, reply)); c.commit()
    await update.message.reply_text("✅ Auto Reply keyword সংরক্ষিত হয়েছে।")

async def listchannels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_channels(update.effective_user.id)
    if not rows:
        await update.message.reply_text("কোনো Channel নেই।")
    else:
        await update.message.reply_text("\\n".join(f"{r['title']} — {r['chat_id']}" for r in rows))

async def send_backup(update, context):
    with db() as c:
        dump = {}
        for table in ["users","admins","channels","settings","auto_replies","forward_rules",
                      "scheduled_posts","posts","giveaways","giveaway_entries","templates","audit"]:
            dump[table] = [dict(row) for row in c.execute(f"SELECT * FROM {table}").fetchall()]
    path = f"backup_{update.effective_user.id}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dump, f, ensure_ascii=False, indent=2)
    try:
        with open(path, "rb") as f:
            await update.message.reply_document(f, filename="rafim_channel_master_backup.json",
                                                 caption="📦 RAFIM CHANNEL MASTER PRO Backup")
    finally:
        try: os.remove(path)
        except OSError: pass

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled exception", exc_info=context.error)

def run_web():
    app_web.run(host="0.0.0.0", port=PORT, use_reloader=False)

def main():
    if BOT_TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("BOT_TOKEN সেট করুন: Render Environment Variables অথবা bot.py-তে token বসান।")
    init_db()
    threading.Thread(target=run_web, daemon=True).start()
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("addchannel", addchannel_command))
    application.add_handler(CommandHandler("pickwinner", pickwinner))
    application.add_handler(CommandHandler("addreply", addreply))
    application.add_handler(CommandHandler("channels", listchannels))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member))
    application.add_handler(MessageHandler(filters.FORWARDED, register_forwarded_channel))
    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    application.add_error_handler(error_handler)
    restore_scheduled_jobs(application)
    log.info("RAFIM CHANNEL MASTER PRO starting...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
