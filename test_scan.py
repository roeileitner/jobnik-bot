"""python test_scan.py - runs the whole service with made-up boards, people and a made-up Telegram. Nothing is sent, no website is read."""
import contextlib
import html
import io
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime

import bot
import details
import mail
import server

ADMIN, DANA, OMER = 1, 2, 3
shut, asked = set(), []
sent, boards, broken, blocked = [], {}, set(), set()
telegram_works = [True]
logs = io.StringIO()  # everything the service prints
service = None


def fake_telegram(text, chat=None, silent=False, buttons=None):
    if chat in blocked:
        raise bot.Gone(403, "bot was blocked by the user")
    if not telegram_works[0] or (telegram_works[0] == "once" and sent):
        raise bot.TelegramError(0, "no connection")
    sent.append((chat, text, buttons))


def fake_reader(board):
    asked.append(board)
    if board in shut:
        raise bot.BotCheck("the site only lets humans in")
    if board in broken:
        raise ValueError("no job list")
    about = "<h3>Requirements</h3><li>Student in second year</li>"
    return [bot.job(t, t, f"https://example.com/{t}", "Haifa", posted="2026-12-10", about=about) for t in boards[board]]


def collected(chat):
    return [text for to, text, _ in sent if to == chat]


def scan(chat=ADMIN):
    """One scan. Returns what this person got."""
    sent.clear()
    with contextlib.redirect_stdout(logs):
        service.scan()
    return collected(chat)


def write(chat, text, name="Dana"):
    """Somebody writes to the bot. Returns the answers they got."""
    sent.clear()
    service.answer({"message": {"chat": {"id": chat, "type": "private"}, "from": {"first_name": name}, "text": text, "date": time.time() + 1}})
    return collected(chat)


def press(chat, data):
    """Somebody presses a button. Returns the answers they got; edits holds the changed messages."""
    sent.clear()
    edits.clear()
    service.pressed({"id": "9", "from": {"id": chat}, "data": data, "message": {"message_id": 7}})
    return collected(chat)


edits = []


def fake_api(method, **values):
    if method == "editMessageText":
        edits.append(values["text"])


def start(folder):
    global service
    service = server.Service(server.Memory(os.path.join(folder, "jobnik.db")), ADMIN)


def companies(*names):
    with open(bot.COMPANIES, "w", encoding="utf-8") as f:
        f.write("name,ats,board,site\n" + "".join(f"{n},fake,{n},\n" for n in names))


def test_scans(folder):
    boards.update(A=["Software Student 1", "Accountant"], B=[f"Data Student {n}" for n in range(25)])
    companies("A")
    first = scan()
    assert len(first) == 1 and "Software Student 1" in first[0] and "Accountant" not in first[0]
    assert scan() == [], "nothing new: nothing sent"

    boards["A"].append("Software Student 2")
    telegram_works[0] = False
    assert scan() == [], "Telegram is down"
    telegram_works[0] = True
    new = scan()
    assert len(new) == 1 and "Software Student 2" in new[0] and "• Student in second year" in new[0], "sent once Telegram is back"
    assert scan() == [], "and only once"

    boards["A"] += ["Python Intern", "Python Intern"]
    assert len(scan()) == 1, "the same title twice at once is one alert"
    boards["A"].pop()
    broken.add("A")
    companies("A", "B")
    boards["B"], many = ["Data Student 99"], boards["B"]
    scan()
    broken.clear()
    assert scan() == [], "a board that comes back does not repeat its jobs"
    boards["A"].remove("Software Student 1")
    scan()
    boards["A"].append("Software Student 1")
    assert scan() == [], "a job that disappears and returns is not repeated"
    boards["A"] += [f"C++ Student {n}" for n in range(3)]
    assert len(scan()) == 3 and scan() == [], "several new jobs at once: each one sent, each one remembered"

    boards["B"] += many  # 25 jobs need three messages; Telegram fails after the first one
    telegram_works[0] = "once"
    part = scan()
    telegram_works[0] = True
    start(folder)  # and then the server is restarted
    text = "\n".join(part + scan())
    assert len(part) == 1 and all(text.count(f">Data Student {n}<") == 1 for n in range(25)), "a list cut off halfway continues"
    assert scan() == [], "and is not repeated"

    broken.update("AB")
    try:
        scan()
        raise AssertionError("no board answered: that is our connection")
    except ConnectionError:
        assert service.memory.run("SELECT MAX(fails) FROM boards")[0][0] == 0, "and the boards are not blamed"
    broken.clear()


