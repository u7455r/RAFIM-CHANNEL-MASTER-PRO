import os
import json
import asyncio
import sqlite3
import logging
import threading
import random
from datetime import datetime, timedelta

from flask import Flask, jsonify
from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReactionTypeEmoji, MessageOriginChannel
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)

# =====================================================
# RAFIM CHANNEL MASTER PRO - FINAL
# Python 3.12 | python-telegram-bot 21.11.1
# Keep the existing SQLite database; migrations are additive.
# =====================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "8968939053:AAEzn0OnkcomEkqXuKgv8amRh1wlSpzBVJQ").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "8298133943").split(",")
    if x.strip().lstrip("-").isdigit()
}
DB_FILE = os.getenv("DB_FILE", "rafim_channel_master.db")
PORT = int(os.getenv("PORT", "10000"))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
log = logging.getLogger("rafim-channel-master")
web = Flask(__name__)


@web.get("/")
def home():
    return "RAFIM CHANNEL MASTER PRO is running."


@web.get("/health")
def health():
    return jsonify({"status": "ok", "bot": "RAFIM CHANNEL MASTER PRO"})


def now_text():
    return datetime.now().isoformat(timespec="seconds")


def db():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def table_columns(c, table):
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}


def init_db():
    """Create missing tables and add new columns without deleting old data."""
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
            channel_id INTEGER, text TEXT, run_at TEXT,
            status TEXT DEFAULT 'pending'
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
            PRIMARY KEY(giveaway_id, user_id)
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
        # Additive migrations. Existing rows and IDs remain untouched.
        migrations = {
            "giveaways": {
                "winner_id": "INTEGER",
                "winner_username": "TEXT",
                "winner_name": "TEXT",
                "completed_at": "TEXT"
            },
            "giveaway_entries": {
                "username": "TEXT",
                "first_name": "TEXT",
                "joined_at": "TEXT"
            }
        }
        for table, fields in migrations.items():
            present = table_columns(c, table)
            for name, kind in fields.items():
                if name not in present:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        for aid in ADMIN_IDS:
            c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (aid,))
        c.execute(
            "INSERT OR IGNORE INTO settings(key,value) VALUES('maintenance','0')"
        )
        c.commit()


def is_admin(uid):
    if not uid:
        return False
    if uid in ADMIN_IDS:
        return True
    with db() as c:
        return c.execute(
            "SELECT 1 FROM admins WHERE user_id=?", (uid,)
        ).fetchone() is not None


def all_admin_ids():
    ids = set(ADMIN_IDS)
    with db() as c:
        ids.update(r["user_id"] for r in c.execute("SELECT user_id FROM admins"))
    return sorted(ids)


def audit(uid, action, details=""):
    with db() as c:
        c.execute(
            """INSERT INTO audit(actor_id,action,details,created_at)
               VALUES(?,?,?,?)""",
            (uid, action, details, now_text())
        )
        c.commit()


def get_channels(uid):
    with db() as c:
        if is_admin(uid):
            return c.execute("SELECT * FROM channels ORDER BY title").fetchall()
        return c.execute(
            "SELECT * FROM channels WHERE owner_id=? ORDER BY title", (uid,)
        ).fetchall()


def get_channel(chat_id):
    with db() as c:
        return c.execute(
            "SELECT * FROM channels WHERE chat_id=?", (chat_id,)
        ).fetchone()


