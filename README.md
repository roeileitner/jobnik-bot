# Student job alerts, Israel

Reads the career pages of tech companies in Israel every 5 minutes and sends each new student or intern job to your
Telegram. Python standard library only, nothing to install. It never applies to anything.

| File | What it is |
|---|---|
| `server.py` | The program that runs all day: scans, sends, answers people, warns about usage |
| `bot.py` | Reads the job boards and decides which jobs are worth an alert |
| `details.py` | Picks what you do and what they ask for out of a job's description, for the alert |
| `mail.py` | Optional: reads a dedicated IMAP mailbox for LinkedIn, Workday, and other job alert emails |
| `companies.csv` | The companies. A row with an empty `ats` has no known job board yet and is skipped |
| `discover.py` | Finds the job board of companies that have none yet. The server runs it every Saturday |
| `not_found.txt` | Companies without a job board that could be found |
| `install.sh` | Installs or updates the bot on a server |
| `test_bot.py` | Checks the filter |
| `test_scan.py` | Checks scans, people, settings and warnings, without sending anything |

## 1. Telegram (3 minutes)
1. In Telegram, message **@BotFather**, send `/newbot`, and keep the token it gives you.
2. Send any message to your new bot.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in your browser. Your chat ID is the number after `"chat":{"id":`.

Treat the token like a password. Never put it in a file you commit.

## 2. Try it on your computer
Create a file named `.env` in this folder (git ignores it):
```
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
```
Then run:
```
python bot.py test       # a message should arrive
python bot.py check      # shows which boards work; sends nothing
python discover.py       # finds boards for the remaining companies, about 10-20 minutes
python server.py         # scans every 5 minutes until you stop it
```
The first scan sends one list of jobs that are already open. After that, only new ones.

## 3. Run it all day
Any small Debian or Ubuntu server that is always on will do. Run the bot in **one place only**: two copies send everything twice.
```
curl -fsSLO https://raw.githubusercontent.com/roeileitner/jobnik-bot/main/install.sh
sudo bash install.sh
```
It asks for the token and your chat ID, sends a test message, and starts the bot. Run the same two lines again to update.

- Log: `sudo journalctl -u jobnik -f`
- Stop or start: `sudo systemctl stop jobnik`, `sudo systemctl start jobnik`
- `/var/lib/jobnik/jobnik.db` holds people's Telegram names and numbers. Never publish it.

**Free on Google Cloud:** an `e2-micro` server in `us-east1`, `us-west1` or `us-central1` with a standard disk of up to 30 GB.
Its internet address costs about $3.65 a month.

## 4. Other people
Anyone can send `/start` to the bot, but gets nothing until you press **Approve** in the message you receive.

| Command | What it does |
|---|---|
| `/jobs` | All student jobs open now |
| `/settings` | All student jobs, or only ⭐ |
| `/mute`, `/muted` | Stop or bring back the alerts of one company |
| `/stop` | No more alerts, and the person's details are deleted |
| `/users`, `/status` | Only for you: people, boards and usage |

## 5. Usage warnings
Two weeks and again a few days before Google's 90-day trial ends, you are reminded to activate the full account.

You get a message at 80%, 95% and 100% of the month's free traffic or credit, when the month is on course to pass a limit, when the
disk is nearly full, and when the server is not the free kind. Limits: `TRAFFIC_LIMIT_GB` (200) and `CREDIT_USD` (10) in
`/etc/jobnik.env`. The credit is an estimate for this bot only. Set a budget alert in Google Cloud for the real bill.

## Changing things
- **Add a company:** add a line `Name,,,website.com` to `companies.csv` and run `python discover.py Name`.
- **Wrong or missing jobs:** edit the word lists at the top of `bot.py`, add the title to `test_bot.py`, run it.
- **Graduated?** Add `junior|graduate|entry[- ]level` to `STUDENT` in `bot.py`.

## What it does not cover
- About 30 companies that list their jobs only on Workday, among them **Intel, KLA, Marvell, Broadcom, Samsung** and **Red Hat**: Workday
  shows programs a bot check. The daily message lists them. Use their own alerts, or forward them through a dedicated mailbox (below).
- **Meta**, **LinkedIn** and **Rapid7** forbid automated reading. **IAI, Rafael, Netflix, Yad2, Fiverr** and **AMD** could
  not be read. Use their own alerts, or the mailbox option below.
- Companies in `not_found.txt` (created by `discover.py`) have no job feed that could be found.
- A student job whose title does not say so, on a board that does not label it either.

## 6. Optional: email alerts for closed companies
To also forward alerts from **LinkedIn**, **Workday**, and other closed sites to everyone on the bot, subscribe a separate
free IMAP mailbox (for example, a dedicated Gmail with an App Password) to their job alert emails and add to `/etc/jobnik.env`
(or `.env` locally):
```
MAIL_HOST=imap.gmail.com
MAIL_USER=your-alerts-mailbox@gmail.com
MAIL_PASS=your-imap-or-app-password
```
`MAIL_HOST` defaults to `imap.gmail.com` (`MAIL_PORT=993`, `MAIL_FOLDER=INBOX`), so any standard IMAP provider works.
Then restart the service: `sudo systemctl restart jobnik`.

⭐ means software, data, AI or security. 🔔 means another student job that may fit.
A silent message each morning says the bot is alive and lists boards that stopped working.