def test_people():
    everything = len(service.open_jobs())
    for text in ("/jobs", "/users", "/status", "/mute A", "hello", "/settings"):
        assert write(DANA, text) == [] and not sent, "strangers get nothing"
    assert "approve you first" in write(DANA, "/start")[0]
    assert "Dana" in collected(ADMIN)[0] and [t for to, t, b in sent if b][0], "the admin is asked"
    assert "still waiting" in write(DANA, "/start")[0] and not collected(ADMIN), "and asked once"
    press(DANA, f"yes:{DANA}")
    assert not sent and not edits, "nobody can approve themselves"
    boards["A"].append("Embedded Student")
    assert len(scan()) == 1 and not collected(DANA), "no alerts before the approval"

    welcome = "\n".join(press(ADMIN, f"yes:{DANA}"))
    assert "Dana" in edits[0] and not welcome
    got = "\n".join(collected(DANA))
    assert "You're in" in got and got.count("<a href") == everything + 1, "a new person gets every open job"
    press(ADMIN, f"yes:{DANA}")
    assert "<a href" not in "\n".join(collected(DANA)), "but only once"
    for data in (f"no:{ADMIN}", f"remove:{ADMIN}"):
        press(ADMIN, data)
    assert service.memory.run("SELECT status FROM users WHERE chat = ?", ADMIN)[0][0] == "active", "the admin cannot remove themselves"
    press(DANA, f"remove:{ADMIN}")
    assert not edits and write(DANA, "/users") == write(DANA, "hello") and "Only for you" not in write(DANA, "/start")[0], "no admin rights for others"

    boards["A"].append("Firmware Student")
    assert len(scan()) == 1 and len(collected(DANA)) == 1, "everybody gets a new job"
    assert scan() == [] and not collected(DANA)

    press(DANA, "stars:1")
    title = "Engineering Student"  # not clearly software
    boards["A"].append(title)
    assert bot.grade(bot.job(1, title, "", "Haifa")) == 1
    assert len(scan()) == 1 and not collected(DANA), "only stars for Dana, everything for the admin"
    press(DANA, "stars:0")
    assert scan() == [] and not collected(DANA), "a changed setting does not send old jobs"
    assert title in write(DANA, "/jobs")[0], "but the list has them"

    choice = "Which company" in write(DANA, "/mute b")[0] and sent[0][2][0][0][1]
    press(DANA, choice)
    boards["B"].append("Backend Student")
    assert len(scan()) == 1 and not collected(DANA), "muted for Dana only"
    assert "Data Student" not in write(DANA, "/jobs")[0]
    assert "Muted companies" in write(DANA, "/muted")[0]
    press(DANA, sent[0][2][0][0][1])
    assert "Data Student" in write(DANA, "/jobs")[0]
    assert "don't follow" in write(DANA, "/mute <b>nobody")[0] and "<b>nobody" not in sent[0][1], "what people write is not used as formatting"

    boards["A"].append("Kernel Student")
    blocked.add(DANA)
    assert len(scan()) == 1, "somebody who blocked the bot does not stop the others"
    blocked.clear()
    for table in ("users", "muted", "handled"):
        assert not service.memory.run(f"SELECT 1 FROM {table} WHERE chat = ?", DANA), "and is forgotten"

    write(OMER, "/start", "Omer <b>")
    assert "Omer &lt;b&gt;" in collected(ADMIN)[0]
    write(OMER, "/stop")
    press(ADMIN, f"yes:{OMER}")
    assert not collected(OMER) and "not on the list" in edits[0], "approving somebody who left does nothing"
    write(OMER, "/start", "Omer")
    press(ADMIN, f"no:{OMER}")
    assert write(OMER, "/start", "Omer") == [] and not sent, "declined: no answer, and the admin is not asked again"
    press(ADMIN, f"yes:{OMER}")
    assert collected(OMER), "a decline can be taken back"
    assert "deleted" in write(OMER, "/stop")[0] and not service.memory.run("SELECT 1 FROM users WHERE chat = ?", OMER)

    telegram_works[0] = False
    with contextlib.suppress(bot.TelegramError), contextlib.redirect_stdout(logs):
        write(OMER, "/start", "Omer")
    telegram_works[0] = True
    assert "approve you first" in write(OMER, "/start", "Omer")[0], "a request that never reached the admin is not lost"
    for n in range(100, 100 + server.MAX_WAITING):
        write(n, "/start", "Flood")
    assert "Too many" in write(999, "/start")[0] and not collected(ADMIN)
    assert "Omer" not in logs.getvalue() and not re.search("student|intern|example\\.com", logs.getvalue(), re.I), "no names or jobs in the log"