def main_keyboard(uid):
    rows = [
        [KeyboardButton("📨 Auto Post"), KeyboardButton("⏰ Schedule Post")],
        [KeyboardButton("🔁 Auto Forward"), KeyboardButton("🎨 Post Designer")],
        [KeyboardButton("🎁 Giveaway"), KeyboardButton("❤️ Reaction Manager")],
        [KeyboardButton("📌 Pin & Post Manager"), KeyboardButton("📊 Analytics")],
        [KeyboardButton("🗑 Auto Delete"), KeyboardButton("👋 Welcome Message")],
        [KeyboardButton("💬 Auto Reply"), KeyboardButton("🧩 Post Templates")],
        [KeyboardButton("🗂 Schedule History"), KeyboardButton("📦 Backup")],
        [KeyboardButton("📢 My Channels"), KeyboardButton("⚙️ Settings")]
    ]
    if is_admin(uid):
        rows.append([KeyboardButton("🛡 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def admin_keyboard():
    return ReplyKeyboardMarkup([
        [KeyboardButton("🎁 Giveaway Results"), KeyboardButton("➕ Add Admin")],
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


async def notify_admins(context, text):
    """DM admins who have opened the bot at least once."""
    for admin_id in all_admin_ids():
        try:
            await context.bot.send_message(admin_id, text)
        except Exception as exc:
            log.info("Admin notification skipped for %s: %s", admin_id, exc)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or not update.effective_message:
        return
    with db() as c:
        c.execute(
            """INSERT INTO users(user_id,username,first_name,joined_at)
               VALUES(?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
               username=excluded.username, first_name=excluded.first_name""",
            (user.id, user.username or "", user.first_name or "", now_text())
        )
        maintenance = c.execute(
            "SELECT value FROM settings WHERE key='maintenance'"
        ).fetchone()["value"]
        c.commit()
    if maintenance == "1" and not is_admin(user.id):
        await update.effective_message.reply_text(
            "🛠 বটটি Maintenance Mode-এ আছে। পরে চেষ্টা করুন।"
        )
        return
    await update.effective_message.reply_text(
        "🚀 RAFIM CHANNEL MASTER PRO\n\n"
        "আপনার Telegram Channel Management Bot.\n\n"
        "প্রথমে বটকে Channel Admin করুন।\n"
        "তারপর Private Chat-এ /addchannel লিখে Channel Post Forward করুন।",
        reply_markup=main_keyboard(user.id)
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📌 ব্যবহার:\n"
        "1. বটকে Channel Admin করুন।\n"
        "2. Private Chat-এ /addchannel লিখুন।\n"
        "3. Channel থেকে একটি Post Forward করুন।\n"
        "4. Menu থেকে ফিচার ব্যবহার করুন।\n\n"
        "Post করার জন্য Post Messages permission দিন।\n"
        "Pin করার জন্য Pin Messages permission দিন।\n"
        "Forward-এর জন্য দুই Channel-এই Admin permission দিন।\n\n"
        "কমান্ড: /cancel, /channels, /help, /pickwinner ID"
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_state(context)
    await update.effective_message.reply_text(
        "চলমান কাজ বাতিল হয়েছে।", reply_markup=main_keyboard(update.effective_user.id)
    )


async def addchannel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Private Chat-এ /addchannel লিখুন।")
        return
    set_state(context, "add_channel_forward")
    await update.effective_message.reply_text(
        "Channel-এ বটকে Admin করুন। এরপর সেই Channel-এর একটি Post এখানে Forward করুন।"
    )


async def register_forwarded_channel(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or context.user_data.get("state") != "add_channel_forward":
        return
    origin = getattr(msg, "forward_origin", None)
    if not isinstance(origin, MessageOriginChannel):
        await msg.reply_text("এটি Channel থেকে Forward করা Post নয়। আবার চেষ্টা করুন।")
        return
    channel = origin.chat
    try:
        me = await context.bot.get_me()
        member = await context.bot.get_chat_member(channel.id, me.id)
        if member.status not in ("administrator", "creator"):
            await msg.reply_text("আগে বটকে Channel Admin করুন।")
            return
    except Exception:
        log.exception("Channel verification failed")
        await msg.reply_text("Channel যাচাই করা যায়নি। Bot Admin আছে কি না পরীক্ষা করুন।")
        return
    with db() as c:
        c.execute(
            """INSERT INTO channels(chat_id,title,username,owner_id,added_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(chat_id) DO UPDATE SET
               title=excluded.title, username=excluded.username""",
            (channel.id, channel.title or "", channel.username or "", user.id, now_text())
        )
        c.commit()
    clear_state(context)
    audit(user.id, "channel_added", str(channel.id))
    await msg.reply_text(
        f"✅ Channel যুক্ত হয়েছে!\n{channel.title or channel.id}",
        reply_markup=main_keyboard(user.id)
    )


async def choose_channel(update, context, purpose):
    uid = update.effective_user.id
    channels = get_channels(uid)
    if not channels:
        await update.effective_message.reply_text(
            "❗ কোনো Channel যুক্ত নেই। প্রথমে /addchannel ব্যবহার করুন।"
        )
        return
    buttons = [[InlineKeyboardButton(
        (ch["title"] or str(ch["chat_id"]))[:30],
        callback_data=f"pick:{purpose}:{ch['chat_id']}"
    )] for ch in channels]
    await update.effective_message.reply_text(
        "একটি Channel নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(buttons)
    )


async def save_post(owner_id, channel_id, message_id, kind):
    with db() as c:
        c.execute(
            """INSERT INTO posts(owner_id,channel_id,message_id,created_at,kind)
               VALUES(?,?,?,?,?)""",
            (owner_id, channel_id, message_id, now_text(), kind)
        )
        c.commit()


async def schedule_job(context):
    payload = context.job.data
    try:
        sent = await context.bot.send_message(
            chat_id=payload["channel_id"], text=payload["text"]
        )
        await save_post(payload["owner_id"], payload["channel_id"], sent.message_id, "scheduled")
        with db() as c:
            c.execute("UPDATE scheduled_posts SET status='sent' WHERE id=?", (payload["id"],))
            c.commit()
    except Exception:
        log.exception("Scheduled post failed")
        with db() as c:
            c.execute("UPDATE scheduled_posts SET status='failed' WHERE id=?", (payload["id"],))
            c.commit()


def restore_scheduled_jobs(application):
    with db() as c:
        rows = c.execute(
            "SELECT * FROM scheduled_posts WHERE status='pending'"
        ).fetchall()
    for row in rows:
        try:
            run_at = datetime.fromisoformat(row["run_at"])
            delay = max(1, (run_at - datetime.now()).total_seconds())
            application.job_queue.run_once(
                schedule_job, delay,
                data={"id": row["id"], "owner_id": row["owner_id"],
                      "channel_id": row["channel_id"], "text": row["text"]}
            )
        except Exception:
            log.exception("Could not restore scheduled post %s", row["id"])


async def delete_message_job(context):
    data = context.job.data
    try:
        await context.bot.delete_message(
            chat_id=data["chat_id"], message_id=data["message_id"]
        )
    except Exception:
        log.exception("Auto delete failed")


async def show_giveaway_results(query, context):
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ শুধু Admin এই অংশ দেখতে পারবেন।")
        return
    with db() as c:
        rows = c.execute(
            """SELECT g.*, COUNT(e.user_id) AS participant_count
               FROM giveaways g LEFT JOIN giveaway_entries e
               ON e.giveaway_id=g.id
               GROUP BY g.id ORDER BY g.id DESC LIMIT 30"""
        ).fetchall()
    if not rows:
        await query.edit_message_text(
            "এখনো কোনো Giveaway নেই।", reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin:home")
            ]])
        )
        return
    buttons = []
    for row in rows:
        status = "🟢" if row["status"] == "active" else "🏁"
        prize = (row["prize"] or "Giveaway")[:24]
        buttons.append([InlineKeyboardButton(
            f"{status} #{row['id']} • {prize} • 👥 {row['participant_count']}",
            callback_data=f"gresult:{row['id']}"
        )])
    buttons.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin:home")])
    await query.edit_message_text(
        "🎁 Giveaway Results\n\nএকটি Giveaway নির্বাচন করুন:",
        reply_markup=InlineKeyboardMarkup(buttons)
    )


async def show_giveaway_detail(query, context, giveaway_id):
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Access denied.")
        return
    with db() as c:
        giveaway = c.execute(
            """SELECT g.*, COUNT(e.user_id) AS participant_count
               FROM giveaways g LEFT JOIN giveaway_entries e
               ON e.giveaway_id=g.id WHERE g.id=? GROUP BY g.id""",
            (giveaway_id,)
        ).fetchone()
        entries = c.execute(
            """SELECT user_id,username,first_name,joined_at
               FROM giveaway_entries WHERE giveaway_id=?
               ORDER BY joined_at ASC LIMIT 50""",
            (giveaway_id,)
        ).fetchall()
    if not giveaway:
        await query.edit_message_text("Giveaway পাওয়া যায়নি।")
        return
    lines = [
        f"🎁 Giveaway #{giveaway_id}",
        f"🏆 Prize: {giveaway['prize']}",
        f"📣 Channel ID: {giveaway['channel_id']}",
        f"📌 Status: {giveaway['status']}",
        f"👥 Participants: {giveaway['participant_count']}",
        "",
        "📋 Participants (সর্বোচ্চ ৫০ জন):"
    ]
    if entries:
        for i, entry in enumerate(entries, 1):
            uname = f"@{entry['username']}" if entry["username"] else "No username"
            name = entry["first_name"] or "Unknown"
            lines.append(f"{i}. {name} | {uname} | ID: {entry['user_id']}")
    else:
        lines.append("এখনো কেউ Join করেনি।")
    buttons = [[InlineKeyboardButton(
        "🏆 Select Winner & Publish",
        callback_data=f"gwin:{giveaway_id}"
    )]] if giveaway["status"] == "active" and giveaway["participant_count"] else []
    buttons += [
        [InlineKeyboardButton("🔄 Refresh", callback_data=f"gresult:{giveaway_id}")],
        [InlineKeyboardButton("⬅️ All Giveaways", callback_data="gresults")]
    ]
    await query.edit_message_text(
        "\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons)
    )


async def select_and_publish_winner(query, context, giveaway_id):
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Access denied.")
        return
    # Use a transaction to prevent two admins selecting different winners.
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        giveaway = c.execute(
            "SELECT * FROM giveaways WHERE id=?", (giveaway_id,)
        ).fetchone()
        if not giveaway:
            c.rollback()
            await query.edit_message_text("Giveaway পাওয়া যায়নি।")
            return
        if giveaway["status"] != "active":
            c.rollback()
            await query.edit_message_text("এই Giveaway ইতিমধ্যে শেষ হয়েছে।")
            return
        entries = c.execute(
            """SELECT user_id,username,first_name FROM giveaway_entries
               WHERE giveaway_id=?""", (giveaway_id,)
        ).fetchall()
        if not entries:
            c.rollback()
            await query.edit_message_text("এই Giveaway-তে কেউ অংশ নেয়নি।")
            return
        winner = random.choice(entries)
        c.execute(
            """UPDATE giveaways SET status='completed', winner_id=?,
               winner_username=?, winner_name=?, completed_at=? WHERE id=?""",
            (winner["user_id"], winner["username"] or "",
             winner["first_name"] or "", now_text(), giveaway_id)
        )
        c.commit()

    name = winner["first_name"] or "Winner"
    username = f"@{winner['username']}" if winner["username"] else "Telegram User"
    announcement = (
        "🏆 GIVEAWAY WINNER ANNOUNCEMENT 🏆\n\n"
        f"🎁 Prize: {giveaway['prize']}\n"
        f"🥇 Winner: {name}\n"
        f"👤 Username: {username}\n"
        f"🆔 Telegram ID: {winner['user_id']}\n\n"
        "অংশগ্রহণ করার জন্য সবাইকে ধন্যবাদ! ❤️"
    )
    try:
        published = await context.bot.send_message(
            chat_id=giveaway["channel_id"], text=announcement
        )
        audit(query.from_user.id, "giveaway_winner_published",
              f"giveaway={giveaway_id},winner={winner['user_id']},message={published.message_id}")
        # Remove the Join button from the original giveaway post.
        if giveaway["message_id"]:
            try:
                await context.bot.edit_message_reply_markup(
                    chat_id=giveaway["channel_id"],
                    message_id=giveaway["message_id"],
                    reply_markup=None
                )
            except Exception:
                log.info("Could not remove old giveaway button.")
        await query.edit_message_text(
            "✅ Winner নির্বাচন ও Channel-এ ঘোষণা প্রকাশ সম্পন্ন!\n\n"
            f"🎁 Giveaway: #{giveaway_id}\n"
            f"🏆 Winner: {name}\n"
            f"🆔 ID: {winner['user_id']}\n"
            f"📣 Announcement Message ID: {published.message_id}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Giveaway Results", callback_data="gresults")
            ]])
        )
    except Exception:
        log.exception("Winner announcement failed")
        await query.edit_message_text(
            "Winner নির্বাচন করা হয়েছে, কিন্তু Channel-এ ঘোষণা পাঠানো যায়নি। "
            "Bot-এর Post Messages permission পরীক্ষা করুন।\n"
            f"Winner ID: {winner['user_id']}"
        )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    uid = query.from_user.id

    # Giveaway join answers after checking whether the entry is new.
    # Other callback buttons are acknowledged immediately.
    if not data.startswith("give:"):
        try:
            await query.answer()
        except Exception:
            pass

    if data == "admin:home":
        if not is_admin(uid):
            await query.edit_message_text("⛔ Access denied.")
            return
        await query.edit_message_text(
            "🛡 Admin Panel\nনিচের মেনু থেকে নির্বাচন করুন:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🎁 Giveaway Results", callback_data="gresults")]
            ])
        )
        return

    if data == "gresults":
        await show_giveaway_results(query, context)
        return

    if data.startswith("gresult:"):
        try:
            await show_giveaway_detail(query, context, int(data.split(":")[1]))
        except ValueError:
            await query.edit_message_text("Invalid Giveaway ID.")
        return

    if data.startswith("gwin:"):
        try:
            await select_and_publish_winner(query, context, int(data.split(":")[1]))
        except ValueError:
            await query.edit_message_text("Invalid Giveaway ID.")
        return

    if data.startswith("pick:"):
        parts = data.split(":")
        if len(parts) != 3:
            return
        purpose, channel_id = parts[1], int(parts[2])
        channel = get_channel(channel_id)
        if not channel:
            await query.edit_message_text("Channel পাওয়া যায়নি।")
            return
        if channel["owner_id"] != uid and not is_admin(uid):
            await query.edit_message_text("এই Channel ব্যবহারের অনুমতি নেই।")
            return

        if purpose == "forward_source":
            context.user_data["forward_source"] = channel_id
            buttons = [[InlineKeyboardButton(
                (ch["title"] or str(ch["chat_id"]))[:30],
                callback_data=f"pick:forward_dest:{ch['chat_id']}"
            )] for ch in get_channels(uid) if ch["chat_id"] != channel_id]
            if not buttons:
                await query.edit_message_text("Auto Forward-এর জন্য অন্তত দুইটি Channel যুক্ত করুন।")
                return
            await query.edit_message_text(
                "Destination Channel নির্বাচন করুন:",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            return

        if purpose == "forward_dest":
            source_id = context.user_data.pop("forward_source", None)
            if not source_id:
                await query.edit_message_text("Source Channel পাওয়া যায়নি। আবার চেষ্টা করুন।")
                return
            with db() as c:
                c.execute(
                    """INSERT INTO forward_rules(owner_id,source_id,destination_id,enabled)
                       VALUES(?,?,?,1)""", (uid, source_id, channel_id)
                )
                c.commit()
            audit(uid, "forward_rule_added", f"{source_id}->{channel_id}")
            await query.edit_message_text("✅ Auto Forward চালু হয়েছে।")
            return

        if purpose == "analytics":
            with db() as c:
                posts = c.execute(
                    "SELECT COUNT(*) n FROM posts WHERE channel_id=?", (channel_id,)
                ).fetchone()["n"]
                schedules = c.execute(
                    """SELECT COUNT(*) n FROM scheduled_posts
                       WHERE channel_id=? AND status='pending'""", (channel_id,)
                ).fetchone()["n"]
                giveaways = c.execute(
                    "SELECT COUNT(*) n FROM giveaways WHERE channel_id=?", (channel_id,)
                ).fetchone()["n"]
            await query.edit_message_text(
                "📊 Channel Analytics\n\n"
                f"Bot Posts: {posts}\nPending Schedules: {schedules}\n"
                f"Giveaways: {giveaways}\n\n"
                "নোট: এগুলো বটের নিজস্ব হিসাব; Telegram-এর প্রকৃত View Count নয়।"
            )
            return

        if purpose == "welcome":
            try:
                chat = await context.bot.get_chat(channel_id)
                group_id = chat.linked_chat_id
                if not group_id:
                    await query.edit_message_text("এই Channel-এর Linked Discussion Group পাওয়া যায়নি।")
                    return
                set_state(context, "welcome_text", group_id=group_id, channel_id=channel_id)
                await query.edit_message_text(
                    "Linked Group-এর জন্য Welcome Message লিখুন। {name} লিখলে সদস্যের নাম দেখাবে।"
                )
            except Exception:
                log.exception("Could not find linked discussion group")
                await query.edit_message_text("Linked Group খুঁজে পাওয়া যায়নি।")
            return

        if purpose == "template":
            with db() as c:
                templates = c.execute(
                    "SELECT * FROM templates WHERE owner_id=? ORDER BY id DESC", (uid,)
                ).fetchall()
            if not templates:
                set_state(context, "template_name", channel_id=channel_id)
                await query.edit_message_text("নতুন Template-এর নাম লিখুন:")
                return
            buttons = [[InlineKeyboardButton(
                t["name"][:40], callback_data=f"tpl:{t['id']}:{channel_id}"
            )] for t in templates]
            buttons.append([InlineKeyboardButton(
                "➕ New Template", callback_data=f"newtpl:{channel_id}"
            )])
            await query.edit_message_text("একটি Template নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(buttons))
            return

        state_map = {
            "post": ("post_text", "এখন Channel-এ পাঠানোর Text লিখুন:"),
            "schedule": ("schedule_text", "Scheduled Post-এর Text লিখুন:"),
            "delete": ("delete_text", "যে পোস্টটি প্রকাশ করে পরে Delete করবেন তার Text লিখুন:"),
            "pin": ("pin_message", "Pin করতে Message ID লিখুন:"),
            "giveaway": ("giveaway_prize", "Giveaway-এর Prize/বিবরণ লিখুন:"),
            "react": ("react_message", "Reaction দিতে চান এমন Post-এর Message ID লিখুন:"),
            "designer": ("designer_text", "পোস্টের মূল Text লিখুন:")
        }
        if purpose in state_map:
            state_name, prompt = state_map[purpose]
            set_state(context, state_name, channel_id=channel_id)
            await query.edit_message_text(prompt)
            return

    if data.startswith("tpl:"):
        try:
            _, template_id, channel_id = data.split(":")
            template_id, channel_id = int(template_id), int(channel_id)
            with db() as c:
                template = c.execute(
                    "SELECT * FROM templates WHERE id=? AND owner_id=?",
                    (template_id, uid)
                ).fetchone()
            if not template:
                await query.edit_message_text("Template পাওয়া যায়নি।")
                return
            sent = await context.bot.send_message(channel_id, template["body"])
            await save_post(uid, channel_id, sent.message_id, "template")
            await query.edit_message_text("✅ Template Post প্রকাশিত হয়েছে।")
        except Exception:
            log.exception("Template publishing failed")
            await query.edit_message_text("❌ Template প্রকাশ করা যায়নি।")
        return

    if data.startswith("newtpl:"):
        channel_id = int(data.split(":")[1])
        set_state(context, "template_name", channel_id=channel_id)
        await query.edit_message_text("নতুন Template-এর নাম লিখুন:")
        return

    if data.startswith("give:"):
        try:
            giveaway_id = int(data.split(":")[1])
        except (ValueError, IndexError):
            return
        user = query.from_user
        with db() as c:
            giveaway = c.execute(
                "SELECT * FROM giveaways WHERE id=? AND status='active'", (giveaway_id,)
            ).fetchone()
            if not giveaway:
                await query.answer("এই Giveaway আর সক্রিয় নেই।", show_alert=True)
                return
            cur = c.execute(
                """INSERT OR IGNORE INTO giveaway_entries
                   (giveaway_id,user_id,username,first_name,joined_at)
                   VALUES(?,?,?,?,?)""",
                (giveaway_id, user.id, user.username or "",
                 user.first_name or "", now_text())
            )
            is_new = cur.rowcount > 0
            c.execute(
                """UPDATE giveaway_entries SET username=?, first_name=?
                   WHERE giveaway_id=? AND user_id=?""",
                (user.username or "", user.first_name or "", giveaway_id, user.id)
            )
            count = c.execute(
                "SELECT COUNT(*) n FROM giveaway_entries WHERE giveaway_id=?",
                (giveaway_id,)
            ).fetchone()["n"]
            c.commit()

        # Acknowledge join; repeated taps do not create duplicate entries.
        try:
            await query.answer(
                "🎉 অংশগ্রহণ সফল হয়েছে!" if is_new else "আপনি ইতিমধ্যে অংশগ্রহণ করেছেন।",
                show_alert=True
            )
        except Exception:
            pass

        try:
            await query.edit_message_reply_markup(
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        f"🎉 Join Giveaway ({count})", callback_data=f"give:{giveaway_id}"
                    )
                ]])
            )
        except Exception:
            pass

        if is_new:
            username = f"@{user.username}" if user.username else "নেই"
            admin_text = (
                "🎉 নতুন Giveaway Participant!\n\n"
                f"🎁 Giveaway ID: #{giveaway_id}\n"
                f"🏆 Prize: {giveaway['prize']}\n"
                f"📣 Channel ID: {giveaway['channel_id']}\n"
                f"👤 নাম: {user.full_name}\n"
                f"🔗 Username: {username}\n"
                f"🆔 Telegram ID: {user.id}\n"
                f"🕒 সময়: {now_text()}\n"
                f"👥 মোট অংশগ্রহণকারী: {count}"
            )
            await notify_admins(context, admin_text)
        return


