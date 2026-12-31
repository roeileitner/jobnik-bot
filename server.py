"""The program that runs all day: scans the job boards every 5 minutes and sends each person their alerts.

    python server.py                       run until stopped
    python server.py import state.json     once, before the first run: take over what the GitHub version already sent

Settings come from the environment (on the server: /etc/jobnik.env):
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   the bot, and the chat of its owner (the admin)
    DATA_DIR                               where jobnik.db is kept. It holds people's Telegram numbers: never publish it
    TRAFFIC_LIMIT_GB, CREDIT_USD           the free allowance per month, for the usage warnings
    MAIL_USER, MAIL_PASS, MAIL_HOST        optional: dedicated IMAP mailbox for job alert emails (LinkedIn, Workday, etc.)

Two threads: one scans, one answers messages. Everything they remember is in the database, and a job is marked as handled
for a person only after Telegram accepted the message, so nothing is lost or sent twice when the program is restarted.
"""
import concurrent.futures as cf
import contextlib
import csv
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import bot
import details
import mail

DATA = os.environ.get("DATA_DIR") or bot.HERE
SUMMARY_HOUR = 9             # the daily message to the admin, Israel time
OPEN_HOURS = 12              # a job counts as open while its board listed it in the last hours (some boards are read fully only every few hours)
LIST_FROM = 11               # this many jobs at once are sent as a list, not as separate alerts
MAX_WAITING = 20             # requests to join that wait for an answer; protects the admin from floods
ON_COURSE_DAYS = 5           # days of a month before its usage is projected to the end of the month

HELP = """I watch the career pages of over 500 tech companies in Israel and send new student and intern jobs as soon as I find them.

/jobs - all student jobs open now
/settings - all student jobs, or only ⭐ software, data, AI and security
/mute <i>company</i> - no alerts from a company
/muted - muted companies, and how to get them back
/stop - no more alerts, and delete my details"""
ADMIN_HELP = "\n\n<b>Only for you</b>\n/users - who uses the bot, and remove someone\n/status - boards, usage and last scan"