def test_closed():
    """A site that asks for a human is left alone for a day, and is listed apart."""
    start(tempfile.mkdtemp())
    companies("A", "B")
    shut.add("B")
    scan()
    asked.clear()
    scan()
    assert asked == ["A"], "not asked again"
    assert any("Closed to bots (1)" in line and line.endswith(": B") for line in service.status()) and not any("Not working" in line for line in service.status())
    service.memory.run("UPDATE boards SET tried = tried - 86400 WHERE board = 'fake|B'")
    shut.clear()
    assert "Data Student 99" in "\n".join(scan()), "but tomorrow, in case it opened"

    class Page(io.BytesIO):
        headers = {"Cf-Mitigated": "challenge"}
    real, calls = urllib.request.urlopen, []

    def urlopen(request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url, 429, "", Page.headers, Page())
    urllib.request.urlopen = urlopen
    try:
        bot.download("https://example.com/x")
        raise AssertionError("no error")
    except bot.BotCheck:
        assert len(calls) == 1, "and no second try"
    finally:
        urllib.request.urlopen = real


def test_import():
    folder = tempfile.mkdtemp()
    memory = server.Memory(os.path.join(folder, "jobnik.db"))
    old = [bot.job(t, t, "") for t in boards["A"] if "Student" in t][:-1]
    with open(os.path.join(folder, "state.json"), "w") as f:
        json.dump({"seen": {bot.memory_id("fake|A", j): server.today() for j in old}, "boards": {"fake|A": {}}, "summary": "2026-12-31"}, f)
    with contextlib.redirect_stdout(logs):
        server.take_over(memory, "1", os.path.join(folder, "state.json"))
    companies("A")
    start(folder)
    got = scan()
    text = "\n".join(got)
    assert "Kernel Student" in text and not any(f">{j['title']}<" in text for j in old), "only what GitHub had not sent"


def test_trial():
    start(tempfile.mkdtemp())
    now, day = time.time(), 86400
    service.watch_trial(now)
    service.memory.put("usage", {"machine": "e2-micro"})
    counts = []
    for n in (74, 75, 76, 85, 86, 200):
        sent.clear()
        service.watch_trial(now + n * day + 60)
        counts.append(len(sent))
    assert counts == [0, 1, 0, 1, 0, 0], "a reminder two weeks and a few days before the trial ends"


def test_details():
    """Small copies of how job descriptions are written."""
    page = """<nav>Home</nav><h1>Software Student</h1><p>Acme is a world leader in rockets.</p><h3>What you'll do</h3><ul><li>Develop tools in Python &amp; C++</li>
      <li>We are a great team</li><li>Write tests</li></ul><h3>Basic Qualifications</h3><ul><li>Highly motivated team player</li><li>B.Sc. student, 3 semesters left</li><li>Knowledge of Java</li></ul>
      <h3>Nice to have</h3><li>Knowledge of Rust</li><li>Two days a week (mandatory)</li><h3>Benefits</h3><li>Experience free lunch</li><script>var requirements = 1</script>"""
    want = (["Develop tools in Python & C++"], ["B.Sc. student, 3 semesters left", "Knowledge of Java", "Two days a week (mandatory)"])
    assert details.pick(details.description(page)) == want, details.pick(details.description(page))
    hebrew = "<div>תיאור התפקיד:</div><div>פיתוח כלים לצוות התוכנה</div><div>דרישות:</div><div>סטודנט.ית למדעי המחשב</div>"
    assert details.pick(html.escape(hebrew)) == (["פיתוח כלים לצוות התוכנה"], ["סטודנט.ית למדעי המחשב"]), "Hebrew, and escaped twice as Elbit does"
    text = "<p><b>Responsibilities</b></p><ul><li>Develop drivers for chips</li></ul><p>Requirements:</p><ul><li>Student in second year</li></ul>"
    feeds = {"workday": {"jobPostingInfo": {"startDate": "2026-12-10", "jobDescription": text}}, "greenhouse": {"content": html.escape(text)},
             "oracle": {"items": [{"ExternalDescriptionStr": "<p>Develop drivers for chips</p>", "ExternalQualificationsStr": "<li>Student in second year</li>", "CorporateDescriptionStr": "x" * 50}]},
             "smartrecruiters": {"jobAd": {"sections": {"a": {"title": "Job Description", "text": "Develop drivers for chips"}, "b": {"title": "Qualifications", "text": "Student in second year"}}}},
             "comeet": {"details": [{"name": "Responsibilities", "value": "<p>Develop drivers for chips</p>"}, {"name": "Requirements", "value": "<li>Student in second year</li>"}]}}
    feeds["oracle"]["items"][0]["ExternalDescriptionStr"] += " " * 20
    feeds["oracle"]["items"][0]["ExternalQualificationsStr"] += " " * 20
    real = bot.download
    try:
        for name, feed in feeds.items():
            bot.download = lambda url: json.dumps(feed)
            j = details.complete(bot.job(1, "x", "https://x", details="https://y"))
            assert (j["do"], j["need"]) == (["Develop drivers for chips"], ["Student in second year"]), (name, j)
            assert name != "workday" or bot.date_text(j) == "Opened 10 Dec 2026", "the date comes with the same request"
        bot.download = lambda url: 1 / 0
        j = details.complete(bot.job(1, "x", "https://x"))
        assert not j["do"] and not j["need"] and bot.date_text(j) == "Opening date not given", "a broken page does not stop the alert"
        for bad in ("", "{", "{}", "<p>nothing</p>", "[1]"):
            bot.download = lambda url: bad
            with contextlib.redirect_stdout(logs):
                assert details.complete(bot.job(1, "x", "https://x"))["need"] == []
    finally:
        bot.download = real
    long = details.pick("<h3>Requirements</h3><li>" + "Student who knows many different programming languages " * 9 + "</li>")[1][0]
    assert len(long) <= details.LONGEST and long.endswith("…")
    longest = details.text_for(["<" * details.LONGEST] * details.MOST_DO, ["&" * details.LONGEST] * details.MOST_NEED)
    assert len(html.unescape(longest)) < 1200 and "<<" not in longest, "always fits in one message, and is never read as formatting"