async def channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg or not get_channel(msg.chat_id):
        return
    with db() as c:
        rules = c.execute(
            "SELECT destination_id FROM forward_rules WHERE source_id=? AND enabled=1",
            (msg.chat_id,)
        ).fetchall()
    for rule in rules:
        try:
            await context.bot.copy_message(
                chat_id=rule["destination_id"], from_chat_id=msg.chat_id,
                message_id=msg.message_id
            )
        except Exception:
            log.exception("Auto-forward failed")


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or not msg.text:
        return
    uid, text = user.id, msg.text.strip()
    state, data = context.user_data.get("state"), context.user_data.get("data", {})

    with db() as c:
        maintenance = c.execute(
            "SELECT value FROM settings WHERE key='maintenance'"
        ).fetchone()["value"]
    if maintenance == "1" and not is_admin(uid):
        await msg.reply_text("🛠 বট Maintenance Mode-এ আছে।")
        return

    if text in ("⬅️ Main Menu", "🏠 Main Menu", "/cancel"):
        clear_state(context)
        await msg.reply_text("Main Menu", reply_markup=main_keyboard(uid))
        return

    menu_actions = {
        "📨 Auto Post": "post", "⏰ Schedule Post": "schedule",
        "🔁 Auto Forward": "forward_source", "🎨 Post Designer": "designer",
        "🎁 Giveaway": "giveaway", "❤️ Reaction Manager": "react",
        "📌 Pin & Post Manager": "pin", "📊 Analytics": "analytics",
        "🗑 Auto Delete": "delete", "👋 Welcome Message": "welcome",
        "🧩 Post Templates": "template"
    }
    if text in menu_actions:
        await choose_channel(update, context, menu_actions[text])
        return

    if text == "🗂 Schedule History":
        with db() as c:
            rows = c.execute(
                """SELECT id,channel_id,run_at,status FROM scheduled_posts
                   WHERE owner_id=? ORDER BY id DESC LIMIT 15""", (uid,)
            ).fetchall()
        if not rows:
            await msg.reply_text("এখনো কোনো Scheduled Post নেই।")
            return
        await msg.reply_text("🗂 Schedule History\n\n" + "\n".join(
            f"#{r['id']} | {r['channel_id']} | {r['run_at']} | {r['status']}" for r in rows
        ))
        return

    if text == "📦 Backup":
        if not is_admin(uid):
            await msg.reply_text("শুধু Admin Backup নিতে পারবেন।")
            return
        await send_backup(update, context)
        return

    if text == "📢 My Channels":
        channels = get_channels(uid)
        if not channels:
            await msg.reply_text("কোনো Channel যুক্ত নেই।")
            return
        await msg.reply_text("\n".join(
            f"• {r['title']} ({r['chat_id']})" for r in channels
        ))
        return

    if text == "⚙️ Settings":
        await msg.reply_text(
            "⚙️ Settings\n/addchannel — Channel যুক্ত করুন\n"
            "/channels — Channel List\n/cancel — কাজ বাতিল\n"
            "/addreply keyword উত্তর — Auto Reply যোগ করুন\n"
            "/pickwinner ID — Admin-এর জন্য Winner নির্বাচন"
        )
        return

    if text == "🛡 Admin Panel":
        if is_admin(uid):
            await msg.reply_text("🛡 Admin Panel", reply_markup=admin_keyboard())
        else:
            await msg.reply_text("Access denied.")
        return

    if text == "🎁 Giveaway Results" and is_admin(uid):
        rows = []
        with db() as c:
            rows = c.execute(
                """SELECT g.id,g.prize,g.status,COUNT(e.user_id) AS n
                   FROM giveaways g LEFT JOIN giveaway_entries e
                   ON e.giveaway_id=g.id GROUP BY g.id ORDER BY g.id DESC LIMIT 30"""
            ).fetchall()
        if not rows:
            await msg.reply_text("এখনো কোনো Giveaway নেই।")
            return
        buttons = [[InlineKeyboardButton(
            f"{'🟢' if r['status']=='active' else '🏁'} #{r['id']} {r['prize'][:20]} • 👥 {r['n']}",
            callback_data=f"gresult:{r['id']}"
        )] for r in rows]
        await msg.reply_text(
            "🎁 Giveaway Results — একটি নির্বাচন করুন:",
            reply_markup=InlineKeyboardMarkup(buttons)
        )
        return

    if text == "➕ Add Admin" and is_admin(uid):
        set_state(context, "add_admin")
        await msg.reply_text("নতুন Admin-এর numeric Telegram User ID দিন:")
        return
    if text == "➖ Remove Admin" and is_admin(uid):
        set_state(context, "remove_admin")
        await msg.reply_text("যে Admin সরাবেন তার numeric User ID দিন:")
        return
    if text == "📣 Broadcast" and is_admin(uid):
        set_state(context, "broadcast")
        await msg.reply_text("সব ব্যবহারকারীকে পাঠানোর Text লিখুন:")
        return
    if text == "📈 Bot Statistics" and is_admin(uid):
        with db() as c:
            users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            channels = c.execute("SELECT COUNT(*) n FROM channels").fetchone()["n"]
            posts = c.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"]
            admins = c.execute("SELECT COUNT(*) n FROM admins").fetchone()["n"]
            giveaways = c.execute("SELECT COUNT(*) n FROM giveaways").fetchone()["n"]
        await msg.reply_text(
            "📈 Bot Statistics\n\n"
            f"Users: {users}\nChannels: {channels}\nBot Posts: {posts}\n"
            f"Admins: {admins}\nGiveaways: {giveaways}"
        )
        return
    if text == "🔧 Maintenance" and is_admin(uid):
        with db() as c:
            current = c.execute(
                "SELECT value FROM settings WHERE key='maintenance'"
            ).fetchone()["value"]
            new_value = "0" if current == "1" else "1"
            c.execute("UPDATE settings SET value=? WHERE key='maintenance'", (new_value,))
            c.commit()
        await msg.reply_text("Maintenance Mode: " + ("ON" if new_value == "1" else "OFF"))
        return

    if state == "post_text":
        try:
            sent = await context.bot.send_message(data["channel_id"], text)
            await save_post(uid, data["channel_id"], sent.message_id, "manual")
            audit(uid, "post_sent", str(data["channel_id"]))
            clear_state(context)
            await msg.reply_text("✅ Post প্রকাশিত হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception:
            log.exception("Post publishing failed")
            await msg.reply_text("❌ Post করা যায়নি। Bot Admin permission পরীক্ষা করুন।")
        return

    if state == "schedule_text":
        set_state(context, "schedule_minutes", channel_id=data["channel_id"], text=text)
        await msg.reply_text("কত মিনিট পরে পোস্ট হবে? (১–৪৩২০০)")
        return
    if state == "schedule_minutes":
        try:
            minutes = int(text)
            if not 1 <= minutes <= 43200:
                raise ValueError
            run_at = datetime.now() + timedelta(minutes=minutes)
            with db() as c:
                cur = c.execute(
                    """INSERT INTO scheduled_posts(owner_id,channel_id,text,run_at,status)
                       VALUES(?,?,?,?, 'pending')""",
                    (uid, data["channel_id"], data["text"], run_at.isoformat(timespec="seconds"))
                )
                post_id = cur.lastrowid
                c.commit()
            context.application.job_queue.run_once(
                schedule_job, minutes * 60,
                data={"id": post_id, "owner_id": uid,
                      "channel_id": data["channel_id"], "text": data["text"]}
            )
            clear_state(context)
            await msg.reply_text(
                f"⏰ Scheduled! {minutes} মিনিট পরে পোস্ট হবে।",
                reply_markup=main_keyboard(uid)
            )
        except ValueError:
            await msg.reply_text("১ থেকে ৪৩২০০-এর মধ্যে সংখ্যা দিন।")
        return

    if state == "delete_text":
        set_state(context, "delete_minutes", channel_id=data["channel_id"], text=text)
        await msg.reply_text("পোস্টটি কত মিনিট পর Delete হবে? (১–১০০৮০)")
        return
    if state == "delete_minutes":
        try:
            minutes = int(text)
            if not 1 <= minutes <= 10080:
                raise ValueError
            sent = await context.bot.send_message(data["channel_id"], data["text"])
            await save_post(uid, data["channel_id"], sent.message_id, "auto_delete")
            context.job_queue.run_once(
                delete_message_job, minutes * 60,
                data={"chat_id": data["channel_id"], "message_id": sent.message_id}
            )
            clear_state(context)
            await msg.reply_text(
                f"✅ Post প্রকাশিত হয়েছে। {minutes} মিনিট পর Delete হবে।",
                reply_markup=main_keyboard(uid)
            )
        except ValueError:
            await msg.reply_text("১ থেকে ১০০৮০-এর মধ্যে সংখ্যা দিন।")
        except Exception:
            log.exception("Auto delete post failed")
            await msg.reply_text("❌ Post প্রকাশ করা যায়নি।")
        return

    if state == "pin_message":
        try:
            await context.bot.pin_chat_message(
                data["channel_id"], int(text), disable_notification=True
            )
            clear_state(context)
            await msg.reply_text("📌 Post Pin করা হয়েছে।", reply_markup=main_keyboard(uid))
        except ValueError:
            await msg.reply_text("সঠিক Message ID দিন।")
        except Exception:
            log.exception("Pin failed")
            await msg.reply_text("❌ Pin করা যায়নি। Message ID ও Bot permission পরীক্ষা করুন।")
        return

    if state == "giveaway_prize":
        channel_id = data["channel_id"]
        with db() as c:
            cur = c.execute(
                "INSERT INTO giveaways(owner_id,channel_id,prize,created_at) VALUES(?,?,?,?)",
                (uid, channel_id, text, now_text())
            )
            giveaway_id = cur.lastrowid
            c.commit()
        try:
            sent = await context.bot.send_message(
                channel_id,
                f"🎁 GIVEAWAY\n\n🏆 Prize: {text}\n\nঅংশগ্রহণ করতে নিচের বাটনে চাপ দিন!",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🎉 Join Giveaway (0)", callback_data=f"give:{giveaway_id}")
                ]])
            )
            with db() as c:
                c.execute("UPDATE giveaways SET message_id=? WHERE id=?", (sent.message_id, giveaway_id))
                c.commit()
            clear_state(context)
            await msg.reply_text(
                f"✅ Giveaway প্রকাশিত হয়েছে। ID: {giveaway_id}",
                reply_markup=main_keyboard(uid)
            )
            audit(uid, "giveaway_created", f"id={giveaway_id},channel={channel_id}")
        except Exception:
            log.exception("Giveaway publishing failed")
            await msg.reply_text("❌ Giveaway প্রকাশ করা যায়নি। Channel Admin permission পরীক্ষা করুন।")
        return

    if state == "react_message":
        try:
            message_id = int(text)
            set_state(context, "react_emoji", channel_id=data["channel_id"], message_id=message_id)
            await msg.reply_text("একটি Emoji দিন। যেমন 👍 অথবা ❤️")
        except ValueError:
            await msg.reply_text("সঠিক Message ID দিন.")
        return
    if state == "react_emoji":
        try:
            await context.bot.set_message_reaction(
                chat_id=data["channel_id"], message_id=data["message_id"],
                reaction=[ReactionTypeEmoji(emoji=text)]
            )
            clear_state(context)
            await msg.reply_text("❤️ Reaction সেট করা হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception:
            log.exception("Reaction failed")
            await msg.reply_text("❌ Reaction সেট করা যায়নি। Emoji ও Bot permission পরীক্ষা করুন।")
        return

    if state == "designer_text":
        body = f"✨━━━━━━━━━━━━✨\n{text}\n✨━━━━━━━━━━━━✨"
        try:
            sent = await context.bot.send_message(data["channel_id"], body)
            await save_post(uid, data["channel_id"], sent.message_id, "designer")
            clear_state(context)
            await msg.reply_text("🎨 Styled Post প্রকাশিত হয়েছে।", reply_markup=main_keyboard(uid))
        except Exception:
            log.exception("Designer post failed")
            await msg.reply_text("❌ Post প্রকাশ করা যায়নি।")
        return

    if state == "welcome_text":
        with db() as c:
            c.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                (f"welcome:{data['group_id']}", text)
            )
            c.commit()
        clear_state(context)
        await msg.reply_text("✅ Linked Group-এর Welcome Message সংরক্ষিত হয়েছে।", reply_markup=main_keyboard(uid))
        return

    if state == "template_name":
        set_state(context, "template_body", channel_id=data["channel_id"], name=text)
        await msg.reply_text("এখন Template-এর সম্পূর্ণ Text লিখুন:")
        return
    if state == "template_body":
        with db() as c:
            c.execute(
                "INSERT INTO templates(owner_id,name,body) VALUES(?,?,?)",
                (uid, data["name"], text)
            )
            c.commit()
        clear_state(context)
        await msg.reply_text("✅ Template সংরক্ষিত হয়েছে।", reply_markup=main_keyboard(uid))
        return

    if state == "add_admin" and is_admin(uid):
        try:
            new_id = int(text)
            with db() as c:
                c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (new_id,))
                c.commit()
            clear_state(context)
            await msg.reply_text("✅ Admin যুক্ত হয়েছে।")
        except ValueError:
            await msg.reply_text("Numeric User ID দিন।")
        return
    if state == "remove_admin" and is_admin(uid):
        try:
            remove_id = int(text)
            if remove_id in ADMIN_IDS:
                await msg.reply_text("Primary Admin সরানো যাবে না.")
                return
            with db() as c:
                c.execute("DELETE FROM admins WHERE user_id=?", (remove_id,))
                c.commit()
            clear_state(context)
            await msg.reply_text("✅ Admin সরানো হয়েছে।")
        except ValueError:
            await msg.reply_text("Numeric User ID দিন।")
        return

    if state == "broadcast" and is_admin(uid):
        with db() as c:
            users = c.execute("SELECT user_id FROM users").fetchall()
        success = failed = 0
        for row in users:
            try:
                await context.bot.send_message(row["user_id"], text)
                success += 1
                await asyncio.sleep(0.05)
            except Exception:
                failed += 1
        clear_state(context)
        await msg.reply_text(f"📣 Broadcast সম্পন্ন।\nসফল: {success}\nব্যর্থ: {failed}")
        return

    # Keyword auto-replies
    with db() as c:
        replies = c.execute("SELECT keyword,reply FROM auto_replies").fetchall()
    for reply in replies:
        if reply["keyword"].lower() in text.lower():
            await msg.reply_text(reply["reply"])
            return

    await msg.reply_text("মেনু থেকে একটি ফিচার নির্বাচন করুন।", reply_markup=main_keyboard(uid))


