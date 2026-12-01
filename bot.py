import os, json, asyncio, sqlite3, logging, threading, random, urllib.parse, urllib.request
from datetime import datetime, timedelta
from flask import Flask, jsonify
from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup,
    InlineKeyboardButton, ReactionTypeEmoji, MessageOriginChannel,
    LinkPreviewOptions
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)

# RAFIM CHANNEL MASTER PRO — additive SQLite migrations
# Python 3.12 | python-telegram-bot[job-queue]==21.11.1
# Set BOT_TOKEN and ADMIN_IDS in hosting Environment Variables.
BOT_TOKEN = os.getenv("BOT_TOKEN", "8968939053:AAEzn0OnkcomEkqXuKgv8amRh1wlSpzBVJQ").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "8298133943").split(",")
             if x.strip().lstrip("-").isdigit()}
DB_FILE = os.getenv("DB_FILE", "rafim_channel_master.db")
PORT = int(os.getenv("PORT", "10000"))
TRANSLATION_API = os.getenv("TRANSLATION_API", "https://api.mymemory.translated.net/get").strip()

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
                    level=logging.INFO)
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
    con.execute("PRAGMA busy_timeout=30000")
    return con

def cols(c, table):
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}

def add_columns(c, table, fields):
    present = cols(c, table)
    for name, typ in fields.items():
        if name not in present:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY,username TEXT,first_name TEXT,joined_at TEXT);
        CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY,title TEXT,username TEXT,owner_id INTEGER,added_at TEXT);
        CREATE TABLE IF NOT EXISTS channel_admins(channel_id INTEGER,user_id INTEGER,added_at TEXT,PRIMARY KEY(channel_id,user_id));
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS auto_replies(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,keyword TEXT,reply TEXT);
        CREATE TABLE IF NOT EXISTS forward_rules(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,source_id INTEGER,destination_id INTEGER,enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS scheduled_posts(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,channel_id INTEGER,text TEXT,run_at TEXT,status TEXT DEFAULT 'pending');
        CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,channel_id INTEGER,message_id INTEGER,created_at TEXT,kind TEXT);
        CREATE TABLE IF NOT EXISTS giveaways(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,channel_id INTEGER,prize TEXT,message_id INTEGER,status TEXT DEFAULT 'active',created_at TEXT);
        CREATE TABLE IF NOT EXISTS giveaway_entries(giveaway_id INTEGER,user_id INTEGER,PRIMARY KEY(giveaway_id,user_id));
        CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,name TEXT,body TEXT);
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,actor_id INTEGER,action TEXT,details TEXT,created_at TEXT);
        """)
        add_columns(c, "giveaways", {"winner_id":"INTEGER","winner_username":"TEXT","winner_name":"TEXT","completed_at":"TEXT"})
        add_columns(c, "giveaway_entries", {"username":"TEXT","first_name":"TEXT","joined_at":"TEXT"})
        add_columns(c, "posts", {"body":"TEXT"})
        add_columns(c, "scheduled_posts", {"last_error":"TEXT"})
        add_columns(c, "auto_replies", {"enabled":"INTEGER DEFAULT 1"})
        c.executescript("""
        CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,channel_id INTEGER,body TEXT,created_at TEXT);
        CREATE TABLE IF NOT EXISTS post_failures(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,channel_id INTEGER,body TEXT,error TEXT,created_at TEXT,status TEXT DEFAULT 'failed');
        """)
        for aid in ADMIN_IDS:
            c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (aid,))
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('maintenance','0')")
        c.commit()

def is_admin(uid):
    if not uid: return False
    if uid in ADMIN_IDS: return True
    with db() as c:
        return c.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone() is not None

def all_admin_ids():
    with db() as c:
        return sorted(set(ADMIN_IDS) | {r["user_id"] for r in c.execute("SELECT user_id FROM admins")})

def audit(uid, action, details=""):
    with db() as c:
        c.execute("INSERT INTO audit(actor_id,action,details,created_at) VALUES(?,?,?,?)",
                  (uid, action, details, now_text()))

async def notify_admins(context, text):
    for aid in all_admin_ids():
        try: await context.bot.send_message(aid, text)
        except Exception as e: log.info("Admin DM skipped: %s", e)

def get_channels(uid):
    with db() as c:
        if is_admin(uid): return c.execute("SELECT * FROM channels ORDER BY title").fetchall()
        return c.execute("SELECT DISTINCT ch.* FROM channels ch LEFT JOIN channel_admins ca ON ca.channel_id=ch.chat_id WHERE ch.owner_id=? OR ca.user_id=? ORDER BY ch.title", (uid, uid)).fetchall()

def get_channel(cid):
    with db() as c:
        return c.execute("SELECT * FROM channels WHERE chat_id=?", (cid,)).fetchone()

def can_use_channel(uid, cid):
    ch = get_channel(cid)
    if not ch: return False
    if is_admin(uid) or ch["owner_id"] == uid: return True
    with db() as c:
        return c.execute("SELECT 1 FROM channel_admins WHERE channel_id=? AND user_id=?", (cid, uid)).fetchone() is not None

def set_state(ctx, state, **data):
    ctx.user_data["state"], ctx.user_data["data"] = state, data

def clear_state(ctx):
    ctx.user_data.pop("state", None)
    ctx.user_data.pop("data", None)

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
        [KeyboardButton("📚 Post History"), KeyboardButton("🔎 Search Post")],
        [KeyboardButton("📝 Drafts"), KeyboardButton("📋 Posting Queue")],
        [KeyboardButton("🔄 Retry Failed Post"), KeyboardButton("📌 Bulk Pin")],
        [KeyboardButton("🌐 Language Converter"), KeyboardButton("🧰 More Tools")]
    ]
    if is_admin(uid): rows.append([KeyboardButton("🛡 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def admin_keyboard():
    return ReplyKeyboardMarkup([
        [KeyboardButton("🎁 Giveaway Results"), KeyboardButton("➕ Add Admin")],
        [KeyboardButton("➖ Remove Admin"), KeyboardButton("📣 Broadcast")],
        [KeyboardButton("📈 Bot Statistics"), KeyboardButton("🔧 Maintenance")],
        [KeyboardButton("⬅️ Main Menu")]
    ], resize_keyboard=True)

async def save_post(owner, cid, mid, kind, body=None):
    with db() as c:
        c.execute("INSERT INTO posts(owner_id,channel_id,message_id,created_at,kind,body) VALUES(?,?,?,?,?,?)",
                  (owner, cid, mid, now_text(), kind, body))

async def post_to_channel(context, owner, cid, body, kind="manual", no_preview=False):
    sent = await context.bot.send_message(
        chat_id=cid, text=body,
        link_preview_options=LinkPreviewOptions(is_disabled=no_preview)
    )
    await save_post(owner, cid, sent.message_id, kind, body)
    await notify_admins(context, f"✅ Post সফলভাবে প্রকাশিত\nChannel: {cid}\nMessage ID: {sent.message_id}\nType: {kind}")
    audit(owner, "post_sent", f"{cid}:{sent.message_id}:{kind}")
    return sent

async def record_failure(context, owner, cid, body, error):
    with db() as c:
        cur = c.execute("INSERT INTO post_failures(owner_id,channel_id,body,error,created_at,status) VALUES(?,?,?,?,?,'failed')",
                        (owner, cid, body, str(error)[:1000], now_text()))
        fid = cur.lastrowid
    await notify_admins(context, f"❌ Post ব্যর্থ হয়েছে\nChannel: {cid}\nFailure ID: {fid}\nError: {str(error)[:250]}")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u: return
    with db() as c:
        c.execute("""INSERT INTO users(user_id,username,first_name,joined_at) VALUES(?,?,?,?)
                     ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name""",
                  (u.id, u.username or "", u.first_name or "", now_text()))
        maintenance = c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
    if maintenance == "1" and not is_admin(u.id):
        await update.effective_message.reply_text("🛠 বট Maintenance Mode-এ আছে। পরে চেষ্টা করুন।"); return
    await update.effective_message.reply_text(
        "🚀 RAFIM CHANNEL MASTER PRO\n\nChannel Management, Scheduling, Giveaway ও Post Tools.\n\n"
        "বটকে Channel Admin করুন, তারপর /addchannel লিখে Channel-এর একটি Post Forward করুন।",
        reply_markup=main_keyboard(u.id))

async def help_cmd(update, context):
    await update.effective_message.reply_text(
        "📌 প্রথমে বটকে Channel Admin করুন, তারপর /addchannel লিখে Channel Post Forward করুন।\n"
        "Post Messages permission দিতে হবে। Pin-এর জন্য Pin Messages permission দিন।\n\n"
        "Commands: /start /help /cancel /addchannel /channels /addreply /pickwinner ID")

async def cancel(update, context):
    clear_state(context)
    await update.effective_message.reply_text("চলমান কাজ বাতিল হয়েছে।", reply_markup=main_keyboard(update.effective_user.id))

async def addchannel_command(update, context):
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Private Chat-এ /addchannel লিখুন।"); return
    set_state(context, "add_channel_forward")
    await update.effective_message.reply_text("আপনি যে Channel-এর Admin/Owner, সেটির একটি Post Forward করুন অথবা Public Channel-এর @username / t.me লিংক পাঠান।\\n\\nChannel-এ বটকেও Admin করতে হবে।")

async def register_forwarded_channel(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or context.user_data.get("state") != "add_channel_forward": return
    origin = getattr(msg, "forward_origin", None)
    channel = origin.chat if isinstance(origin, MessageOriginChannel) else None
    if channel is None:
        await msg.reply_text("Channel-এর একটি Post Forward করুন অথবা Public Channel-এর @username / t.me লিংক পাঠান।")
        return
    try:
        requester = await context.bot.get_chat_member(channel.id, user.id)
        if requester.status not in ("administrator", "creator"):
            await msg.reply_text("⛔ আপনি এই Channel-এর Admin বা Owner নন। তাই Channel যুক্ত করা যাবে না।")
            return
        me = await context.bot.get_me()
        bot_member = await context.bot.get_chat_member(channel.id, me.id)
        if bot_member.status not in ("administrator", "creator"):
            await msg.reply_text("⚠️ আগে RAFIM CHANNEL MASTER PRO বটকে এই Channel-এর Admin করুন, তারপর আবার চেষ্টা করুন।")
            return
    except Exception as e:
        log.info("Channel verification failed: %s", e)
        await msg.reply_text("⛔ Channel যাচাই করা যায়নি। আপনি Admin কিনা এবং বটকে Admin করা হয়েছে কিনা পরীক্ষা করুন।")
        return
    with db() as c:
        c.execute("""INSERT INTO channels(chat_id,title,username,owner_id,added_at) VALUES(?,?,?,?,?)
                     ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,username=excluded.username""",
                  (channel.id, channel.title or "", channel.username or "", user.id, now_text()))
        c.execute("INSERT OR IGNORE INTO channel_admins(channel_id,user_id,added_at) VALUES(?,?,?)",
                  (channel.id, user.id, now_text()))
    clear_state(context); audit(user.id, "channel_added", str(channel.id))
    await msg.reply_text(f"✅ Channel যুক্ত হয়েছে: {channel.title or channel.id}", reply_markup=main_keyboard(user.id))

async def choose_channel(update, context, purpose):
    uid = update.effective_user.id
    channels = get_channels(uid)
    if not channels:
        await update.effective_message.reply_text("কোনো Channel যুক্ত নেই। /addchannel ব্যবহার করুন।"); return
    buttons = [[InlineKeyboardButton((ch["title"] or str(ch["chat_id"]))[:30],
                                     callback_data=f"pick:{purpose}:{ch['chat_id']}")] for ch in channels]
    await update.effective_message.reply_text("একটি Channel নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(buttons))

async def schedule_job(context):
    p = context.job.data
    try:
        await post_to_channel(context, p["owner_id"], p["channel_id"], p["text"], "scheduled",
                              p.get("no_preview", False))
        with db() as c: c.execute("UPDATE scheduled_posts SET status='sent',last_error=NULL WHERE id=?", (p["id"],))
    except Exception as exc:
        log.exception("Scheduled post failed")
        with db() as c: c.execute("UPDATE scheduled_posts SET status='failed',last_error=? WHERE id=?", (str(exc)[:1000], p["id"]))
        await record_failure(context, p["owner_id"], p["channel_id"], p["text"], exc)

def schedule_name(pid): return f"schedule_{pid}"

def queue_schedule(app, row):
    run_at = datetime.fromisoformat(row["run_at"])
    delay = max(1, (run_at - datetime.now()).total_seconds())
    app.job_queue.run_once(schedule_job, delay,
        data={"id": row["id"], "owner_id": row["owner_id"], "channel_id": row["channel_id"],
              "text": row["text"], "no_preview": channel_no_preview(row["channel_id"])},
        name=schedule_name(row["id"]))

def channel_no_preview(cid):
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (f"channel:{cid}:no_preview",)).fetchone()
    return bool(r and r["value"] == "1")

def restore_scheduled_jobs(app):
    with db() as c: rows = c.execute("SELECT * FROM scheduled_posts WHERE status='pending'").fetchall()
    for r in rows:
        try: queue_schedule(app, r)
        except Exception: log.exception("Could not restore schedule %s", r["id"])

async def delete_message_job(context):
    d = context.job.data
    try: await context.bot.delete_message(chat_id=d["chat_id"], message_id=d["message_id"])
    except Exception: log.exception("Auto delete failed")

async def show_giveaway_results(query):
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Access denied."); return
    with db() as c:
        rows = c.execute("""SELECT g.*,COUNT(e.user_id) n FROM giveaways g LEFT JOIN giveaway_entries e
                            ON e.giveaway_id=g.id GROUP BY g.id ORDER BY g.id DESC LIMIT 30""").fetchall()
    if not rows:
        await query.edit_message_text("এখনো Giveaway নেই।"); return
    buttons = [[InlineKeyboardButton(f"{'🟢' if r['status']=='active' else '🏁'} #{r['id']} {r['prize'][:22]} • 👥 {r['n']}",
                                     callback_data=f"gresult:{r['id']}")] for r in rows]
    buttons.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin:home")])
    await query.edit_message_text("🎁 Giveaway Results:", reply_markup=InlineKeyboardMarkup(buttons))

async def show_giveaway_detail(query, gid):
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Access denied."); return
    with db() as c:
        g = c.execute("""SELECT g.*,COUNT(e.user_id) n FROM giveaways g LEFT JOIN giveaway_entries e
                         ON e.giveaway_id=g.id WHERE g.id=? GROUP BY g.id""", (gid,)).fetchone()
        entries = c.execute("SELECT user_id,username,first_name,joined_at FROM giveaway_entries WHERE giveaway_id=? ORDER BY joined_at LIMIT 50", (gid,)).fetchall()
    if not g: await query.edit_message_text("Giveaway পাওয়া যায়নি।"); return
    lines = [f"🎁 Giveaway #{gid}", f"🏆 Prize: {g['prize']}", f"Channel: {g['channel_id']}",
             f"Status: {g['status']}", f"Participants: {g['n']}", "", "📋 Participants:"]
    lines += [f"{i}. {e['first_name'] or 'Unknown'} | @{e['username'] or 'none'} | ID:{e['user_id']}" for i,e in enumerate(entries,1)]
    if not entries: lines.append("কেউ Join করেনি।")
    buttons = []
    if g["status"] == "active" and g["n"]:
        buttons.append([InlineKeyboardButton("🏆 Select Winner & Publish", callback_data=f"gwin:{gid}")])
    buttons += [[InlineKeyboardButton("🔄 Refresh", callback_data=f"gresult:{gid}")],
                [InlineKeyboardButton("⬅️ All Giveaways", callback_data="gresults")]]
    await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))

async def safe_pick_winner(context, gid, actor_id):
    # Claim the giveaway atomically before publishing, preventing duplicate winner selection.
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        g = c.execute("SELECT * FROM giveaways WHERE id=?", (gid,)).fetchone()
        if not g or g["status"] != "active":
            c.rollback(); return None, "এই Giveaway নেই অথবা ইতিমধ্যে শেষ হয়েছে।"
        entries = c.execute("SELECT user_id,username,first_name FROM giveaway_entries WHERE giveaway_id=?", (gid,)).fetchall()
        if not entries:
            c.rollback(); return None, "এই Giveaway-তে কেউ অংশ নেয়নি।"
        w = random.choice(entries)
        c.execute("""UPDATE giveaways SET status='publishing',winner_id=?,winner_username=?,winner_name=?,completed_at=?
                     WHERE id=? AND status='active'""",
                  (w["user_id"], w["username"] or "", w["first_name"] or "", now_text(), gid))
        if c.total_changes == 0:
            c.rollback(); return None, "Winner ইতিমধ্যে নির্বাচন করা হয়েছে।"
        c.commit()
    name = w["first_name"] or "Winner"
    username = f"@{w['username']}" if w["username"] else "Telegram User"
    announcement = f"🏆 GIVEAWAY WINNER 🏆\n\n🎁 Prize: {g['prize']}\n🥇 Winner: {name}\n👤 Username: {username}\n\nঅংশগ্রহণ করার জন্য সবাইকে ধন্যবাদ! ❤️"
    try:
        sent = await context.bot.send_message(g["channel_id"], announcement)
        with db() as c: c.execute("UPDATE giveaways SET status='completed' WHERE id=? AND status='publishing'", (gid,))
        if g["message_id"]:
            try: await context.bot.edit_message_reply_markup(g["channel_id"], g["message_id"], reply_markup=None)
            except Exception: pass
        audit(actor_id, "giveaway_winner_published", f"{gid}:{w['user_id']}:{sent.message_id}")
        return {"winner":w, "giveaway":g, "message_id":sent.message_id}, None
    except Exception as exc:
        with db() as c: c.execute("UPDATE giveaways SET status='active' WHERE id=? AND status='publishing'", (gid,))
        log.exception("Winner publish failed")
        return None, f"Winner ঘোষণা প্রকাশ করা যায়নি: {str(exc)[:250]}"

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    uid = q.from_user.id
    if not data.startswith("give:"):
        await q.answer()
    # Public action: giveaway entry only.
    if data.startswith("give:"):
        try: gid = int(data.split(":")[1])
        except Exception: return
        u = q.from_user
        with db() as c:
            g = c.execute("SELECT * FROM giveaways WHERE id=? AND status='active'", (gid,)).fetchone()
            if not g: await q.answer("Giveaway আর সক্রিয় নেই।", show_alert=True); return
            cur = c.execute("""INSERT OR IGNORE INTO giveaway_entries(giveaway_id,user_id,username,first_name,joined_at)
                               VALUES(?,?,?,?,?)""", (gid,u.id,u.username or "",u.first_name or "",now_text()))
            new = cur.rowcount > 0
            c.execute("UPDATE giveaway_entries SET username=?,first_name=? WHERE giveaway_id=? AND user_id=?",
                      (u.username or "",u.first_name or "",gid,u.id))
            count = c.execute("SELECT COUNT(*) n FROM giveaway_entries WHERE giveaway_id=?", (gid,)).fetchone()["n"]
        await q.answer("🎉 অংশগ্রহণ সফল!" if new else "আপনি আগেই Join করেছেন।", show_alert=True)
        try: await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🎉 Join Giveaway ({count})", callback_data=f"give:{gid}")]]))
        except Exception: pass
        if new:
            await notify_admins(context, f"🎉 নতুন Participant\nGiveaway: #{gid}\nPrize: {g['prize']}\nName: {u.full_name}\nUsername: @{u.username or 'none'}\nUser ID: {u.id}\nTotal: {count}")
        return
    # Bot-wide administration remains restricted; channel actions check channel ownership.
    if data.startswith(("admin:", "gresults", "gresult:", "gwin:")) and not is_admin(uid):
        await q.answer("শুধু Bot Admin ব্যবহার করতে পারবেন।", show_alert=True); return
    if data == "admin:home":
        await q.edit_message_text("🛡 Admin Panel", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎁 Giveaway Results", callback_data="gresults")]])); return
    if data == "gresults": await show_giveaway_results(q); return
    if data.startswith("gresult:"):
        try: await show_giveaway_detail(q, int(data.split(":")[1]))
        except ValueError: await q.edit_message_text("Invalid ID.")
        return
    if data.startswith("gwin:"):
        try: gid = int(data.split(":")[1])
        except ValueError: await q.edit_message_text("Invalid ID."); return
        result, error = await safe_pick_winner(context, gid, uid)
        if error: await q.edit_message_text(error); return
        w = result["winner"]
        await q.edit_message_text(f"✅ Winner প্রকাশিত হয়েছে!\nWinner: {w['first_name'] or 'Winner'}\nID: {w['user_id']}\nMessage: {result['message_id']}")
        return
    if data.startswith("pick:"):
        parts = data.split(":")
        if len(parts) != 3: return
        purpose, cid = parts[1], int(parts[2])
        if not can_use_channel(uid, cid):
            await q.edit_message_text("এই Channel ব্যবহারের অনুমতি নেই।"); return
        if purpose == "forward_source":
            context.user_data["forward_source"] = cid
            btns = [[InlineKeyboardButton(ch["title"][:30], callback_data=f"pick:forward_dest:{ch['chat_id']}")]
                    for ch in get_channels(uid) if ch["chat_id"] != cid]
            if not btns: await q.edit_message_text("Auto Forward-এর জন্য দুইটি Channel যুক্ত করুন।"); return
            await q.edit_message_text("Destination Channel নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(btns)); return
        if purpose == "forward_dest":
            src = context.user_data.pop("forward_source", None)
            if not src: await q.edit_message_text("Source পাওয়া যায়নি।"); return
            with db() as c: c.execute("INSERT INTO forward_rules(owner_id,source_id,destination_id,enabled) VALUES(?,?,?,1)", (uid,src,cid))
            await q.edit_message_text("✅ Auto Forward চালু হয়েছে।"); return
        if purpose == "analytics":
            with db() as c:
                p = c.execute("SELECT COUNT(*) n FROM posts WHERE channel_id=?", (cid,)).fetchone()["n"]
                s = c.execute("SELECT COUNT(*) n FROM scheduled_posts WHERE channel_id=? AND status='pending'", (cid,)).fetchone()["n"]
                g = c.execute("SELECT COUNT(*) n FROM giveaways WHERE channel_id=?", (cid,)).fetchone()["n"]
            await q.edit_message_text(f"📊 Analytics\nPosts: {p}\nPending Schedules: {s}\nGiveaways: {g}\nএগুলো Bot-এর নিজস্ব হিসাব; Telegram view count নয়।"); return
        if purpose == "welcome":
            chat = await context.bot.get_chat(cid)
            if not chat.linked_chat_id: await q.edit_message_text("Linked Discussion Group পাওয়া যায়নি।"); return
            set_state(context, "welcome_text", group_id=chat.linked_chat_id, channel_id=cid)
            await q.edit_message_text("Welcome Message লিখুন। {name} ব্যবহার করতে পারবেন।"); return
        if purpose == "template":
            with db() as c: ts = c.execute("SELECT * FROM templates WHERE owner_id=? ORDER BY id DESC", (uid,)).fetchall()
            if not ts:
                set_state(context, "template_name", channel_id=cid); await q.edit_message_text("Template-এর নাম লিখুন:"); return
            btns = [[InlineKeyboardButton(t["name"][:35], callback_data=f"tpl:{t['id']}:{cid}")] for t in ts]
            btns.append([InlineKeyboardButton("➕ New Template", callback_data=f"newtpl:{cid}")])
            await q.edit_message_text("Template নির্বাচন করুন:", reply_markup=InlineKeyboardMarkup(btns)); return
        states = {
            "post":("post_text","Channel-এ পাঠানোর Text লিখুন:"),
            "schedule":("schedule_text","Scheduled Post-এর Text লিখুন:"),
            "delete":("delete_text","প্রকাশ করে পরে Delete হবে এমন Text লিখুন:"),
            "pin":("pin_message","Pin করার Message ID দিন:"),
            "giveaway":("giveaway_prize","Giveaway Prize/বিবরণ লিখুন:"),
            "react":("react_message","Reaction দিতে চান এমন Message ID দিন:"),
            "designer":("designer_text","Post-এর মূল Text লিখুন:"),
            "test":("test_post_text","Test Post-এর Text লিখুন:"),
            "bulkpin":("bulk_pin_ids","Comma-separated Message ID লিখুন:")
        }
        if purpose in states:
            st, prompt = states[purpose]; set_state(context, st, channel_id=cid); await q.edit_message_text(prompt); return
        if purpose == "settings":
            await show_channel_settings(q, cid); return
    if data.startswith("tpl:"):
        try: _, tid, cid = data.split(":"); tid=int(tid); cid=int(cid)
        except Exception: return
        if not can_use_channel(uid,cid): await q.edit_message_text("Access denied."); return
        with db() as c: t = c.execute("SELECT * FROM templates WHERE id=? AND owner_id=?", (tid,uid)).fetchone()
        if not t: await q.edit_message_text("Template পাওয়া যায়নি।"); return
        try:
            await post_to_channel(context,uid,cid,t["body"],"template",channel_no_preview(cid))
            await q.edit_message_text("✅ Template Post প্রকাশিত হয়েছে।")
        except Exception as e:
            await record_failure(context,uid,cid,t["body"],e); await q.edit_message_text("❌ Template প্রকাশ করা যায়নি।")
        return
    if data.startswith("newtpl:"):
        cid=int(data.split(":")[1])
        if not can_use_channel(uid,cid): await q.edit_message_text("Access denied."); return
        set_state(context,"template_name",channel_id=cid); await q.edit_message_text("Template-এর নাম লিখুন:"); return
    if data.startswith("ar:"):
        _, action, rid = data.split(":"); rid=int(rid)
        with db() as c:
            row=c.execute("SELECT * FROM auto_replies WHERE id=?", (rid,)).fetchone()
            if not row: await q.edit_message_text("Auto Reply পাওয়া যায়নি।"); return
            if action=="toggle":
                c.execute("UPDATE auto_replies SET enabled=? WHERE id=?", (0 if row["enabled"] else 1,rid))
                await q.edit_message_text("✅ Status পরিবর্তন হয়েছে।")
            elif action=="delete":
                c.execute("DELETE FROM auto_replies WHERE id=?", (rid,))
                await q.edit_message_text("🗑 Auto Reply মুছে ফেলা হয়েছে।")
            elif action=="edit":
                set_state(context,"reply_edit",reply_id=rid)
                await q.edit_message_text("নতুন Keyword এবং Reply লিখুন: keyword | reply")
        return
    if data.startswith("sched:edit:"):
        sid=int(data.split(":")[2])
        with db() as c: r=c.execute("SELECT * FROM scheduled_posts WHERE id=? AND owner_id=? AND status='pending'",(sid,uid)).fetchone()
        if not r: await q.edit_message_text("Pending Schedule পাওয়া যায়নি।"); return
        set_state(context,"schedule_edit",schedule_id=sid)
        await q.edit_message_text("নতুন সম্পূর্ণ Post Text লিখুন:")
        return
    if data.startswith("draft:post:"):
        did=int(data.split(":")[2])
        with db() as c: r=c.execute("SELECT * FROM drafts WHERE id=? AND owner_id=?",(did,uid)).fetchone()
        if not r: await q.edit_message_text("Draft পাওয়া যায়নি।"); return
        try:
            await post_to_channel(context,uid,r["channel_id"],r["body"],"draft",channel_no_preview(r["channel_id"]))
            with db() as c: c.execute("DELETE FROM drafts WHERE id=?", (did,))
            await q.edit_message_text("✅ Draft প্রকাশিত হয়েছে।")
        except Exception as e: await record_failure(context,uid,r["channel_id"],r["body"],e); await q.edit_message_text("❌ Post ব্যর্থ।")
        return
    if data.startswith("fail:retry:"):
        fid=int(data.split(":")[2])
        with db() as c: r=c.execute("SELECT * FROM post_failures WHERE id=? AND owner_id=? AND status='failed'",(fid,uid)).fetchone()
        if not r: await q.edit_message_text("Retry করার মতো Failure পাওয়া যায়নি।"); return
        try:
            await post_to_channel(context,uid,r["channel_id"],r["body"],"retry",channel_no_preview(r["channel_id"]))
            with db() as c: c.execute("UPDATE post_failures SET status='retried' WHERE id=?", (fid,))
            await q.edit_message_text("✅ Retry সফল হয়েছে।")
        except Exception as e: await q.edit_message_text(f"❌ Retry ব্যর্থ: {str(e)[:200]}")
        return
    if data.startswith("postcopy:"):
        pid=int(data.split(":")[1])
        with db() as c: r=c.execute("SELECT * FROM posts WHERE id=? AND owner_id=?", (pid,uid)).fetchone()
        if not r or not r["body"]: await q.edit_message_text("এই পুরোনো Post-এর Text সংরক্ষিত নেই।"); return
        set_state(context,"copy_post_target",post_id=pid,body=r["body"])
        await q.edit_message_text("কোন Channel-এ Copy করবেন? /addchannel দিয়ে যুক্ত করুন, তারপর Channel নির্বাচন করতে /channels দেখুন।\nএখন Channel ID লিখুন:")
        return
    if data.startswith("lang:"):
        _, mode = data.split(":")
        set_state(context,"translate_text",mode=mode)
        await q.edit_message_text("অনুবাদ করার Text পাঠান।")
        return

async def show_channel_settings(q,cid):
    no_preview=channel_no_preview(cid)
    await q.edit_message_text(f"⚙️ Channel Settings\nChannel: {cid}\nLink Preview: {'OFF' if no_preview else 'ON'}",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("Toggle Link Preview",callback_data=f"chset:preview:{cid}")],
            [InlineKeyboardButton("🧪 Test Post",callback_data=f"pick:test:{cid}")],
            [InlineKeyboardButton("⬅️ Main Menu",callback_data="admin:home")]]))

async def channel_post(update,context):
    msg=update.channel_post
    if not msg or not get_channel(msg.chat_id): return
    with db() as c: rules=c.execute("SELECT destination_id FROM forward_rules WHERE source_id=? AND enabled=1",(msg.chat_id,)).fetchall()
    for r in rules:
        try: await context.bot.copy_message(r["destination_id"],msg.chat_id,msg.message_id)
        except Exception: log.exception("Auto-forward failed")

async def translate_text(text, mode):
    src,dst=("bn","en") if mode=="bn_en" else ("en","bn")
    url=TRANSLATION_API+"?"+urllib.parse.urlencode({"q":text,"langpair":f"{src}|{dst}"})
    def fetch():
        req=urllib.request.Request(url,headers={"User-Agent":"RafimChannelMaster/1.0"})
        with urllib.request.urlopen(req,timeout=15) as resp: return json.loads(resp.read().decode("utf-8"))
    data=await asyncio.to_thread(fetch)
    result=data.get("responseData",{}).get("translatedText")
    if not result: raise RuntimeError("Translation service returned no result")
    return result

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg,u=update.effective_message,update.effective_user
    if not msg or not u or not msg.text: return
    uid,text=u.id,msg.text.strip()
    state,data=context.user_data.get("state"),context.user_data.get("data",{})
    with db() as c: maintenance=c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
    if maintenance=="1" and not is_admin(uid):
        await msg.reply_text("🛠 বট Maintenance Mode-এ আছে।"); return
    protected_states = {
        "add_channel_forward","post_text","schedule_text","schedule_minutes","schedule_edit",
        "delete_text","delete_minutes","pin_message","bulk_pin_ids","giveaway_prize",
        "react_message","react_emoji","designer_text","designer_preview","welcome_text",
        "template_name","template_body","test_post_text","copy_post_target",
        "reply_add","reply_edit","add_admin","remove_admin","broadcast","translate_publish_channel"
    }
    if state == "add_channel_forward":
        import re
        m = re.search(r"(?:https?://)?(?:www\.)?t\.me/([A-Za-z0-9_]{5,})", text)
        candidate = ("@" + m.group(1)) if m else (text if text.startswith("@") else None)
        if not candidate:
            await msg.reply_text("Public Channel-এর @username / t.me লিংক দিন অথবা Channel-এর একটি Post Forward করুন.")
            return
        try:
            ch = await context.bot.get_chat(candidate)
            requester = await context.bot.get_chat_member(ch.id, uid)
            if requester.status not in ("administrator", "creator"):
                await msg.reply_text("⛔ আপনি এই Channel-এর Admin বা Owner নন। তাই Channel যুক্ত করা যাবে না.")
                return
            me = await context.bot.get_me()
            bot_member = await context.bot.get_chat_member(ch.id, me.id)
            if bot_member.status not in ("administrator", "creator"):
                await msg.reply_text("⚠️ আগে বটকে এই Channel-এর Admin করুন, তারপর আবার চেষ্টা করুন.")
                return
            with db() as c:
                c.execute("INSERT INTO channels(chat_id,title,username,owner_id,added_at) VALUES(?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,username=excluded.username", (ch.id,ch.title or "",ch.username or "",uid,now_text()))
                c.execute("INSERT OR IGNORE INTO channel_admins(channel_id,user_id,added_at) VALUES(?,?,?)", (ch.id,uid,now_text()))
            clear_state(context); audit(uid,"channel_added",str(ch.id))
            await msg.reply_text(f"✅ Channel যুক্ত হয়েছে: {ch.title or ch.id}",reply_markup=main_keyboard(uid))
        except Exception as e:
            log.info("Public channel add failed: %s", e)
            await msg.reply_text("⛔ Channel যাচাই করা যায়নি। সঠিক Public @username দিন অথবা Channel Post Forward করুন.")
        return

    admin_only_states = {"add_admin", "remove_admin", "broadcast"}
    if state in admin_only_states and not is_admin(uid):
        clear_state(context)
        await msg.reply_text("⛔ এই কাজটি শুধু Bot Admin করতে পারবেন।")
        return
    if text in ("⬅️ Main Menu","🏠 Main Menu","/cancel"):
        clear_state(context); await msg.reply_text("Main Menu",reply_markup=main_keyboard(uid)); return
    # Management menus are strictly admin-only.
    management_buttons = {
        "📨 Auto Post":"post","⏰ Schedule Post":"schedule","🔁 Auto Forward":"forward_source",
        "🎨 Post Designer":"designer","🎁 Giveaway":"giveaway","❤️ Reaction Manager":"react",
        "📌 Pin & Post Manager":"pin","📊 Analytics":"analytics","🗑 Auto Delete":"delete",
        "👋 Welcome Message":"welcome","🧩 Post Templates":"template",
        "🧪 Test Post":"test","📌 Bulk Pin":"bulkpin","⚙️ Channel Settings":"settings"
    }
    if text in management_buttons:
        await choose_channel(update,context,management_buttons[text]); return
    if text=="🧰 More Tools":
        await msg.reply_text("🧰 More Tools\n⚙️ Channel Settings — Channel নির্বাচন করতে /channels ব্যবহার করুন\n🧪 Test Post — Channel Settings থেকে\n💬 Auto Reply Manager — নিচের Auto Reply মেনু"); return
    if text=="💬 Auto Reply":
        with db() as c: rows=c.execute("SELECT * FROM auto_replies ORDER BY id DESC LIMIT 30").fetchall()
        buttons=[[InlineKeyboardButton(f"{'🟢' if r['enabled'] else '⚪'} {r['keyword'][:22]}",
                 callback_data=f"ar:toggle:{r['id']}"),
                 InlineKeyboardButton("✏️",callback_data=f"ar:edit:{r['id']}"),
                 InlineKeyboardButton("🗑",callback_data=f"ar:delete:{r['id']}")] for r in rows]
        buttons.append([InlineKeyboardButton("➕ Add Auto Reply",callback_data="ar:add:0")])
        await msg.reply_text("💬 Auto Reply Manager\nKeyword match বটের private chat/group messages-এ কাজ করে; Channel comment monitoring নয়.",
                             reply_markup=InlineKeyboardMarkup(buttons)); return
    if text=="🗂 Schedule History":
        with db() as c: rows=c.execute("SELECT * FROM scheduled_posts WHERE owner_id=? ORDER BY id DESC LIMIT 20",(uid,)).fetchall()
        if not rows: await msg.reply_text("Schedule নেই।"); return
        lines=[f"#{r['id']} | {r['run_at']} | {r['status']} | Channel {r['channel_id']}" for r in rows]
        btns=[[InlineKeyboardButton(f"✏️ Edit Schedule #{r['id']}",callback_data=f"sched:edit:{r['id']}")]
              for r in rows if r["status"]=="pending"]
        await msg.reply_text("🗂 Schedule History\n"+"\n".join(lines),reply_markup=InlineKeyboardMarkup(btns) if btns else None); return
    if text=="📋 Posting Queue":
        with db() as c: rows=c.execute("SELECT * FROM scheduled_posts WHERE owner_id=? AND status='pending' ORDER BY run_at",(uid,)).fetchall()
        await msg.reply_text("📋 Posting Queue\n"+("\n".join(f"#{r['id']} • {r['run_at']} • {r['channel_id']}" for r in rows) if rows else "Queue খালি।")); return
    if text=="📚 Post History":
        with db() as c: rows=c.execute("SELECT * FROM posts WHERE owner_id=? ORDER BY id DESC LIMIT 20",(uid,)).fetchall()
        if not rows: await msg.reply_text("Post History খালি।"); return
        lines=[f"#{r['id']} • Channel {r['channel_id']} • Msg {r['message_id']} • {r['created_at']} • {r['kind']}" for r in rows]
        btns=[[InlineKeyboardButton(f"📄 Copy #{r['id']}",callback_data=f"postcopy:{r['id']}")] for r in rows if r["body"]]
        await msg.reply_text("📚 Post History\n"+"\n".join(lines),reply_markup=InlineKeyboardMarkup(btns) if btns else None); return
    if text=="🔎 Search Post":
        set_state(context,"search_post")
        await msg.reply_text("Post History-তে খুঁজতে Keyword লিখুন:"); return
    if text=="📝 Drafts":
        with db() as c: rows=c.execute("SELECT * FROM drafts WHERE owner_id=? ORDER BY id DESC LIMIT 20",(uid,)).fetchall()
        if not rows: await msg.reply_text("কোনো Draft নেই।"); return
        buttons=[[InlineKeyboardButton(f"📤 Draft #{r['id']} • {r['channel_id']}",callback_data=f"draft:post:{r['id']}")] for r in rows]
        await msg.reply_text("📝 Saved Drafts:",reply_markup=InlineKeyboardMarkup(buttons)); return
    if text=="🔄 Retry Failed Post":
        with db() as c: rows=c.execute("SELECT * FROM post_failures WHERE owner_id=? AND status='failed' ORDER BY id DESC LIMIT 15",(uid,)).fetchall()
        if not rows: await msg.reply_text("Failed Post নেই।"); return
        buttons=[[InlineKeyboardButton(f"🔁 Retry #{r['id']} • {r['channel_id']}",callback_data=f"fail:retry:{r['id']}")] for r in rows]
        await msg.reply_text("🔄 Failed Posts:",reply_markup=InlineKeyboardMarkup(buttons)); return
    if text=="📌 Bulk Pin":
        await choose_channel(update,context,"bulkpin"); return
    if text=="🌐 Language Converter":
        await msg.reply_text("অনুবাদের দিক নির্বাচন করুন:",reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("বাংলা ➜ English",callback_data="lang:bn_en")],
            [InlineKeyboardButton("English ➜ বাংলা",callback_data="lang:en_bn")]])); return
    if text=="📦 Backup":
        if not is_admin(uid): await msg.reply_text("শুধু Admin Backup নিতে পারবেন।"); return
        await send_backup(update,context); return
    if text=="📢 My Channels" or text=="/channels":
        chs=get_channels(uid); await msg.reply_text("\n".join(f"{r['title']} ({r['chat_id']})" for r in chs) if chs else "কোনো Channel নেই।"); return
    if text=="⚙️ Settings":
        await msg.reply_text("⚙️ Settings\n/addchannel — Channel যুক্ত করুন\n/channels — Channel List\n/cancel — কাজ বাতিল\n\nChannel-wise Settings: Admin → Channel Settings"); return
    if text=="🛡 Admin Panel":
        if is_admin(uid): await msg.reply_text("🛡 Admin Panel",reply_markup=admin_keyboard())
        else: await msg.reply_text("Access denied.")
        return
    if text=="🎁 Giveaway Results" and is_admin(uid):
        with db() as c: rows=c.execute("SELECT g.id,g.prize,g.status,COUNT(e.user_id) n FROM giveaways g LEFT JOIN giveaway_entries e ON e.giveaway_id=g.id GROUP BY g.id ORDER BY g.id DESC LIMIT 30").fetchall()
        btns=[[InlineKeyboardButton(f"#{r['id']} {r['prize'][:20]} • {r['n']}",callback_data=f"gresult:{r['id']}")] for r in rows]
        await msg.reply_text("Giveaway Results:",reply_markup=InlineKeyboardMarkup(btns) if btns else None); return
    if text=="➕ Add Admin" and is_admin(uid): set_state(context,"add_admin"); await msg.reply_text("Numeric Telegram User ID দিন:"); return
    if text=="➖ Remove Admin" and is_admin(uid): set_state(context,"remove_admin"); await msg.reply_text("যে Admin সরাবেন তার User ID দিন:"); return
    if text=="📣 Broadcast" and is_admin(uid): set_state(context,"broadcast"); await msg.reply_text("Broadcast Text লিখুন:"); return
    if text=="📈 Bot Statistics" and is_admin(uid):
        with db() as c:
            vals=[c.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"] for t in ("users","channels","posts","admins","giveaways")]
        await msg.reply_text(f"📈 Statistics\nUsers: {vals[0]}\nChannels: {vals[1]}\nPosts: {vals[2]}\nAdmins: {vals[3]}\nGiveaways: {vals[4]}"); return
    if text=="🔧 Maintenance" and is_admin(uid):
        with db() as c:
            cur=c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()["value"]
            val="0" if cur=="1" else "1"; c.execute("UPDATE settings SET value=? WHERE key='maintenance'",(val,))
        await msg.reply_text("Maintenance Mode: "+("ON" if val=="1" else "OFF")); return
    # Auto Reply manager callback Add
    if state=="search_post":
        with db() as c: rows=c.execute("SELECT * FROM posts WHERE owner_id=? AND body LIKE ? ORDER BY id DESC LIMIT 15",(uid,f"%{text}%")).fetchall()
        clear_state(context)
        if not rows: await msg.reply_text("মিল থাকা Post পাওয়া যায়নি।"); return
        btns=[[InlineKeyboardButton(f"📄 Copy Post #{r['id']} • {r['channel_id']}",callback_data=f"postcopy:{r['id']}")] for r in rows]
        await msg.reply_text("🔎 Search Results:",reply_markup=InlineKeyboardMarkup(btns)); return
    if state=="post_text":
        try: await post_to_channel(context,uid,data["channel_id"],text,"manual",channel_no_preview(data["channel_id"]))
        except Exception as e: await record_failure(context,uid,data["channel_id"],text,e); await msg.reply_text("❌ Post ব্যর্থ হয়েছে। Failure list থেকে Retry করা যাবে।"); return
        clear_state(context); await msg.reply_text("✅ Post প্রকাশিত হয়েছে।",reply_markup=main_keyboard(uid)); return
    if state=="schedule_text":
        set_state(context,"schedule_minutes",channel_id=data["channel_id"],text=text); await msg.reply_text("কত মিনিট পরে পোস্ট হবে? (১–৪৩২০০)"); return
    if state=="schedule_minutes":
        try:
            minutes=int(text)
            if not 1<=minutes<=43200: raise ValueError
            run_at=datetime.now()+timedelta(minutes=minutes)
            with db() as c:
                cur=c.execute("INSERT INTO scheduled_posts(owner_id,channel_id,text,run_at,status) VALUES(?,?,?,?, 'pending')",
                              (uid,data["channel_id"],data["text"],run_at.isoformat(timespec="seconds")))
                sid=cur.lastrowid
                row=c.execute("SELECT * FROM scheduled_posts WHERE id=?",(sid,)).fetchone()
            queue_schedule(context.application,row); clear_state(context)
            await msg.reply_text(f"⏰ Schedule তৈরি হয়েছে। ID: {sid}",reply_markup=main_keyboard(uid))
        except ValueError: await msg.reply_text("১–৪৩২০০ মিনিটের মধ্যে সংখ্যা দিন.")
        return
    if state=="schedule_edit":
        sid=data["schedule_id"]
        with db() as c:
            r=c.execute("SELECT * FROM scheduled_posts WHERE id=? AND owner_id=? AND status='pending'",(sid,uid)).fetchone()
            if not r: await msg.reply_text("Schedule আর Pending নেই।"); clear_state(context); return
            c.execute("UPDATE scheduled_posts SET text=? WHERE id=?",(text,sid))
            row=c.execute("SELECT * FROM scheduled_posts WHERE id=?",(sid,)).fetchone()
        for job in context.application.job_queue.get_jobs_by_name(schedule_name(sid)): job.schedule_removal()
        queue_schedule(context.application,row); clear_state(context); await msg.reply_text("✅ Scheduled Post আপডেট হয়েছে।"); return
    if state=="delete_text":
        set_state(context,"delete_minutes",channel_id=data["channel_id"],text=text); await msg.reply_text("কত মিনিট পর Delete হবে? (১–১০০৮০)"); return
    if state=="delete_minutes":
        try:
            mins=int(text)
            if not 1<=mins<=10080: raise ValueError
            sent=await post_to_channel(context,uid,data["channel_id"],data["text"],"auto_delete")
            context.job_queue.run_once(delete_message_job,mins*60,data={"chat_id":data["channel_id"],"message_id":sent.message_id})
            clear_state(context); await msg.reply_text(f"✅ প্রকাশিত। {mins} মিনিট পর Delete হবে।")
        except ValueError: await msg.reply_text("১–১০০৮০-এর মধ্যে সংখ্যা দিন।")
        except Exception as e: await record_failure(context,uid,data["channel_id"],data["text"],e); await msg.reply_text("❌ Post করা যায়নি।")
        return
    if state=="pin_message":
        try: await context.bot.pin_chat_message(data["channel_id"],int(text),disable_notification=True); clear_state(context); await msg.reply_text("📌 Pin করা হয়েছে।")
        except ValueError: await msg.reply_text("সঠিক Message ID দিন।")
        except Exception: await msg.reply_text("❌ Pin করা যায়নি। Bot-এর Pin Messages permission পরীক্ষা করুন।")
        return
    if state=="bulk_pin_ids":
        try:
            ids=[int(x.strip()) for x in text.split(",") if x.strip()]
            if not ids or len(ids)>50: raise ValueError
            ok=bad=0
            for mid in ids:
                try: await context.bot.pin_chat_message(data["channel_id"],mid,disable_notification=True); ok+=1
                except Exception: bad+=1
            clear_state(context); await msg.reply_text(f"📌 Bulk Pin শেষ\nসফল: {ok}\nব্যর্থ: {bad}")
        except ValueError: await msg.reply_text("সর্বোচ্চ ৫০টি comma-separated numeric Message ID দিন।")
        return
    if state=="giveaway_prize":
        cid=data["channel_id"]
        with db() as c:
            cur=c.execute("INSERT INTO giveaways(owner_id,channel_id,prize,created_at) VALUES(?,?,?,?)",(uid,cid,text,now_text()))
            gid=cur.lastrowid
        try:
            sent=await context.bot.send_message(cid,f"🎁 GIVEAWAY\n\n🏆 Prize: {text}\n\nঅংশগ্রহণ করতে Join চাপ দিন!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎉 Join Giveaway (0)",callback_data=f"give:{gid}")]]))
            with db() as c: c.execute("UPDATE giveaways SET message_id=? WHERE id=?",(sent.message_id,gid))
            clear_state(context); await msg.reply_text(f"✅ Giveaway প্রকাশিত হয়েছে। ID: {gid}")
        except Exception as e: await record_failure(context,uid,cid,text,e); await msg.reply_text("❌ Giveaway প্রকাশ করা যায়নি।")
        return
    if state=="react_message":
        try: set_state(context,"react_emoji",channel_id=data["channel_id"],message_id=int(text)); await msg.reply_text("একটি Emoji দিন (👍 / ❤️):")
        except ValueError: await msg.reply_text("সঠিক Message ID দিন।")
        return
    if state=="react_emoji":
        try: await context.bot.set_message_reaction(data["channel_id"],data["message_id"],reaction=[ReactionTypeEmoji(emoji=text)])
        except Exception: await msg.reply_text("❌ Reaction সেট করা যায়নি।"); return
        clear_state(context); await msg.reply_text("❤️ Reaction সেট হয়েছে।"); return
    if state=="designer_text":
        # Emoji frames vary on every design; original user text remains unchanged.
        frames=[("🌟━━━━━━━━━━━━🌟","✨━━━━━━━━━━━━✨"),("🔥════════════🔥","💎════════════💎"),
                ("🚀────────────🚀","🎯────────────🎯"),("💠━━━━━━━━━━━━💠","🌈━━━━━━━━━━━━🌈")]
        top,bottom=random.choice(frames)
        set_state(context,"designer_preview",channel_id=data["channel_id"],body=f"{top}\n\n{text}\n\n{bottom}")
        await msg.reply_text("🎨 Post Preview:\n\n"+context.user_data["data"]["body"],
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Publish",callback_data="designer:publish"),
                 InlineKeyboardButton("🔄 Random Emoji",callback_data="designer:refresh")],
                [InlineKeyboardButton("📝 Save Draft",callback_data="designer:draft"),
                 InlineKeyboardButton("❌ Cancel",callback_data="designer:cancel")]])); return
    if state=="welcome_text":
        with db() as c: c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",(f"welcome:{data['group_id']}",text))
        clear_state(context); await msg.reply_text("✅ Welcome Message সংরক্ষিত হয়েছে।"); return
    if state=="template_name":
        set_state(context,"template_body",channel_id=data["channel_id"],name=text); await msg.reply_text("Template-এর সম্পূর্ণ Text লিখুন:"); return
    if state=="template_body":
        with db() as c: c.execute("INSERT INTO templates(owner_id,name,body) VALUES(?,?,?)",(uid,data["name"],text))
        clear_state(context); await msg.reply_text("✅ Template সংরক্ষিত হয়েছে।"); return
    if state=="test_post_text":
        context.user_data["test_body"]=text
        await msg.reply_text("🧪 Test Post Preview:\n\n"+text,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Send Test to Me",callback_data="test:send"),
                                                InlineKeyboardButton("Publish to Channel",callback_data="test:publish")]])); return
    if state=="copy_post_target":
        try:
            cid=int(text)
            if not can_use_channel(uid,cid): await msg.reply_text("এই Channel আপনার ব্যবহারের অনুমতিতে নেই।"); return
            await post_to_channel(context,uid,cid,data["body"],"copy",channel_no_preview(cid))
            clear_state(context); await msg.reply_text("✅ Post Copy করা হয়েছে।")
        except ValueError: await msg.reply_text("Numeric Channel ID দিন।")
        except Exception as e: await record_failure(context,uid,int(text),data["body"],e); await msg.reply_text("❌ Copy করা যায়নি।")
        return
    if state=="translate_text":
        try:
            result=await translate_text(text,data["mode"])
            context.user_data["translation_preview"]=result
            await msg.reply_text("🌐 Translation Preview:\n\n"+result,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📋 Copy Result",callback_data="translate:copy"),
                                                    InlineKeyboardButton("❌ Close",callback_data="translate:close")]]))
        except Exception as e: await msg.reply_text(f"অনুবাদ করা যায়নি। Translation service সাময়িকভাবে unavailable হতে পারে.\n{str(e)[:180]}")
        clear_state(context); return
    if state=="reply_edit":
        try:
            keyword,reply=[x.strip() for x in text.split("|",1)]
            with db() as c: c.execute("UPDATE auto_replies SET keyword=?,reply=? WHERE id=?",(keyword,reply,data["reply_id"]))
            clear_state(context); await msg.reply_text("✅ Auto Reply আপডেট হয়েছে।")
        except ValueError: await msg.reply_text("এই ফরম্যাটে দিন: keyword | reply")
        return
    if state=="add_admin" and is_admin(uid):
        try:
            aid=int(text)
            with db() as c: c.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)",(aid,))
            clear_state(context); await msg.reply_text("✅ Admin যুক্ত হয়েছে।")
        except ValueError: await msg.reply_text("Numeric User ID দিন।")
        return
    if state=="remove_admin" and is_admin(uid):
        try:
            aid=int(text)
            if aid in ADMIN_IDS: await msg.reply_text("Primary Admin সরানো যাবে না।"); return
            with db() as c: c.execute("DELETE FROM admins WHERE user_id=?",(aid,))
            clear_state(context); await msg.reply_text("✅ Admin সরানো হয়েছে।")
        except ValueError: await msg.reply_text("Numeric User ID দিন।")
        return
    if state=="broadcast" and is_admin(uid):
        with db() as c: users=c.execute("SELECT user_id FROM users").fetchall()
        ok=fail=0
        for r in users:
            try: await context.bot.send_message(r["user_id"],text); ok+=1; await asyncio.sleep(.05)
            except Exception: fail+=1
        clear_state(context); await msg.reply_text(f"📣 Broadcast সম্পন্ন\nসফল: {ok}\nব্যর্থ: {fail}"); return
    # Auto replies only operate in chats where the bot receives ordinary messages.
    with db() as c: replies=c.execute("SELECT keyword,reply FROM auto_replies WHERE enabled=1").fetchall()
    for r in replies:
        if r["keyword"].lower() in text.lower():
            await msg.reply_text(r["reply"]); return
    await msg.reply_text("মেনু থেকে একটি ফিচার নির্বাচন করুন।",reply_markup=main_keyboard(uid))

async def designer_callback(update,context):
    q=update.callback_query; uid=q.from_user.id; data=q.data
    st= context.user_data.get("state")
    d=context.user_data.get("data",{})
    if data=="designer:cancel": clear_state(context); await q.edit_message_text("Designer বাতিল হয়েছে।"); return
    if data in ("designer:refresh","designer:draft","designer:publish"):
        body=d.get("body","")
        if not body: await q.edit_message_text("Preview পাওয়া যায়নি।"); return
        if data=="designer:refresh":
            frames=[("🌟━━━━━━━━━━━━🌟","✨━━━━━━━━━━━━✨"),("🔥════════════🔥","💎════════════💎"),
                    ("🚀────────────🚀","🎯────────────🎯"),("💠━━━━━━━━━━━━💠","🌈━━━━━━━━━━━━🌈")]
            top,bottom=random.choice(frames)
            # Preserve the original text between the current frame lines.
            parts=body.split("\n\n")
            core=parts[1] if len(parts)>2 else body
            d["body"]=f"{top}\n\n{core}\n\n{bottom}"
            await q.edit_message_text("🎨 নতুন Preview:\n\n"+d["body"],reply_markup=q.message.reply_markup); return
        if data=="designer:draft":
            with db() as c: c.execute("INSERT INTO drafts(owner_id,channel_id,body,created_at) VALUES(?,?,?,?)",(uid,d["channel_id"],body,now_text()))
            clear_state(context); await q.edit_message_text("📝 Draft সংরক্ষিত হয়েছে।"); return
        try:
            await post_to_channel(context,uid,d["channel_id"],body,"designer",channel_no_preview(d["channel_id"]))
            clear_state(context); await q.edit_message_text("✅ Styled Post প্রকাশিত হয়েছে।")
        except Exception as e: await record_failure(context,uid,d["channel_id"],body,e); await q.edit_message_text("❌ Post ব্যর্থ হয়েছে।")
        return
    if data=="ar:add:0":
        set_state(context,"reply_add")
        await q.message.reply_text("Keyword এবং Reply লিখুন: keyword | reply"); return

async def misc_callback(update,context):
    q=update.callback_query; data=q.data or ""; uid=q.from_user.id
    if data.startswith("designer:") or data.startswith("ar:add:"):
        await designer_callback(update,context); return
    await q.answer()
    if data.startswith("chset:preview:"):
        cid=int(data.split(":")[2])
        if not can_use_channel(uid,cid): await q.edit_message_text("Access denied."); return
        val=not channel_no_preview(cid)
        with db() as c: c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",(f"channel:{cid}:no_preview","1" if val else "0"))
        await show_channel_settings(q,cid); return
    if data=="test:send":
        body=context.user_data.get("test_body")
        if not body: await q.edit_message_text("Test Text পাওয়া যায়নি।"); return
        try: await context.bot.send_message(uid,"🧪 TEST POST\n\n"+body); await q.edit_message_text("✅ Test আপনার Private Chat-এ পাঠানো হয়েছে।")
        except Exception: await q.edit_message_text("আগে Bot-এ /start দিন, তারপর Test করুন।")
        return
    if data=="test:publish":
        body=context.user_data.get("test_body"); d=context.user_data.get("data",{})
        if not body: await q.edit_message_text("Test Text পাওয়া যায়নি।"); return
        try: await post_to_channel(context,uid,d["channel_id"],body,"test",channel_no_preview(d["channel_id"])); await q.edit_message_text("✅ Channel-এ প্রকাশিত হয়েছে।")
        except Exception as e: await record_failure(context,uid,d["channel_id"],body,e); await q.edit_message_text("❌ প্রকাশ করা যায়নি।")
        return
    if data=="translate:copy":
        result=context.user_data.get("translation_preview")
        if result: await context.bot.send_message(uid,result); await q.edit_message_text("অনুবাদটি Private Chat-এ পাঠানো হয়েছে।")
        else: await q.edit_message_text("Translation পাওয়া যায়নি.")
        return
    if data=="translate:close": await q.edit_message_text("Translation বন্ধ করা হয়েছে।"); return

async def new_member(update,context):
    msg=update.effective_message
    if not msg or not msg.new_chat_members: return
    with db() as c: w=c.execute("SELECT value FROM settings WHERE key=?",(f"welcome:{msg.chat_id}",)).fetchone()
    if not w: return
    for m in msg.new_chat_members:
        try: await msg.reply_text(w["value"].replace("{name}",m.first_name or "বন্ধু"))
        except Exception: log.exception("Welcome failed")

async def pickwinner(update,context):
    if not is_admin(update.effective_user.id): await update.effective_message.reply_text("Access denied."); return
    if not context.args: await update.effective_message.reply_text("ব্যবহার: /pickwinner GIVEAWAY_ID"); return
    try: gid=int(context.args[0])
    except ValueError: await update.effective_message.reply_text("সঠিক ID দিন।"); return
    result,error=await safe_pick_winner(context,gid,update.effective_user.id)
    if error: await update.effective_message.reply_text(error); return
    w=result["winner"]
    await update.effective_message.reply_text(f"🏆 Winner প্রকাশিত হয়েছে!\nName: {w['first_name'] or 'Winner'}\nID: {w['user_id']}\nMessage: {result['message_id']}")

async def addreply(update,context):
    uid=update.effective_user.id
    if len(context.args)<2: await update.effective_message.reply_text("ব্যবহার: /addreply keyword উত্তর"); return
    with db() as c: c.execute("INSERT INTO auto_replies(owner_id,keyword,reply,enabled) VALUES(?,?,?,1)",(uid,context.args[0]," ".join(context.args[1:])))
    await update.effective_message.reply_text("✅ Auto Reply সংরক্ষিত হয়েছে।")

async def listchannels(update,context):
    chs=get_channels(update.effective_user.id)
    await update.effective_message.reply_text("\n".join(f"{r['title']} — {r['chat_id']}" for r in chs) if chs else "কোনো Channel নেই।")

async def send_backup(update,context):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    tables=["users","admins","channels","settings","auto_replies","forward_rules","scheduled_posts",
            "posts","giveaways","giveaway_entries","templates","audit","drafts","post_failures"]
    dump={}
    with db() as c:
        for t in tables: dump[t]=[dict(r) for r in c.execute(f"SELECT * FROM {t}").fetchall()]
    path=f"backup_{update.effective_user.id}.json"
    try:
        with open(path,"w",encoding="utf-8") as f: json.dump(dump,f,ensure_ascii=False,indent=2)
        with open(path,"rb") as f: await update.effective_message.reply_document(f,filename="rafim_channel_master_backup.json",caption="📦 RAFIM CHANNEL MASTER PRO Backup")
    finally:
        if os.path.exists(path): os.remove(path)

async def error_handler(update,context):
    log.error("Unhandled exception",exc_info=context.error)

def run_web():
    web.run(host="0.0.0.0",port=PORT,use_reloader=False,threaded=True)

def main():
    if not BOT_TOKEN: raise RuntimeError("Render Environment Variables-এ নতুন BOT_TOKEN সেট করুন।")
    if not ADMIN_IDS: raise RuntimeError("Render Environment Variables-এ ADMIN_IDS সেট করুন।")
    init_db()
    threading.Thread(target=run_web,daemon=True).start()
    app=Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("help",help_cmd))
    app.add_handler(CommandHandler("cancel",cancel))
    app.add_handler(CommandHandler("addchannel",addchannel_command))
    app.add_handler(CommandHandler("pickwinner",pickwinner))
    app.add_handler(CommandHandler("addreply",addreply))
    app.add_handler(CommandHandler("channels",listchannels))
    app.add_handler(CallbackQueryHandler(callback_handler,pattern=r"^(?!designer:|ar:add:|chset:|test:|translate:).+"))
    app.add_handler(CallbackQueryHandler(misc_callback))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,new_member))
    app.add_handler(MessageHandler(filters.FORWARDED,register_forwarded_channel))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST,channel_post))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_handler))
    app.add_error_handler(error_handler)
    restore_scheduled_jobs(app)
    log.info("RAFIM CHANNEL MASTER PRO starting on Python %s", __import__("sys").version.split()[0])

    # Python 3.14 no longer creates a default event loop automatically.
    # Create and register one explicitly before PTB 21.x run_polling().
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            close_loop=True
        )
    finally:
        # Ensure no stale loop remains if Render restarts the process.
        try:
            if not loop.is_closed():
                loop.close()
        finally:
            asyncio.set_event_loop(None)

if __name__=="__main__":
    main()