def test_usage():
    day = lambda d, h=0: datetime(2027, 1, d, h, tzinfo=server.BILLING_TIME)
    counter = [0]
    server.sent_bytes = lambda: counter[0]
    server.google_says = lambda what: {"machine-type": "e2-micro", "zone": "us-east1-b"}[what]
    warned = lambda usage: [name for name, _ in server.usage_warnings({**usage, "disk": 0.1})]
    usage = server.measure(None, day(1))
    counter[0] = 5 * server.GB
    usage = server.measure(usage, day(20))
    assert usage["sent"] == 5 * server.GB and warned(usage) == [], "normal use: silence"
    counter[0] = server.GB  # restarted: the counter begins again
    usage = server.measure(usage, day(21))
    assert usage["sent"] == 6 * server.GB
    assert warned({**usage, "sent": 170 * server.GB}) == ["traffic 80"] and warned({**usage, "sent": 201 * server.GB}) == ["traffic 100", "credit course"]
    assert warned({**usage, "sent": 150 * server.GB}) == ["traffic course"], "150 GB after 20 days is too fast"
    assert warned({**usage, "machine": "e2-medium"}) == ["machine"] and warned({**usage, "zone": "me-west1-a"}) == ["machine"]
    assert "credit 100" in warned({**usage, "sent": 400 * server.GB})
    assert [n for n, _ in server.usage_warnings({**usage, "disk": 0.9})] == ["disk"]
    assert abs(server.cost(0, 730) - 3.65) < 0.01
    february = server.measure({**usage, "warned": ["traffic 80"]}, datetime(2027, 2, 1, 0, 5, tzinfo=server.BILLING_TIME))
    assert february["sent"] == 0 and february["warned"] == [], "a new month starts from zero"

    sent.clear()
    real, server.measure = server.measure, lambda usage: usage
    try:
        service.memory.put("usage", {**usage, "sent": 170 * server.GB, "disk": 0.1})
        telegram_works[0] = False
        with contextlib.redirect_stdout(logs):
            service.watch_usage()
        telegram_works[0] = True
        service.watch_usage()
        service.watch_usage()
        assert len(sent) == 1 and "Close to the monthly limit" in sent[0][1], "a warning is sent once, and not lost when Telegram is down"
        assert "GB sent" in "\n".join(service.status())
    finally:
        server.measure = real


