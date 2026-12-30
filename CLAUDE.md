# Student job bot: handoff notes

This project was written in a Claude chat on 24 Dec 2026. These notes carry over what matters from it.
They hold no personal details, because this repository is meant to be public. Keep it that way.

## Goal
Telegram alerts for **student and intern** tech jobs **in Israel**, as soon as they are published, from startups and big
companies. Software, data, AI and security jobs matter most. Many good roles close quickly, so speed matters. Alerts only: the bot must never apply to a job.

## Status (31 Dec 2026)
- Runs on GitHub Actions. All readers were checked against the live sites; 544 boards are read, and 504 of them listed jobs in Israel on that day.
- `companies.csv`: 1,150 companies, 544 different job boards. The rest are in `not_found.txt`.
- Compared by hand with the real career pages: Amazon, Google, Apple, Microsoft, NVIDIA, Intel, Texas Instruments, Mobileye,
  Cisco, Qualcomm, Altera.
- `python test_bot.py` checks the filter, `python test_scan.py` checks that nothing is sent twice. Run both after every change.

## What the live sites taught us
- **Microsoft** refuses quick requests (429) for a while. It is asked only for "student" and "intern", every 9 minutes.
- **Workday**: use its location filter, and its "Intern / Student" job type, which finds jobs whose title does not say so.
- **Oracle**: `location=Israel` works. Searching by word alone returns only the newest 100 worldwide.
- **SmartRecruiters**: `country=il` works. Many companies left old boards behind, so a board without a new job for over a
  year does not count. A company name that does not exist answers with an empty list, not with an error.
- **Comeet** on a company's own WordPress site: the uid and token are on the page of a single job.
- `links` is for companies that show plain links on their own page. It takes the title from the link text,
  and the place from the link or from the text right after it.
- **KLA** has a second Workday site (`/Israel`) with the same jobs as `/Search`. Only one is read, or each job would be sent twice.
- **Siemens** (Avature) is read through its RSS feed; a search with no results is a valid empty feed.
- A main site can refuse the bot while the company's separate careers site answers (Plus500). Look for that before giving up.
- Name clashes seen: `iai` (UK government), `national` (a Canadian agency), `eon`, `fiverr`, `hibob`, `quantum`.
- Not readable: **IAI, Rafael** (bot protection), **Netflix, Yad2, Fiverr** (refused), **AMD** (no answer),
  **Meta** and **Rapid7** (their rules forbid it). Leave them alone.

## Decisions already made
- **No job titles in public.** The logs and the `state` branch can be read by anyone, so nothing prints a title there, and sent
  jobs are remembered as codes (`memory_id`). Changing how that code is made would send every open job again.
- **Written from scratch, standard library only.** The owner did not want to run a stranger's code. Do not add packages or
  copy code from other job bots. Many board addresses in `companies.csv` came from the public repositories
  `doric2000/job-radar` and `edenbager/il-student-jobs`, used as data only.
- **LinkedIn is left out**: it forbids automated reading. **MisroTech** is left out as a job source: its terms forbid
  systematic collection. Only its company names were used. Do not work around blocks or logins.
- A board found by `discover.py` counts only if it lists a job in Israel, because foreign companies can share a name
  (the board called `oligo` belongs to a spacecraft company, not Oligo Security).
- "IL" alone never counts as Israel in text: it is also Illinois.
- A job is marked as seen only after Telegram accepted the message.
- The first look at a company sends its open jobs as one list, not as separate alerts.

## When changing things
- Wrong or missing job: add its title to `CASES` in `test_bot.py` first, then change the word lists.
- Keep requests modest (`PER_HOST`, `MIN_GAP_MINUTES`).
- `save_state` must change the state in place: `scan` keeps using the same dictionaries.
- Run the bot in one place only, on a computer or on GitHub Actions. Running both sends everything twice.
- Scheduled GitHub runs can be late. An always-on computer running `loop` is more punctual.
