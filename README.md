# Student job alerts, Israel

Reads the career pages of tech companies in Israel every 5 minutes and sends each new student or intern job to your
Telegram. Python standard library only, nothing to install. It never applies to anything.

| File | What it is |
|---|---|
| `companies.csv` | The companies. A row with an empty `ats` has no known job board yet and is skipped |
| `save_state.sh` | Used by the GitHub workflow to remember what was already sent |
| `bot.py` | Reads the boards, filters, sends |
| `discover.py` | Finds the job board of companies that have none yet |
| `test_bot.py` | Checks the filter |
| `test_scan.py` | Checks that nothing is sent twice, without sending anything |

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
python bot.py loop       # scans every 5 minutes until you stop it
```
The first scan sends one list of jobs that are already open. After that, only new ones.

## 3. Run it all day
Choose **one** of these. Running both sends everything twice.

**GitHub, free, works while your computer is off**
1. Create a **public** repository and push this folder, including the hidden `.github` folder:
   ```
   git init -b main && git add . && git commit -m "Job bot"
   git remote add origin https://github.com/<you>/<repo>.git && git push -u origin main
   ```
   Public matters: scans this frequent would use up a private repository's free minutes.
2. Settings > Secrets and variables > Actions: add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
3. Actions > **scan** > Run workflow > `test`, then again with `scan`. It then runs by itself.

GitHub does not promise exact times. A run can be late, sometimes by much more than 5 minutes. If the daily message stops
coming, open Actions: GitHub switches schedules off after 60 days without activity, and one click switches them on again.

**A computer that is always on, the fastest and most punctual**
Run `python bot.py loop` on an old laptop, a Raspberry Pi or a small cloud server.

## Changing things
- **Add a company:** add a line `Name,,,website.com` to `companies.csv` and run `python discover.py Name`.
- **Wrong or missing jobs:** edit the word lists at the top of `bot.py`, add the title to `test_bot.py`, run it.
- **Graduated?** Add `junior|graduate|entry[- ]level` to `STUDENT` in `bot.py`.

## What it does not cover
- **Meta**, **LinkedIn** and **Rapid7** forbid automated reading. **IAI, Rafael, Netflix, Yad2, Fiverr** and **AMD** could
  not be read. Use their own alerts.
- Companies in `not_found.txt` (created by `discover.py`) have no job feed that could be found.
- A student job whose title does not say so, on a board that does not label it either.

⭐ means software, data, AI or security. 🔔 means another student job that may fit.
A silent message each morning says the bot is alive and lists boards that stopped working.