def test_workday():
    """Workday: the whole list now and then, in between only the newest jobs. A pretend server counts the requests."""
    postings, asked, board = [], [0], "x.wd1.myworkdayjobs.com/x/y"

    def add(title, number, posted):
        postings.insert(0, {"title": title, "externalPath": f"/job/Haifa/{number}", "locationsText": "Haifa, Israel", "postedOn": posted})

    def server(url, body=None, headers=None):
        asked[0] += 1
        if not body["appliedFacets"]:
            return {"total": 900, "jobPostings": [], "facets": [{"facetParameter": "locationCountry", "values": [{"id": "IL", "descriptor": "Israel"}]}]}
        start = body["offset"]
        return {"total": 0 if start else len(postings), "jobPostings": postings[start:start + 20]}

    def read():
        asked[0] = 0
        return len(bot.workday(board)), asked[0]
    for n in range(75):
        add(f"Engineer {n}", f"E{n}", "Posted 9 Days Ago")
    real, bot.get_json = bot.get_json, server
    try:
        assert read() == (75, 5) and read() == (20, 1), "everything first, then only the top"
        add("C++ Student", "S1", "Posted Today")
        assert any(bot.grade(j) for j in bot.workday(board)), "a new job is at the top"
        for n in range(30):
            add(f"New {n}", f"N{n}", "Posted Today")
        assert read() == (40, 2), "many new jobs on one day: goes on until older ones"
        bot._plans[board]["until"] = 0
        assert read() == (106, 7), "everything again after some hours"
    finally:
        bot.get_json = real
        bot._plans.clear()


def test_readers():
    same = [{"ats": "comeet", "board": b} for b in ("cyera/17.008", "17.008:7182A9")]
    assert bot.key_of(same[0]) == bot.key_of(same[1]), "both address forms of a Comeet board are one board"
    day = bot.when("2026-12-10")
    assert bot.date_text(bot.job(1, "x", "", posted="2026-12-10")) == "Opened 10 Dec 2026"
    assert [bot.afternoon(f"2026-12-10T{h}:30:00")[11:13] for h in ("00", "01", "05", "06", "12")] == ["00", "13", "17", "06", "12"]
    exact = bot.job(1, "x", "", posted="2026-12-10T08:05:00Z")
    assert bot.date_text(exact) == "Opened 10 Dec 2026, 10:05", "the time, in Israel"
    assert "First seen" not in bot.alert("A", exact, True, time.time()) and "First seen" in bot.alert("A", bot.job(1, "x", "", posted="2026-12-10"), True, time.time())
    assert bot.date_text(bot.job(1, "x", "", updated="2020-12-10"), short=True) == "updated 10 Dec 2020", "an update is not called a posting date"
    pages = {  # small copies of how these sites write their lists
        "links": '<a href="/jobs/1">C++ Student</a><p>Israel</p><a href="/jobs/2">Data Student</a><p>London</p>',
        "avature": "<rss><item><title><![CDATA[Software Student]]></title><description><![CDATA[Israel]]></description><link>https://x/7</link></item>"
                   "<item><title><![CDATA[QA Student]]></title><description><![CDATA[Germany]]></description><link>https://x/8</link></item></rss>",
        "taleo": "".join(f"'9','{t}','9','26{n}','{p}','false','','Full-time','Dec 29, 2026','Apply','Apply for this position ({t})',"
                         f"'Submission for the position: {t} - (Job Number: 26{n})'," for n, t, p in ((1, "R%26D Student (QA)", "IL-IL-Tel Aviv"), (2, "Student", "US-IL-Chicago"))),
        "phenom": 'x phApp.ddo = {"eagerLoadRefineSearch":{"totalHits":2,"data":{"jobs":[{"jobId":"1","title":"C++ Intern","jobSeqNo":"S1","location":"Office","country":"Israel"},'
                  '{"jobId":"2","title":"QA Intern","jobSeqNo":"S2","location":"Pune","country":"India"}]}}}; more',
        "feed": "<job><title><![CDATA[R&D Student]]></title><date><![CDATA[Tue, 29 Dec 2026 08:00:00 GMT]]></date><url><![CDATA[https://x/1]]></url><city><![CDATA[Lod]]></city>"
                "<country><![CDATA[Israel]]></country></job><job><title>Student</title><country>Italy</country></job>",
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
                     "taleo": [("R&D Student (QA)", True), ("Student", False)], "weka": [("R&D Student", True)],
                     "phenom": [("C++ Intern", True), ("QA Intern", False)], "feed": [("R&D Student", True)]}, found


