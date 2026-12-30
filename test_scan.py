"""python test_scan.py - runs whole scans with made-up boards and a made-up Telegram. Nothing is sent, no website is read."""
import contextlib
import io
import os
import re
import tempfile

import bot

sent, boards, broken = [], {}, set()
telegram_works = [True]
logs = io.StringIO()  # everything the scans print


def fake_telegram(text, silent=False, markup=True):
    if not telegram_works[0] or (telegram_works[0] == "once" and sent):
        raise RuntimeError("Telegram could not be reached")
    sent.append(text)


def fake_reader(board):
    if board in broken:
        raise ValueError("no job list")
    return [bot.job(t, t, f"https://example.com/{t}", "Haifa") for t in boards[board]]


def scan():
    """One scan. Returns the messages it sent, without the daily summary."""
    sent.clear()
    try:
        with contextlib.redirect_stdout(logs):
            bot.scan()
    except RuntimeError as error:
        print("  (expected)", error)
    return [m for m in sent if "Bot is running" not in m]


def main():
    folder = tempfile.mkdtemp()
    bot.STATE, bot.COMPANIES = os.path.join(folder, "state.json"), os.path.join(folder, "companies.csv")
    bot.telegram = fake_telegram
    bot.READERS["fake"] = fake_reader

    def companies(*names):
        with open(bot.COMPANIES, "w", encoding="utf-8") as f:
            f.write("name,ats,board,site\n" + "".join(f"{n},fake,{n},\n" for n in names))
    boards.update(A=["Software Student 1", "Accountant"], B=[f"Data Student {n}" for n in range(25)])

    companies("A")
    first = scan()
    assert len(first) == 1 and "Software Student 1" in first[0] and "Accountant" not in first[0], "first look: one list"
    assert scan() == [], "nothing new: nothing sent"

    boards["A"].append("Software Student 2")
    telegram_works[0] = False
    assert scan() == [], "Telegram is down"
    telegram_works[0] = True
    new = scan()
    assert len(new) == 1 and "Software Student 2" in new[0], "sent once Telegram is back"
    assert scan() == [], "and only once"

    boards["A"] += ["Python Intern", "Python Intern"]
    assert len(scan()) == 1, "the same title twice at once is one alert"
    boards["A"].pop()

    broken.add("A")
    assert scan() == [], "a broken board sends nothing"
    broken.clear()
    assert scan() == [], "a board that comes back does not repeat its jobs"

    boards["A"].remove("Software Student 1")
    scan()
    boards["A"].append("Software Student 1")
    assert scan() == [], "a job that disappears and returns is not repeated"

    boards["A"] += [f"C++ Student {n}" for n in range(3)]
    assert len(scan()) == 3 and scan() == [], "several new jobs at once: each one sent, each one remembered"

    companies("A", "B")  # 25 jobs need three messages; Telegram fails after the first one
    telegram_works[0] = "once"
    part = scan()
    telegram_works[0] = True
    rest = scan()
    text = "\n".join(part + rest)
    assert len(part) == 1 and all(text.count(f">Data Student {n}<") == 1 for n in range(25)), "a list cut off halfway continues"
    assert scan() == [], "and is not repeated"

    same = [{"ats": "comeet", "board": b} for b in ("cyera/17.008", "17.008:7182A9")]
    assert bot.key_of(same[0]) == bot.key_of(same[1]), "both address forms of a Comeet board are one board"
    with open(bot.STATE, encoding="utf-8") as f:
        public = logs.getvalue() + f.read()  # on GitHub everybody can read the logs and the saved state
    assert "sent 1" in public and '"seen"' in public and not re.search("student|intern|example\\.com", public, re.I), "no job titles in public"

    pages = {  # small copies of how these sites write their lists
        "links": '<a href="/jobs/1">C++ Student</a><p>Israel</p><a href="/jobs/2">Data Student</a><p>London</p>',
        "avature": "<rss><item><title><![CDATA[Software Student]]></title><description><![CDATA[Israel]]></description><link>https://x/7</link></item>"
                   "<item><title><![CDATA[QA Student]]></title><description><![CDATA[Germany]]></description><link>https://x/8</link></item></rss>",
        "taleo": "".join(f"'9','{t}','9','26{n}','{p}','false','','Full-time','Dec 29, 2026','Apply','Apply for this position ({t})',"
                         f"'Submission for the position: {t} - (Job Number: 26{n})'," for n, t, p in ((1, "R%26D Student (QA)", "IL-IL-Tel Aviv"), (2, "Student", "US-IL-Chicago"))),
        "weka": r'{\"id\":5191973007,\"title\":\"R\\u0026D Student\",\"offices\":[{\"id\":4027736007}],\"location\":\"Tel Aviv-Yafo, Israel\"}',
    }
    real = bot.download
    try:
        found = {}
        for kind, page in pages.items():
            bot.download = lambda *a, **k: page
            found[kind] = [(j["title"], bot.in_israel(j)) for j in bot.READERS[kind]("https://x/  /jobs/" if kind == "links" else "x")]
    finally:
        bot.download = real
    assert found == {"links": [("C++ Student", True), ("Data Student", False)], "avature": [("Software Student", True), ("QA Student", False)],
                     "taleo": [("R&D Student (QA)", True), ("Student", False)], "weka": [("R&D Student", True)]}, found
    print("all scans behave")


if __name__ == "__main__":
    main()