async def new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not msg.new_chat_members:
        return
    with db() as c:
        welcome = c.execute(
            "SELECT value FROM settings WHERE key=?", (f"welcome:{msg.chat_id}",)
        ).fetchone()
    if not welcome:
        return
    for member in msg.new_chat_members:
        try:
            await msg.reply_text(welcome["value"].replace("{name}", member.first_name or "বন্ধু"))
        except Exception:
            log.exception("Welcome message failed")


async def pickwinner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Compatibility command; uses the same safe publish flow as Admin Panel."""
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return
    if not context.args:
        await update.effective_message.reply_text("ব্যবহার: /pickwinner GIVEAWAY_ID")
        return
    try:
        giveaway_id = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("সঠিক Giveaway ID দিন।")
        return
    with db() as c:
        giveaway = c.execute("SELECT status FROM giveaways WHERE id=?", (giveaway_id,)).fetchone()
        if not giveaway or giveaway["status"] != "active":
            await update.effective_message.reply_text("সক্রিয় Giveaway পাওয়া যায়নি।")
            return
        entries = c.execute(
            "SELECT user_id,username,first_name FROM giveaway_entries WHERE giveaway_id=?",
            (giveaway_id,)
        ).fetchall()
        if not entries:
            await update.effective_message.reply_text("এই Giveaway-তে কেউ অংশ নেয়নি।")
            return
        winner = random.choice(entries)
        c.execute(
            """UPDATE giveaways SET status='completed',winner_id=?,winner_username=?,
               winner_name=?,completed_at=? WHERE id=?""",
            (winner["user_id"], winner["username"] or "", winner["first_name"] or "",
             now_text(), giveaway_id)
        )
        c.commit()
    with db() as c:
        full = c.execute("SELECT * FROM giveaways WHERE id=?", (giveaway_id,)).fetchone()
    winner_name = winner["first_name"] or "Winner"
    winner_username = f"@{winner['username']}" if winner["username"] else "Telegram User"
    try:
        sent = await context.bot.send_message(
            full["channel_id"],
            "🏆 GIVEAWAY WINNER ANNOUNCEMENT 🏆\n\n"
            f"🎁 Prize: {full['prize']}\n🥇 Winner: {winner_name}\n"
            f"👤 Username: {winner_username}\n🆔 Telegram ID: {winner['user_id']}\n\n"
            "অংশগ্রহণ করার জন্য সবাইকে ধন্যবাদ! ❤️"
        )
        if full["message_id"]:
            try:
                await context.bot.edit_message_reply_markup(
                    full["channel_id"], full["message_id"], reply_markup=None
                )
            except Exception:
                pass
        await update.effective_message.reply_text(
            f"🏆 Winner নির্বাচিত ও Channel-এ প্রকাশিত হয়েছে!\n"
            f"Winner: {winner_name}\nID: {winner['user_id']}\n"
            f"Announcement Message ID: {sent.message_id}"
        )
        audit(update.effective_user.id, "giveaway_winner_published", f"id={giveaway_id}")
    except Exception:
        log.exception("Winner announcement failed")
        await update.effective_message.reply_text(
            f"Winner নির্বাচিত হয়েছে (ID: {winner['user_id']}), "
            "কিন্তু Channel-এ প্রকাশ করা যায়নি। Bot permission পরীক্ষা করুন।"
        )


async def addreply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.effective_message.reply_text("শুধু Admin ব্যবহার করতে পারবেন।")
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("ব্যবহার: /addreply keyword উত্তর")
        return
    keyword, reply = context.args[0], " ".join(context.args[1:])
    with db() as c:
        c.execute(
            "INSERT INTO auto_replies(owner_id,keyword,reply) VALUES(?,?,?)",
            (user.id, keyword, reply)
        )
        c.commit()
    await update.effective_message.reply_text("✅ Auto Reply সংরক্ষিত হয়েছে।")


async def listchannels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    channels = get_channels(update.effective_user.id)
    if not channels:
        await update.effective_message.reply_text("কোনো Channel নেই।")
        return
    await update.effective_message.reply_text("\n".join(
        f"{ch['title']} — {ch['chat_id']}" for ch in channels
    ))


async def send_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tables = [
        "users", "admins", "channels", "settings", "auto_replies",
        "forward_rules", "scheduled_posts", "posts", "giveaways",
        "giveaway_entries", "templates", "audit"
    ]
    dump = {}
    with db() as c:
        for table in tables:
            dump[table] = [dict(row) for row in c.execute(f"SELECT * FROM {table}").fetchall()]
    path = f"backup_{update.effective_user.id}.json"
    try:
        with open(path, "w", encoding="utf-8") as file:
            json.dump(dump, file, ensure_ascii=False, indent=2)
        with open(path, "rb") as file:
            await update.effective_message.reply_document(
                file, filename="rafim_channel_master_backup.json",
                caption="📦 RAFIM CHANNEL MASTER PRO Backup"
            )
    finally:
        if os.path.exists(path):
            os.remove(path)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled exception", exc_info=context.error)


def run_web():
    web.run(host="0.0.0.0", port=PORT, use_reloader=False, threaded=True)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Render Environment Variables-এ BOT_TOKEN সেট করুন।")
    if not ADMIN_IDS:
        raise RuntimeError("Render Environment Variables-এ ADMIN_IDS সেট করুন।")

    init_db()
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    threading.Thread(target=run_web, daemon=True).start()

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("cancel", cancel))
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