def test_telegram():
    """The real sending code, with made-up answers from Telegram."""
    answers, asked, waits = [], [], []

    def urlopen(request, timeout):
        asked.append(json.loads(request.data))
        code, text = answers.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(request.full_url, code, "", {}, io.BytesIO(text.encode()))
        return io.BytesIO(b'{"ok": true, "result": {}}')

    def result(*planned):
        answers[:], asked[:] = planned, []
        try:
            bot.telegram('⭐ <b>A &amp; B</b> <a href="https://x/1">Job</a>', 5, buttons=[[("Yes", "yes:5")]])
            return "sent"
        except bot.TelegramError as error:
            assert "SECRET" not in str(error) + repr(error), "the token never appears in an error"
            return type(error).__name__
    real, os.environ["TELEGRAM_BOT_TOKEN"] = (urllib.request.urlopen, time.sleep), "SECRET"
    urllib.request.urlopen, time.sleep = urlopen, waits.append
    try:
        assert result((200, "")) == "sent" and asked[0]["chat_id"] == 5 and asked[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "yes:5"
        assert result((429, '{"parameters": {"retry_after": 7}}'), (200, "")) == "sent" and 8 in waits, "waits as long as Telegram asks"
        assert result((400, "can't parse entities"), (200, "")) == "sent" and asked[1]["text"] == "⭐ A & B https://x/1 Job"
        assert result((403, "bot was blocked by the user")) == "Gone" and result((400, "Bad Request: chat not found")) == "Gone"
        assert result((401, "Unauthorized")) == "TelegramError" and len(asked) == 1, "a wrong token is not tried again"
        assert result(*[(502, "")] * 4) == "TelegramError" and len(asked) == 4
    finally:
        urllib.request.urlopen, time.sleep = real
        del os.environ["TELEGRAM_BOT_TOKEN"]


def test_mail():
    """LinkedIn, Workday, and generic job alert emails: parsing, dedup, filtering, mute, and delivery to everyone."""
    sample_rows = [
        {"name": "Intel", "ats": "workday", "board": "intel.wd1.myworkdayjobs.com/intel/External", "site": "intel.com"},
        {"name": "KLA", "ats": "workday", "board": "kla.wd1.myworkdayjobs.com/kla/Search", "site": "kla.com"},
        {"name": "Marvell", "ats": "workday", "board": "marvell.wd1.myworkdayjobs.com/marvell/MarvellCareers", "site": "marvell.com"},
        {"name": "Samsung Israel", "ats": "workday", "board": "sec.wd3.myworkdayjobs.com/sec/Samsung_Careers", "site": ""},
        {"name": "Meta", "ats": "", "board": "", "site": "meta.com"},
    ]

    # 1. LinkedIn HTML email (separate links, multi-line card, slug URL, currentJobId URL, plus foreign & non-student)
    li_email = (
        b"From: LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>\r\n"
        b"Subject: \"software student\": Intel and more\r\n"
        b"Date: Thu, 31 Dec 2026 14:00:00 +0000\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n"
        b'<html><body>'
        b'<div><a href="https://www.linkedin.com/comm/jobs/view/4111111111/?trackingId=abc">Software Engineer Student</a>'
        b'<p>Intel Corporation &middot; Haifa, Israel (Hybrid)</p><p>Actively recruiting</p></div>'
        b'<div><a href="https://il.linkedin.com/comm/jobs/view/4222222222/?ref=1"><div>AI Research Intern</div><div>Meta &middot; Tel Aviv, Israel</div></a></div>'
        b'<div><a href="https://www.linkedin.com/comm/jobs/view/physical-design-intern-at-marvell-4666666666/?trk=1">Physical Design Intern</a>'
        b'<p>Yokneam Ilit, North District, Israel</p></div>'
        b'<div><a href="https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4777777777">Backend Intern</a>'
        b'<p>KLA &middot; Migdal HaEmek, Israel</p></div>'
        b'<div><a href="https://www.linkedin.com/jobs/view/4333333333/">Software Intern</a><p>Intel &middot; Austin, TX</p></div>'
        b'<div><a href="https://www.linkedin.com/jobs/view/4444444444/">Senior Software Engineer</a><p>Intel &middot; Haifa, Israel</p></div>'
        b'</body></html>'
    )
    li_jobs = mail.parse_email(li_email, sample_rows)
    li_kept = [(k, c, j["title"], j["url"], j["posted"]) for k, c, j in li_jobs if bot.grade(j)]
    assert li_kept == [
        ("mail|linkedin", "Intel", "Software Engineer Student", "https://www.linkedin.com/jobs/view/4111111111/", None),
        ("mail|linkedin", "Meta", "AI Research Intern", "https://www.linkedin.com/jobs/view/4222222222/", None),
        ("mail|linkedin", "Marvell", "Physical Design Intern", "https://www.linkedin.com/jobs/view/4666666666/", None),
        ("mail|linkedin", "KLA", "Backend Intern", "https://www.linkedin.com/jobs/view/4777777777/", None),
    ], li_kept

    # 2. LinkedIn plain-text fallback
    li_plain = (
        b"From: jobalerts-noreply@linkedin.com\r\n"
        b"Subject: New jobs in Israel\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Backend Developer Student\n"
        b"Intel Corporation\n"
        b"Petah Tikva, Israel\n"
        b"View job: https://www.linkedin.com/comm/jobs/view/4555555555/?trk=x\n"
    )
    lp_jobs = [(c, j["title"], j["url"]) for _, c, j in mail.parse_email(li_plain, sample_rows) if bot.grade(j)]
    assert lp_jobs == [("Intel", "Backend Developer Student", "https://www.linkedin.com/jobs/view/4555555555/")], lp_jobs

    # 3. Workday HTML email (tenant -> clean company name, redirect unwrap, path location, student/intern alert subject)
    wd_email = (
        b"From: KLA Careers <donotreply@myworkday.com>\r\n"
        b"Subject: Job Alert: Israel Intern\r\n"
        b"Date: Thu, 31 Dec 2026 14:05:00 +0000\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n"
        b'<html><body>'
        b'<a href="https://kla.wd1.myworkdayjobs.com/en-US/Search/job/Migdal-HaEmek/Software-Student_2601234?source=alert">Software Student</a>'
        b'<span>Migdal HaEmek, Israel</span>'
        b'<a href="https://kla.wd1.myworkdayjobs.com/en-US/Search/job/Migdal-HaEmek/Backend-Software-Engineer_2609999">Backend Software Engineer</a>'
        b'<span>Migdal HaEmek, Israel</span>'
        b'<a href="https://click.example.com/?url=https%3A%2F%2Fsec.wd3.myworkdayjobs.com%2FSamsung_Careers%2Fjob%2FTel-Aviv%2FCyber-Intern_R99">View Job</a>'
        b'</body></html>'
    )
    wd_jobs = [(k, c, j["title"], j["url"]) for k, c, j in mail.parse_email(wd_email, sample_rows) if bot.grade(j)]
    assert wd_jobs == [
        ("mail|workday", "KLA", "Software Student", "https://kla.wd1.myworkdayjobs.com/Search/job/Migdal-HaEmek/Software-Student_2601234"),
        ("mail|workday", "KLA", "Backend Software Engineer", "https://kla.wd1.myworkdayjobs.com/Search/job/Migdal-HaEmek/Backend-Software-Engineer_2609999"),
        ("mail|workday", "Samsung Israel", "Cyber Intern", "https://sec.wd3.myworkdayjobs.com/Samsung_Careers/job/Tel-Aviv/Cyber-Intern_R99"),
    ], wd_jobs

    # 4. Generic alert email (e.g. Meta)
    gen_email = (
        b"From: Meta Careers <careers@meta.com>\r\n"
        b"Subject: New student jobs in Israel\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n"
        b'<a href="https://www.metacareers.com/jobs/12345">Software Engineering Intern</a>'
        b'<p>Tel Aviv, Israel</p>'
        b'<a href="https://www.metacareers.com/unsubscribe">Unsubscribe</a>'
    )
    gen_jobs = [(k, c, j["title"]) for k, c, j in mail.parse_email(gen_email, sample_rows) if bot.grade(j)]
    assert gen_jobs == [("mail|other", "Meta", "Software Engineering Intern")], gen_jobs

    # 4b. Generalist Israeli board (Drushim): keeps CS/tech student jobs, drops generic non-tech student noise
    drushim_email = (
        "From: Drushim <alerts@drushim.co.il>\r\n"
        "Subject: =?utf-8?B?157Xqdeo15XXqiDXodeY15XXk9eg15jXmdeq?=\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
        '<a href="https://www.drushim.co.il/job/1">סטודנט/ית למשרה חלקית - עבודה מהבית</a>'
        '<a href="https://www.drushim.co.il/job/2">דרושים מאבטחים - מתאים לסטודנטים</a>'
        '<a href="https://www.drushim.co.il/job/3">סטודנט/ית לפיתוח תוכנה</a>'
    ).encode("utf-8")
    dr_jobs = [j["title"] for _, _, j in mail.parse_email(drushim_email, sample_rows) if bot.grade(j)]
    assert dr_jobs == ["סטודנט/ית לפיתוח תוכנה"], dr_jobs

    # 4c. Indeed Israel email: extracts real company, location, and extrapolates relative posting dates
    indeed_email = (
        "From: Indeed <alert@indeed.com>\r\n"
        "Subject: 5 new student jobs in Israel\r\n"
        "Date: Thu, 31 Dec 2026 20:03:00 +0000\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
        '<div><a href="https://il.indeed.com/rc/clk?jk=1">Software Engineering Student – R&amp;D</a>'
        '<p>Nanomotion Ltd. - יקנעם עילית, מחוז הצפון</p><p>Who Are We?...</p><p>1 day ago</p></div>'
        '<div><a href="https://il.indeed.com/rc/clk?jk=2">Wix Store – Employee Experience Student</a>'
        '<p>Wix - תל אביב -יפו, מחוז תל אביב</p><p>3 days ago</p></div>'
        '<div><a href="https://il.indeed.com/rc/clk?jk=3">AI Research Intern</a>'
        '<p>Qualcomm - מחוז חיפה</p><p>Just posted</p></div>'
    ).encode("utf-8")
    ind_jobs = [(c, j["title"], j["where"], bot.date_text(j)) for _, c, j in mail.parse_email(indeed_email, sample_rows) if bot.grade(j)]
    assert ind_jobs == [
        ("Nanomotion Ltd.", "Software Engineering Student – R&D", "יקנעם עילית, מחוז הצפון", "Opened 30 Dec 2026"),
        ("Qualcomm", "AI Research Intern", "מחוז חיפה", "Opened 31 Dec 2026"),
    ], ind_jobs

    # 5. End-to-end check_mail() in Service: delivers to everyone, respects mute, honest dates, cross-source dedup
    start(tempfile.mkdtemp())
    companies("A")
    write(DANA, "/start", "Dana")
    press(ADMIN, f"yes:{DANA}")
    sent.clear()
    service.check_mail()  # unconfigured: no-op
    assert not sent and not any("Mail alerts" in ln for ln in service.status())

    real_fetch, real_download = mail.fetch_new, bot.download
    os.environ["MAIL_USER"], os.environ["MAIL_PASS"] = "alerts@example.com", "app-pass"
    try:
        bot.download = lambda *a, **k: (_ for _ in ()).throw(AssertionError("mail alerts must not scrape job URLs"))
        # Dana mutes KLA before the alert arrives
        service.memory.run("INSERT INTO muted VALUES (?, ?)", DANA, "KLA")
        batch = mail.parse_email(li_email, sample_rows) + mail.parse_email(wd_email, sample_rows)
        mail.fetch_new = lambda state, rows: (batch, {"validity": "1", "uid": 10})
        sent.clear()
        service.check_mail()
        admin_got = "\n".join(collected(ADMIN))
        dana_got = "\n".join(collected(DANA))
        assert "Software Engineer Student" in admin_got and "KLA" in admin_got and "Samsung Israel" in admin_got, admin_got
        assert "🆕 New listing (opening date not given)" in admin_got and "First seen" not in admin_got, "fresh mail alerts mark new listing without First seen clutter"
        assert "Software Engineer Student" in dana_got and "KLA" not in dana_got and "Samsung Israel" in dana_got, dana_got
        assert any("Mail alerts: active" in ln for ln in service.status())
        assert "Meta" in service.names(), "email-sourced company can be muted with /mute"

        # Repeating the exact same batch sends nothing
        sent.clear()
        service.check_mail()
        assert not sent, "mail jobs are not repeated"

        # Cross-source dedup: same company+title arriving via LinkedIn after Workday (different URL/ID) sends nothing
        dup_from_linkedin = [("mail|linkedin", "KLA", bot.job("999999", "Software Student", "https://www.linkedin.com/jobs/view/999999/", "Migdal HaEmek, Israel"))]
        mail.fetch_new = lambda state, rows: (dup_from_linkedin, {"validity": "1", "uid": 11})
        sent.clear()
        service.check_mail()
        assert not sent, "same job from LinkedIn after Workday is not repeated"

        # Failure is reported in /status without leaking credentials
        mail.fetch_new = lambda state, rows: (_ for _ in ()).throw(RuntimeError("bad login"))
        with contextlib.redirect_stdout(logs):
            service.check_mail()
        assert any("Mail alerts: failed (RuntimeError)" in ln for ln in service.status())
        assert "app-pass" not in logs.getvalue()
    finally:
        mail.fetch_new, bot.download = real_fetch, real_download
        os.environ.pop("MAIL_USER", None)
        os.environ.pop("MAIL_PASS", None)


def main():
    test_telegram()
    folder = tempfile.mkdtemp()
    bot.COMPANIES, server.DATA = os.path.join(folder, "companies.csv"), folder
    bot.telegram, bot.api = fake_telegram, fake_api
    bot.READERS["fake"] = fake_reader
    start(folder)
    test_scans(folder)
    test_people()
    test_closed()
    test_import()
    test_usage()
    test_trial()
    test_details()
    test_workday()
    test_readers()
    test_mail()
    print("everything behaves")


if __name__ == "__main__":
    main()