# ---------------------------------------------------------------- memory
class Memory:
    """The database. One connection for both threads; every change is on disk when the call returns."""

    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS users (chat INTEGER PRIMARY KEY, status TEXT, name TEXT DEFAULT '', stars INTEGER DEFAULT 0, since INTEGER);
            CREATE TABLE IF NOT EXISTS muted (chat INTEGER, company TEXT, PRIMARY KEY (chat, company));
            CREATE TABLE IF NOT EXISTS handled (chat INTEGER, job TEXT, day TEXT, PRIMARY KEY (chat, job));
            CREATE TABLE IF NOT EXISTS jobs (job TEXT PRIMARY KEY, company TEXT, grade INTEGER, title TEXT, url TEXT, place TEXT,
                                             posted TEXT, updated TEXT, first INTEGER, listed INTEGER, summary TEXT);
            CREATE TABLE IF NOT EXISTS boards (board TEXT PRIMARY KEY, known INTEGER DEFAULT 0, fails INTEGER DEFAULT 0, tried INTEGER DEFAULT 0, error TEXT);
            CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT);""")

    def run(self, sql, *values):
        with self.lock:
            return self.db.execute(sql, values).fetchall()

    @contextlib.contextmanager
    def together(self):
        """Several changes that are kept all or none."""
        with self.lock:
            self.db.execute("BEGIN")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def get(self, name, default=None):
        found = self.run("SELECT value FROM meta WHERE name = ?", name)
        return json.loads(found[0][0]) if found else default

    def put(self, name, value):
        self.run("INSERT OR REPLACE INTO meta VALUES (?, ?)", name, json.dumps(value))


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Service:
    def __init__(self, memory, admin):
        self.memory, self.admin = memory, int(admin)
        self.started, self.failures = time.time(), 0
        self.user_locks, self.locks_lock = {}, threading.Lock()
        memory.run("INSERT OR IGNORE INTO users (chat, status, name, since) VALUES (?, 'active', 'you', ?)", self.admin, int(time.time()))

    # ------------------------------------------------------------ sending jobs
    def lock_of(self, chat):
        """Both threads can have something for the same person. One at a time, or a job could be sent twice."""
        with self.locks_lock:
            return self.user_locks.setdefault(chat, threading.Lock())

    def open_jobs(self):
        return self.memory.run("SELECT * FROM jobs WHERE listed > ? ORDER BY grade DESC, company COLLATE NOCASE, title", int(time.time() - OPEN_HOURS * 3600))

    def wanted(self, user, jobs):
        muted = {r["company"] for r in self.memory.run("SELECT company FROM muted WHERE chat = ?", user["chat"])}
        return [j for j in jobs if j["company"] not in muted and (j["grade"] == 2 or not user["stars"])]

    def deliver(self, chat, jobs):
        """Send one person the jobs they have not been told about. Jobs they do not want are marked as handled too, so that
        changing the settings later does not release a flood of old jobs."""
        with self.lock_of(chat):
            user = self.memory.run("SELECT * FROM users WHERE chat = ? AND status = 'active'", chat)
            if not user:
                return
            handled = {r["job"] for r in self.memory.run("SELECT job FROM handled WHERE chat = ?", chat)}
            new = [j for j in jobs if j["job"] not in handled]
            groups = {}  # two openings with the same title and place are one alert
            for j in self.wanted(user[0], new):
                groups.setdefault((j["company"], j["title"], j["place"]), []).append(j)
            sending = {j["job"] for same in groups.values() for j in same}
            self.mark(chat, [j for j in new if j["job"] not in sending])
            groups = list(groups.values())
            if len(groups) < LIST_FROM:
                for same in groups:
                    bot.telegram(bot.alert(same[0]["company"], as_job(same[0]), same[0]["grade"] == 2, same[0]["first"]) + "\n" + same[0]["summary"], chat)
                    self.mark(chat, same)
                return
            for start in range(0, len(groups), 10):  # each part is remembered as soon as Telegram accepted it
                part = groups[start:start + 10]
                head = [f"📋 <b>{len(groups)} student jobs you haven't seen yet</b>\n"] if start == 0 else []
                bot.telegram("\n".join(head + [job_line(same[0]) for same in part]), chat)
                self.mark(chat, [j for same in part for j in same])

    def mark(self, chat, jobs):
        with self.memory.together():
            for j in jobs:
                self.memory.run("INSERT OR IGNORE INTO handled VALUES (?, ?, ?)", chat, j["job"], today())

    def deliver_to_all(self, jobs):
        """One person's problem must not stop the others. Whatever was not accepted is tried again after the next scan."""
        def one(chat):
            try:
                self.deliver(chat, jobs)
            except bot.Gone:
                if chat != self.admin:
                    self.forget(chat)
            except Exception as error:
                print("not delivered:", type(error).__name__, error, flush=True)
        chats = [r["chat"] for r in self.memory.run("SELECT chat FROM users WHERE status = 'active' ORDER BY chat != ?", self.admin)]
        if jobs and chats:
            with cf.ThreadPoolExecutor(8) as pool:
                list(pool.map(one, chats))

    def forget(self, chat):
        with self.memory.together():
            for table in ("users", "muted", "handled"):
                self.memory.run(f"DELETE FROM {table} WHERE chat = ?", chat)

    def tell_admin(self, text, **more):
        try:
            bot.telegram(text, self.admin, **more)
            return True
        except Exception as error:
            print("admin not reached:", error, flush=True)
            return False

    # ------------------------------------------------------------ scanning
    def companies(self):
        found = {}
        with contextlib.suppress(FileNotFoundError), open(os.path.join(DATA, "found.json"), encoding="utf-8") as f:
            found = json.load(f)
        return bot.load_companies(found)

    def remember_jobs(self, company, key, jobs, fetch_details=True):
        """Store the jobs of one board that are worth an alert. Returns the ones never seen before."""
        now, new = int(time.time()), []
        with self.memory.together():
            recent = {same_job_key(r["company"], r["title"]): r["job"]
                      for r in self.memory.run("SELECT job, company, title FROM jobs WHERE listed > ?", now - 30 * 86400)}
            for j in jobs:
                id = bot.memory_id(key, j)
                if not (j["url"].startswith("https://") and bot.grade(j)):
                    continue
                if self.memory.run("UPDATE jobs SET listed = ? WHERE job = ? RETURNING job", now, id):
                    continue
                sk = same_job_key(company, j["title"])
                if sk in recent:
                    self.memory.run("UPDATE jobs SET listed = ? WHERE job = ?", now, recent[sk])
                    continue
                recent[sk] = id
                new.append((id, j))
        new = list(dict(new).items())
        if fetch_details and new:
            with cf.ThreadPoolExecutor(bot.PER_HOST) as pool:
                list(pool.map(details.complete, [j for _, j in new]))
        with self.memory.together():
            for id, j in new:
                day = lambda d: d and d.isoformat()
                self.memory.run("INSERT OR REPLACE INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", id, company, bot.grade(j), j["title"], j["url"],
                                j["where"], day(j["posted"]), day(j["updated"]), now, now, details.text_for(j.get("do", []), j.get("need", [])))
        return [id for id, _ in new]

    def scan(self):
        memory, now = self.memory, time.time()
        boards = {r["board"]: r for r in memory.run("SELECT * FROM boards")}
        def due(r):
            board = boards.get(bot.key_of(r))
            gap = 24 * 60 if board and closed(board) else bot.MIN_GAP_MINUTES.get(r["ats"], 0)
            return not board or now - board["tried"] >= gap * 60 - 30
        rows = [r for r in self.companies() if due(r)]
        bot._plans.clear()
        bot._plans.update(memory.get("workday", {}))
        errors = {}
        for r, jobs, error in bot.read_all(rows):
            key = bot.key_of(r)
            if error:
                errors[key] = error
                continue
            new = self.remember_jobs(r["name"], key, jobs)
            if key in boards and boards[key]["known"]:
                if new:  # at once, without waiting for the other boards
                    self.deliver_to_all([j for j in self.open_jobs() if j["job"] in set(new)])
                memory.run("UPDATE boards SET fails = 0, tried = ?, error = NULL WHERE board = ?", int(now), key)
            else:
                memory.run("INSERT OR REPLACE INTO boards VALUES (?, 1, 0, ?, NULL)", key, int(now))
        if rows and len(errors) == len(rows):  # nothing answered: our own connection is the problem, not the boards
            raise ConnectionError("no board answered")
        with memory.together():
            for key, error in errors.items():
                memory.run("""INSERT INTO boards VALUES (?, 0, 1, ?, ?)
                              ON CONFLICT (board) DO UPDATE SET fails = fails + 1, tried = excluded.tried, error = excluded.error""", key, int(now), error)
        memory.put("workday", dict(bot._plans))
        self.deliver_to_all(self.open_jobs())  # boards read for the first time, and everything that could not be delivered before
        old = int(now - 90 * 86400)
        with memory.together():
            memory.run("DELETE FROM jobs WHERE listed < ?", old)
            memory.run("DELETE FROM handled WHERE day < ? AND job NOT IN (SELECT job FROM jobs)", datetime.fromtimestamp(old, timezone.utc).strftime("%Y-%m-%d"))
            memory.run("DELETE FROM users WHERE status = 'waiting' AND since < ?", int(now - 14 * 86400))
        memory.put("last_scan", {"at": int(now), "seconds": round(time.time() - now), "read": len(rows) - len(errors), "of": len(rows)})
        print(f"read {len(rows) - len(errors)} of {len(rows)} boards in {time.time() - now:.0f}s", flush=True)

    def check_mail(self):
        """Read new job alert emails from the configured IMAP mailbox (LinkedIn, Workday, etc.) and deliver to everyone."""
        if not mail.configured():
            return
        try:
            found, new_state = mail.fetch_new(self.memory.get("mail_state"), mail.all_companies())
            new_ids = []
            for key, company, j in found:
                new_ids += self.remember_jobs(company, key, [j], fetch_details=False)
            self.memory.put("mail_state", new_state)
            self.memory.put("mail_status", {"ok": True, "at": int(time.time())})
            if new_ids:
                self.deliver_to_all([j for j in self.open_jobs() if j["job"] in set(new_ids)])
        except Exception as error:
            self.memory.put("mail_status", {"ok": False, "at": int(time.time()), "error": type(error).__name__})
            print("check_mail failed:", type(error).__name__, flush=True)

    def scan_forever(self):
        while True:
            started = time.time()
            for step in (self.scan, self.check_mail, self.watch_usage, self.watch_trial, self.daily_message, self.weekly_search):
                try:
                    step()
                    if step == self.scan:
                        self.failures = 0
                except Exception as error:
                    print(step.__name__, "failed:", type(error).__name__, error, flush=True)
                    if step == self.scan:
                        self.failures += 1
                        if self.failures == 6:  # half an hour
                            self.tell_admin(f"⚠️ The last 6 scans failed: {html.escape(type(error).__name__)}. I keep trying.")
            time.sleep(max(5, bot.SCAN_EVERY_MINUTES * 60 - (time.time() - started)))

    # ------------------------------------------------------------ messages from people
    def listen_forever(self):
        while True:
            try:
                updates = bot.api("getUpdates", wait=70, timeout=50, offset=self.memory.get("offset", 0), allowed_updates=["message", "callback_query"])
            except Exception as error:
                print("listening failed:", error, flush=True)
                time.sleep(30 if getattr(error, "code", 0) == 409 else 5)
                continue
            for update in updates:
                try:
                    self.answer(update)
                except bot.Gone:
                    pass
                except Exception as error:
                    print("not answered:", type(error).__name__, error, flush=True)
                self.memory.put("offset", update["update_id"] + 1)

    def answer(self, update):
        if "callback_query" in update:
            return self.pressed(update["callback_query"])
        message = update.get("message") or {}
        if (message.get("chat") or {}).get("type") != "private":
            return
        chat, text = message["chat"]["id"], (message.get("text") or "").strip()
        command, _, words = text.partition(" ")
        command = command.split("@")[0].lower()
        found = self.memory.run("SELECT * FROM users WHERE chat = ?", chat)
        user = found[0] if found else None
        if not user or user["status"] != "active":
            if command == "/stop" and user:
                if user["status"] == "waiting":
                    self.forget(chat)
                    bot.telegram("Your request and your details are deleted.", chat)
            elif command == "/start":
                self.join(chat, user, message.get("from") or {})
            return
        if command == "/start":
            bot.telegram(HELP + ADMIN_HELP * (chat == self.admin), chat)
            self.deliver(chat, self.open_jobs())
        elif command == "/jobs":
            jobs = list({(j["company"], j["title"], j["place"]): j for j in self.wanted(user, self.open_jobs())}.values())
            bot.long_message([f"📋 <b>{len(jobs)} student jobs open now</b>\n"] + [job_line(j) for j in jobs], chat)
        elif command == "/settings":
            bot.telegram(settings_text(user["stars"]), chat, buttons=settings_buttons(user["stars"]))
        elif command == "/mute":
            self.mute(chat, words.strip())
        elif command == "/muted":
            self.muted(chat)
        elif command == "/stop" and chat == self.admin:
            bot.telegram("You are the admin, so your alerts cannot be stopped here. To stop the whole bot, stop it on the server.", chat)
        elif command == "/stop":
            with self.lock_of(chat):  # not while a message to them is on its way
                self.forget(chat)
            bot.telegram("Stopped. You will not get any more alerts, and your details are deleted. To come back, send /start.", chat)
        elif command == "/users" and chat == self.admin:
            self.users()
        elif command == "/status" and chat == self.admin:
            bot.long_message(self.status(), chat)
        elif command.startswith("/") or message.get("date", 0) > self.started:  # no answers to old small talk after a restart
            bot.telegram(HELP + ADMIN_HELP * (chat == self.admin), chat)

    def join(self, chat, user, person):
        if user:
            if user["status"] == "waiting":
                bot.telegram("Your request is still waiting for an answer. I'll tell you when it's approved.", chat)
            return  # declined: no answer
        if self.memory.run("SELECT COUNT(*) FROM users WHERE status = 'waiting'")[0][0] >= MAX_WAITING:
            bot.telegram("Too many people are waiting at the moment. Please try again in a few days.", chat)
            return
        name = " ".join(filter(None, [person.get("first_name"), person.get("last_name")]))[:60] or "No name"
        name += f" (@{person['username']})" if person.get("username") else ""
        self.memory.run("INSERT INTO users (chat, status, name, since) VALUES (?, 'waiting', ?, ?)", chat, name, int(time.time()))
        if not self.tell_admin(f"👤 <b>{html.escape(name)}</b> wants to use the bot.", buttons=[[("✅ Approve", f"yes:{chat}"), ("❌ Decline", f"no:{chat}")]]):
            self.memory.run("DELETE FROM users WHERE chat = ? AND status = 'waiting'", chat)
            bot.telegram("Something went wrong. Please send /start again in a few minutes.", chat)
            return
        bot.telegram("👋 I send new student and intern tech jobs in Israel.\n\nThe owner of this bot has to approve you first. I'll write when that's done.\n\n"
                     "To do this I keep your Telegram name and number, your settings and which jobs I sent you. /stop deletes all of it.", chat)

    def pressed(self, query):
        chat, (action, _, value) = query["from"]["id"], (query.get("data") or "").partition(":")
        message = (query.get("message") or {}).get("message_id")
        reply, buttons = None, None
        active = self.memory.run("SELECT * FROM users WHERE chat = ? AND status = 'active'", chat)
        if action in ("yes", "no", "remove") and chat == self.admin and value.lstrip("-").isdigit():
            reply = self.decide(action, int(value))
            if action != "yes" and self.memory.run("SELECT 1 FROM users WHERE chat = ? AND status = 'declined'", int(value)):
                buttons = [[("Approve after all", f"yes:{value}")]]
        elif action == "stars" and active:
            stars = int(value == "1")
            self.memory.run("UPDATE users SET stars = ? WHERE chat = ?", stars, chat)
            reply, buttons = settings_text(stars), settings_buttons(stars)
        elif action in ("mute", "unmute") and active:
            name = {short(n): n for n in self.names()}.get(value)
            if name and action == "mute":
                self.memory.run("INSERT OR IGNORE INTO muted VALUES (?, ?)", chat, name)
            elif name:
                self.memory.run("DELETE FROM muted WHERE chat = ? AND company = ?", chat, name)
            reply = f"{'🔕 Muted' if action == 'mute' else '🔔 Alerts are on again for'} <b>{html.escape(name)}</b>." if name else "I don't know this company any more."
        with contextlib.suppress(bot.TelegramError):  # only stops the small clock on the button
            bot.api("answerCallbackQuery", callback_query_id=query["id"])
        if reply and message:
            with contextlib.suppress(bot.TelegramError):  # pressing the same button twice changes nothing, and Telegram calls that an error
                bot.api("editMessageText", chat_id=chat, message_id=message, text=reply, parse_mode="HTML", **({"reply_markup": bot.keyboard(buttons)} if buttons else {}))
        if action == "yes" and reply and self.memory.run("SELECT 1 FROM users WHERE chat = ? AND status = 'active'", int(value)):
            self.welcome(int(value))

    def decide(self, action, chat):
        found = self.memory.run("SELECT * FROM users WHERE chat = ?", chat)
        if not found or chat == self.admin:
            return "This person is not on the list any more."
        name = html.escape(found[0]["name"] or "This person")
        if action == "yes":
            self.memory.run("UPDATE users SET status = 'active' WHERE chat = ?", chat)
            return f"✅ <b>{name}</b> now gets alerts."
        with self.lock_of(chat):
            self.forget(chat)
            self.memory.run("INSERT INTO users (chat, status, since) VALUES (?, 'declined', ?)", chat, int(time.time()))  # only the number, to know them again
        return f"❌ <b>{name}</b> {'was declined' if action == 'no' else 'was removed'}."

    def welcome(self, chat):
        try:
            bot.telegram("✅ You're in!\n\n" + HELP, chat)
            self.deliver(chat, self.open_jobs())
        except bot.Gone:
            self.forget(chat)

    def names(self):
        return sorted({r["name"] for r in self.companies()} | {r["company"] for r in self.memory.run("SELECT company FROM muted")}
                      | {r["company"] for r in self.memory.run("SELECT DISTINCT company FROM jobs")}, key=str.lower)

    def mute(self, chat, words):
        if not words:
            bot.telegram("Write the company after the command, for example: /mute Elbit", chat)
            return
        names = self.names()
        same = [n for n in names if n.lower() == words.lower()]
        close = same or [n for n in names if words.lower() in n.lower()][:8]
        if not close:
            bot.telegram(f"I don't follow a company called {html.escape(words[:60])}.", chat)
            return
        bot.telegram("Which company should I mute?", chat, buttons=[[(n, f"mute:{short(n)}")] for n in close])

    def muted(self, chat):
        names = [r["company"] for r in self.memory.run("SELECT company FROM muted WHERE chat = ? ORDER BY company", chat)]
        if names:
            bot.telegram("🔕 Muted companies. Press one to get its alerts again.", chat, buttons=[[(n, f"unmute:{short(n)}")] for n in names[:90]])
        else:
            bot.telegram("You haven't muted any company. To mute one: /mute <i>company</i>", chat)

    def users(self):
        people = self.memory.run("SELECT * FROM users WHERE status IN ('active', 'waiting') AND chat != ? ORDER BY status DESC, name", self.admin)
        active = sum(u["status"] == "active" for u in people)
        bot.telegram(f"👥 You and {active} other {'person' if active == 1 else 'people'}. {len(people) - active} waiting.", self.admin)
        for u in people[:30]:
            choice = [("✅ Approve", f"yes:{u['chat']}"), ("❌ Decline", f"no:{u['chat']}")] if u["status"] == "waiting" else [("Remove", f"remove:{u['chat']}")]
            bot.telegram(html.escape(u["name"]), self.admin, silent=True, buttons=[choice])

    # ------------------------------------------------------------ messages about the bot itself
    def status(self):
        names = {bot.key_of(r): r["name"] for r in self.companies()}
        boards = [b for b in self.memory.run("SELECT * FROM boards") if b["board"] in names]
        broken = sorted((names[b["board"]] for b in boards if not closed(b) and (not b["known"] or b["fails"] >= 20)), key=str.lower)
        shut = sorted((names[b["board"]] for b in boards if closed(b)), key=str.lower)
        new = self.memory.run("SELECT COUNT(*) FROM jobs WHERE first > ?", int(time.time() - 86400))[0][0]
        people = self.memory.run("SELECT COUNT(*) FROM users WHERE status = 'active'")[0][0]
        last = self.memory.get("last_scan")
        lines = [f"✅ Bot is running: {len(names) - len(broken) - len(shut)} of {len(names)} boards working, {new} new jobs in the last 24 hours, {people} {'person' if people == 1 else 'people'}."]
        if last:
            lines.append(f"Last scan: {datetime.fromtimestamp(last['at'], bot.ISRAEL_TIME):%H:%M}, {last['seconds']} seconds.")
        if mail.configured():
            ms = self.memory.get("mail_status")
            if ms and ms.get("ok"):
                lines.append(f"📬 Mail alerts: active (checked {datetime.fromtimestamp(ms['at'], bot.ISRAEL_TIME):%H:%M}).")
            elif ms:
                lines.append(f"⚠️ Mail alerts: failed ({html.escape(ms.get('error', 'error'))}).")
            else:
                lines.append("📬 Mail alerts: configured, waiting for first check.")
        lines += usage_lines(self.memory.get("usage"))
        if broken:
            lines.append(f"⚠️ Not working ({len(broken)}): " + html.escape(", ".join(broken))[:3000])
        if shut:
            note = "covered via mail alerts" if mail.configured() else "use their own alerts"
            lines.append(f"🔒 Closed to bots ({len(shut)}), {note}: " + html.escape(", ".join(shut))[:3000])
        return lines

    def daily_message(self):
        local = datetime.now(bot.ISRAEL_TIME)
        if local.hour >= SUMMARY_HOUR and self.memory.get("summary") != local.strftime("%Y-%m-%d") and self.memory.get("last_scan"):
            bot.long_message(self.status(), self.admin, silent=True)
            self.memory.put("summary", local.strftime("%Y-%m-%d"))

    def watch_trial(self, now=None):
        """Google stops the server when the 90 free days end, unless the account is upgraded. The bot cannot see the real date,
        so it counts from its own first day, which is a little later."""
        now = now or time.time()
        began = self.memory.get("began")
        if not began:
            return self.memory.put("began", int(now))
        days = (now - began) / 86400
        for day in (85, 75):
            if days >= day and self.memory.get("trial", 0) < day and (self.memory.get("usage") or {}).get("machine"):
                if self.tell_admin("⏰ <b>Google Cloud's 90-day trial ends soon.</b> If you haven't yet, press \"Activate full account\" in Google Cloud, or Google stops the server and the bot with it. "
                                   "The server and its monthly allowance stay free. Set a budget alert at the same time, because your card can then be charged."):
                    self.memory.put("trial", day)
                return

    def watch_usage(self):
        usage = measure(self.memory.get("usage"))
        if not usage:
            return
        self.memory.put("usage", usage)  # the counters first: they matter even when a warning cannot be sent
        for name, text in usage_warnings(usage):
            if name not in usage["warned"] and self.tell_admin(text):
                usage["warned"].append(name)
                self.memory.put("usage", usage)

    def weekly_search(self):
        """Saturday night: look again for companies without a job board. A separate program, so that a scan never waits for it."""
        local = datetime.now(bot.ISRAEL_TIME)
        week = local.strftime("%G-%V")
        if local.weekday() != 5 or local.hour < 4 or self.memory.get("searched") == week:
            return
        self.memory.put("searched", week)
        threading.Thread(target=self.search, daemon=True).start()

    def search(self):
        try:
            work, found_file = os.path.join(DATA, "search.csv"), os.path.join(DATA, "found.json")
            found = {}
            with contextlib.suppress(FileNotFoundError), open(found_file, encoding="utf-8") as f:
                found = json.load(f)
            with open(bot.COMPANIES, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            missing = {r["name"] for r in rows if not r["ats"]}
            for r in rows:
                if r["name"] in found and r["name"] in missing:
                    r["ats"], r["board"] = found[r["name"]]
            with open(work, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, ["name", "ats", "board", "site"], lineterminator="\n", extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            subprocess.run([sys.executable, os.path.join(bot.HERE, "discover.py")], timeout=5 * 3600, check=True, stdout=subprocess.DEVNULL,
                           env={**{k: v for k, v in os.environ.items() if not k.startswith(("TELEGRAM_", "MAIL_"))}, "COMPANIES_FILE": work,
                                "NOT_FOUND_FILE": os.path.join(DATA, "not_found.txt"), "SEARCH_WORKERS": "8"})
            with open(work, encoding="utf-8", newline="") as f:
                after = {r["name"]: (r["ats"], r["board"]) for r in csv.DictReader(f) if r["name"] in missing and r["ats"]}
            with open(found_file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(after, f, ensure_ascii=False, indent=0)
            os.replace(found_file + ".tmp", found_file)
            new = sorted(set(after) - set(found))
            if new:
                self.tell_admin(f"🔎 The weekly search found job boards for {len(new)} more companies: " + html.escape(", ".join(new))[:3000], silent=True)
        except Exception as error:
            print("weekly search failed:", type(error).__name__, error, flush=True)


# ---------------------------------------------------------------- monthly usage
GB = 2 ** 30
TRAFFIC_LIMIT = float(os.environ.get("TRAFFIC_LIMIT_GB") or 200)  # free outgoing traffic per month (Google, "Standard" network)
CREDIT = float(os.environ.get("CREDIT_USD") or 10)                # the monthly credit that comes with Google AI Pro
ADDRESS_PER_HOUR, EXTRA_GB = 0.005, 0.085                         # prices in dollars, December 2026
FREE_MACHINE, FREE_REGIONS = "e2-micro", ("us-east1", "us-west1", "us-central1")
BILLING_TIME = timezone(timedelta(hours=-8))                      # Google's months begin and end in California


def sent_bytes():
    """Everything this machine sent since it was switched on, or None where that cannot be read (Windows)."""
    try:
        with open("/proc/net/dev") as f:
            lines = [line.partition(":") for line in f.readlines()[2:]]
        return sum(int(rest.split()[8]) for name, _, rest in lines if name.strip() != "lo")
    except (OSError, ValueError, IndexError):
        return None


def google_says(what):
    """Google's own description of this machine; empty when it runs somewhere else."""
    try:
        request = urllib.request.Request("http://169.254.169.254/computeMetadata/v1/instance/" + what, headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(request, timeout=2) as answer:
            return answer.read().decode().rsplit("/", 1)[-1]
    except OSError:
        return ""


def measure(usage, now=None):
    counter, now = sent_bytes(), now or datetime.now(BILLING_TIME)
    if counter is None:
        return None
    month = now.strftime("%Y-%m")
    fresh = {"month": month, "from": now.timestamp(), "sent": 0, "warned": [], "machine": google_says("machine-type"), "zone": google_says("zone")}
    if not usage:
        usage = {**fresh, "counter": counter}
    sent = counter - usage["counter"] if counter >= usage["counter"] else counter  # smaller: the machine was restarted
    if usage["month"] != month:
        usage = {**fresh, "counter": counter}
    disk = shutil.disk_usage(DATA)
    begin = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (begin + timedelta(days=32)).replace(day=1)
    return {**usage, "sent": usage["sent"] + sent, "counter": counter, "hours": (now - begin).total_seconds() / 3600,
            "measured": (now.timestamp() - usage["from"]) / 3600, "month_hours": (end - begin).total_seconds() / 3600, "disk": 1 - disk.free / disk.total}


def cost(sent, hours):
    return hours * ADDRESS_PER_HOUR + max(0, sent / GB - TRAFFIC_LIMIT) * EXTRA_GB


def usage_lines(usage):
    if not usage:
        return []
    return [f"This month: {usage['sent'] / GB:.1f} of {TRAFFIC_LIMIT:.0f} free GB sent, about ${cost(usage['sent'], usage['hours']):.2f} of ${CREDIT:.0f} credit used, disk {usage['disk']:.0%} full."]


def usage_warnings(usage):
    """(name, text) of everything that is close to a limit. Each name is sent once a month."""
    out, left = [], usage["month_hours"] - usage["hours"]
    sent_later = usage["sent"] * (1 + left / max(usage["measured"], 1))  # if the rest of the month goes on like this
    for what, now, later, limit, unit in (
            ("traffic", usage["sent"] / GB, sent_later / GB, TRAFFIC_LIMIT, "GB of free traffic"),
            ("credit", cost(usage["sent"], usage["hours"]), cost(sent_later, usage["month_hours"]), CREDIT, "dollars of credit (my estimate)")):
        numbers = f"{now:.1f} of {limit:.0f} {unit}"
        reached = max([p for p in (80, 95, 100) if now >= limit * p / 100], default=0)
        if reached == 100:
            out.append((f"{what} 100", f"🚨 <b>Monthly limit passed:</b> {numbers}. From now on this can cost money. Check Billing in Google Cloud."))
        elif reached:
            out.append((f"{what} {reached}", f"⚠️ <b>Close to the monthly limit:</b> {numbers} used ({now / limit:.0%})."))
        elif usage["measured"] >= ON_COURSE_DAYS * 24 and later >= limit:
            out.append((f"{what} course", f"⚠️ <b>On course to pass the monthly limit:</b> {numbers} used so far, about {later:.0f} by the end of the month."))
    if usage["disk"] >= 0.85:
        out.append(("disk", f"⚠️ The server's disk is {usage['disk']:.0%} full. When it is full, the bot stops working."))
    if usage["machine"] and (usage["machine"] != FREE_MACHINE or not usage["zone"].startswith(FREE_REGIONS)):
        out.append(("machine", f"⚠️ This server ({html.escape(usage['machine'])} in {html.escape(usage['zone'])}) is not the free kind, so it uses up credit or costs money. "
                               f"Free is {FREE_MACHINE} in {', '.join(FREE_REGIONS)}."))
    return out


# ---------------------------------------------------------------- small helpers
def same_job_key(company, title):
    """Normalized (company, title) so the same job from a career site, Workday email, and LinkedIn email is sent only once."""
    return mail.clean_company_key(company), re.sub(r"[^a-z0-9\u0590-\u05ff]+", "", (title or "").lower())


def closed(board):
    return (board["error"] or "").startswith("BotCheck")


def as_job(row):
    return {"title": row["title"], "url": row["url"], "where": row["place"], "posted": bot.when(row["posted"]), "updated": bot.when(row["updated"])}


def job_line(row):
    j = as_job(row)
    return f"{'⭐' if row['grade'] == 2 else '▫️'} <b>{html.escape(row['company'])}</b>: {bot.link(j)} · {bot.date_text(j, short=True)}"


def short(name):
    """Telegram allows only 64 bytes behind a button."""
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def settings_text(stars):
    return "You get <b>only ⭐ software, data, AI and security</b> jobs." if stars else "You get <b>all student jobs</b>: ⭐ software, data, AI and security, and 🔔 others that may fit."


def settings_buttons(stars):
    return [[(("• " if not stars else "") + "All student jobs", "stars:0")], [(("• " if stars else "") + "Only ⭐", "stars:1")]]


def take_over(memory, admin, path):
    """Import what the GitHub version sent to the admin, so that no job is sent again."""
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    with memory.together():
        for id, day in state["seen"].items():
            memory.run("INSERT OR IGNORE INTO handled VALUES (?, ?, ?)", int(admin), id, day)
        for key in state["boards"]:
            memory.run("INSERT OR IGNORE INTO boards (board, known) VALUES (?, 1)", key)
    memory.put("summary", state.get("summary"))
    print(f"took over {len(state['seen'])} jobs that were already sent, from {len(state['boards'])} boards")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    bot.load_env_file()
    admin = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not admin.lstrip("-").isdigit() or not os.environ.get("TELEGRAM_BOT_TOKEN"):
        raise SystemExit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not set (see README)")
    memory = Memory(os.path.join(DATA, "jobnik.db"))
    if len(sys.argv) == 3 and sys.argv[1] == "import":
        return take_over(memory, admin, sys.argv[2])
    if len(sys.argv) > 1:
        raise SystemExit(__doc__)
    service = Service(memory, admin)
    commands = [("jobs", "Student jobs open now"), ("settings", "All jobs or only ⭐"), ("mute", "No alerts from a company"), ("muted", "Muted companies"), ("stop", "Stop and delete my details")]
    with contextlib.suppress(bot.TelegramError):  # only the menu next to the text field
        bot.api("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
    threading.Thread(target=service.listen_forever, daemon=True).start()
    service.scan_forever()


if __name__ == "__main__":
    main()
