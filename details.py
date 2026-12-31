"""Reads the description of one job and picks out, in a few short lines, what you do in the role and what they ask for.

The lines are the company's own words, only shortened: no AI, so nothing can be made up. When a page has no clear
description, the alert simply goes out without these lines.
"""
import html
import json
import re

import bot

MOST_DO, MOST_NEED, LONGEST = 3, 4, 130  # lines, lines, characters per line

# A heading decides what the lines below it are about. Checked in this order.
EXTRA = re.compile(r"stand out|(?:nice|good|great|big)[- ]to[- ]have|preferred|advantage|\bplus(?:es)?\b|bonus|יתרון", re.I)
NEED = re.compile(r"requirement|qualification|^required\b|(?:individuals|people|someone|candidates|students?) who$|what (?:you.ll|you will|you|we|do you|do we) (?:need|bring|have|look|expect)|who you are|who we.re looking|looking for$|about you\b|you have\b|must[- ]have|"
                  r"skills|your (?:profile|background|experience)|you.ll do it using|what we.re looking|minimum|education|דרישות|כישורים|מה אנחנו מחפשים|מי את|השכלה|ניסיון נדרש", re.I)
DO = re.compile(r"responsib|what you could be doing|what (?:you.ll|you will|will you) (?:do|be doing|work)|what you do|you will(?: be)?(?: \w+)?$|you.ll(?: be)?(?: \w+)?$|in this (?:role|position)|your (?:role|mission|impact|day)|the (?:role|job|position|opportunity)$|"
                r"about the (?:role|job|position|team)|role (?:overview|description|summary)|job (?:description|summary|overview)|position (?:overview|summary|description)|key (?:tasks|duties)|duties|day[- ]to[- ]day|"
                r"^(?:description|overview|summary|the role|tasks)$|תיאור|מהות התפקיד|תחומי אחריות|מה תעש|במסגרת התפקיד|התפקיד כולל|אחריות|על התפקיד", re.I)
OTHER = re.compile(r"^in return$|about (?:us|the company|\w+)$|who we are|we are:?$|benefit|what we offer|we offer|why (?:join|work|us|you)|perks|equal|diversity|accommodat|privacy|how to apply|life at|our (?:culture|values|story|commitment)|"
                   r"location|compensation|salary|rewards|similar jobs|related|share this|apply (?:now|for)|introduction|impact you|additional information|disclaimer|אודות|מי אנחנו|מה אנחנו מציעים|הגשת מועמדות|שיתוף", re.I)

SOFT = re.compile(r"team[- ]?player|communicat|interpersonal|motivat|passion|self[- ]|curious|curiosity|enthusias|attitude|fast[- ]paced|independen|proactive|creative|detail|organi[sz]ed|multi[- ]?task|collaborat|responsible|fast learner|quick learner|"
                  r"יחסי אנוש|עבודת צוות|מוטיבציה|יוזמה|עצמאי|ראש גדול|אחריות|יחסי|יסודי|סדר וארגון", re.I)
HARD = re.compile(r"student|degree|b\.?\s?sc|m\.?\s?sc|semester|year|gpa|average|grade|graduat|days|hours|week|python|java|c\+\+|\bc\b|linux|sql|verilog|matlab|javascript|react|experience|knowledge|familiar|english|clearance|"
                  r"סטודנט|תואר|סמסטר|שנה|שנת|ממוצע|ימים|שעות|משרה|ניסיון|ידע|היכרות|שליטה|אנגלית|סיווג", re.I)
JUNK = re.compile(r"cookie|only relevant|pay offered|submit your|include (?:a|your) |interns should|you will gain|opens in a new tab|grade sheet in a|javascript is|sign in|log ?in|upload|©|privacy|equal opportunit|regardless of|all rights|drag and drop|e-?mail|https?://|linkedin|facebook|whatsapp|שתפו|לחץ כאן|קורות חיים", re.I)


# ---------------------------------------------------------------- where the description is
def complete(j):
    """Fill in j["do"] and j["need"], and the date when the list had none. One request, only for a job that is new."""
    j["do"], j["need"] = [], []
    page = ""
    try:
        if not j["about"] or not (j["posted"] or j["updated"]):
            page = bot.download(j["details"] or j["url"])
    except Exception:  # an alert without these lines is better than no alert
        pass
    try:
        if not j["posted"] and not j["updated"]:
            found = re.search(r'\\?"(?:datePosted|postDateInGMT|postingDate|startDate)\\?"\s*:\s*\\?"(\d{4}-\d\d-\d\d[^"\\]*)', page)
            j["posted"] = bot.when(found[1]) if found else None
        j["do"], j["need"] = pick(j["about"] or description(page), j["title"])
    except Exception as error:
        print("no summary:", type(error).__name__, flush=True)
    j["about"] = ""
    return j


def description(page):
    """The description inside whatever the site answered: its data feed, data inside the page, or the page itself."""
    if page.lstrip()[:1] in "{[" and page.strip():
        return from_data(json.loads(page))
    start = re.search(r'"custom_fields":\s*(?=\{"details")', page)  # Comeet
    if start:
        return from_data(json.JSONDecoder().raw_decode(page, start.end())[0])
    if r'jobSummary\":\"' in page:  # Apple
        parts = []
        for name, title in (("jobSummary", "Summary"), ("description", "Description"), ("minimumQualifications", "Minimum qualifications")):
            for text in re.findall(rf'\\"{name}\\":\\"((?:(?!\\").)*)', page)[:4]:
                if len(text) > 60 and "jobsite." not in text:
                    parts.append(f"<h2>{title}</h2>" + re.sub(r"\\+", "/", re.sub(r"\\+n", "<br>", text)))
                    break
        return "".join(parts)
    posting = ""
    for block in re.findall(r"(?s)<script[^>]*ld\+json[^>]*>(.*?)</script>", page):
        if "JobPosting" in block:
            try:
                posting = find_text(json.loads(block, strict=False), ("description",)) or posting
            except ValueError:
                pass
    if posting and any(NEED.search(line) for line in lines_of(posting) if len(line) < 60):
        return posting
    body = re.sub(r"(?is)<(script|style|noscript|svg|nav|header|footer|form|select|button)\b.*?</\1>", " ", page)
    return body if any(NEED.search(line) for line in lines_of(body) if len(line) < 60) else posting


def from_data(data):
    fields = []
    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif isinstance(x, dict):
            if isinstance(x.get("name"), str) and isinstance(x.get("value"), str):  # Comeet: [{"name": "Requirements", "value": ...}]
                fields.append((x["name"], x["value"]))
                return
            if isinstance(x.get("title"), str) and isinstance(x.get("text"), str):  # SmartRecruiters
                fields.append((x["title"], x["text"]))
                return
            for name, y in x.items():
                if isinstance(y, str) and len(y) > 40 and name in FIELDS:
                    fields.append((FIELDS[name], y))
                else:
                    walk(y)
    walk(data)
    return "".join(f"<h2>{name}</h2>{html.unescape(text)}" for name, text in fields)


FIELDS = {"jobDescription": "Description", "content": "Description", "ExternalDescriptionStr": "Description", "ExternalResponsibilitiesStr": "Responsibilities",
          "ExternalQualificationsStr": "Requirements"}


def find_text(data, names):
    if isinstance(data, list):
        return next(filter(None, (find_text(x, names) for x in data)), "")
    if isinstance(data, dict):
        if data.get("@type") == "JobPosting":
            return next((data[n] for n in names if isinstance(data.get(n), str)), "")
        return next(filter(None, (find_text(x, names) for x in data.values() if isinstance(x, (dict, list)))), "")
    return ""


# ---------------------------------------------------------------- choosing the lines
def lines_of(text):
    text = html.unescape(text)
    if "&lt;" in text or "&nbsp;" in text or "&amp;" in text:
        text = html.unescape(text)
    text = re.sub(r"(?i)</?(?:p|div|li|ul|ol|br|h\d|tr|td|section|article|dt|dd)\b[^>]*>", "\n", text)
    text = re.sub(r"<[^>]{0,2000}>", "", text)
    out = []
    for line in re.split(r"[\n\r]+|\s[•●▪]\s", text):
        line = re.sub(r"[\s\u200b\ufeff\u200e\u200f]+", " ", line)
        line = re.sub(r"^\s*(?:[-–—•·●▪◦*✓✔➤►>o]\s+|[-–—•·●▪◦*✓✔➤►]+|\d{1,2}[.)]\s)\s*", "", line).strip()
        if line:
            out.append(line)
    return out


def heading(line):
    """What the lines below this one are about, or None when it is an ordinary line."""
    bare = line.rstrip(" :?!.…-–")
    if re.match(r"(?i)what you|we.{1,6}looking for .*who$", bare) and len(bare) < 90:
        return "need" if NEED.search(bare) else "do" if DO.search(bare) else "other"
    if len(bare) > 60 or len(bare.split()) > 8 or (line.endswith(".") and not line.endswith("...")):
        return None
    if not (line.rstrip().endswith((":", "?", "…", "...")) or len(bare.split()) <= 5):
        return None
    for name, words in (("extra", EXTRA), ("other", OTHER), ("need", NEED), ("do", DO)):
        if words.search(bare):
            # "Experience with Python" and "Strong communication skills" are requirements, not headings
            if name in ("need", "extra") and not line.rstrip().endswith((":", "?")) and not re.search("(?i)qualifications|requirements|דרישות", bare) and re.match(r"(?i)(?:strong|good|excellent|basic|high|great|proven|experience|knowledge|fluent|technical skills in|ניסיון|ידע)\b", bare):
                return None
            return name
    return "other" if line.endswith(":") and len(bare.split()) <= 4 else None


def shorten(line):
    line = re.sub(r"\s*\((?:[^()]{40,})\)", "", line).strip(" ;,.·*!")
    if len(line) <= LONGEST:
        return line
    first = re.match(r"(.{35,%d}?[^.\s]{3})[.;](?:\s|$)" % (LONGEST - 4), line)
    if first:
        return first[1]
    return line[:LONGEST - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–(") + "…"


def pick(text, title=""):
    """(what you do, what they ask for): short lists of short lines, in the order of the original."""
    parts, now = {"do": [], "need": [], "start": []}, "start"
    for line in lines_of(text):
        kind = heading(line)
        if kind:
            now = kind
            continue
        if now == "extra" and re.search(r"(?i)\bmandatory|\bmust\b|חובה", line):  # some hide a real demand among the extras
            part = "need"
        elif now in parts:
            part = now
        else:
            continue
        for s in [line] if len(line) <= LONGEST else re.split(r"(?<=[a-zא-ת)]{2}[.!?])\s+", line):  # a long paragraph: sentence by sentence
            if len(s) >= 12 and s[-1] not in ":?" and not JUNK.search(s) and s.lower() != title.lower() and len(parts[part]) < 40:
                parts[part].append(s)
    duties = best(parts["do"], MOST_DO, duty, 1)
    if not duties:  # no such heading: the sentence that says what the job is
        duties = best([s for s in parts["start"] + parts["do"] if len(s) > 40 and ABOUT_JOB.search(s)], 1, duty, -3)
    return duties, best(parts["need"], MOST_NEED, need, 0)


ABOUT_JOB = re.compile(r"you will|you.ll|looking for|join (?:our|the|us)|seeking|the role|responsible for|מחפש|דרוש|התפקיד|להצטרף", re.I)
ADVERT = re.compile(r"looking for|\bjoin\b|opportunity|we are |we're |our (?:team|chips|mission)|dream|world.s|leading|founded|sponsor|excited|scholarship|change the world|"
                    r"מחפש|הזדמנות|להצטרף|דרוש|אנחנו|החברה", re.I)


def best(lines, most, value, least):
    """The lines worth most, in their original order. Below "least" a line is left out, unless there is nothing better."""
    lines = list(dict.fromkeys(shorten(s) for s in lines))
    good = [s for s in lines if value(s) >= least]
    lines = good or (lines[:1] if least == 0 else [])
    chosen = sorted(sorted(range(len(lines)), key=lambda i: -value(lines[i]))[:most])  # equal value: the earlier line
    return [lines[i] for i in chosen]


def need(line):
    return 2 * bool(HARD.search(line)) - 2 * bool(SOFT.search(line)) - bool(EXTRA.search(line)) - 4 * bool(ADVERT.search(line))


def duty(line):
    return bool(DUTY.search(line)) - bool(ADVERT.search(line)) - 2 * bool(re.search(r"(?i)^(?:we |our |at \w+|\w+ is a )|אנחנו", line)) \
        - 2 * bool(ABOUT_COMPANY.search(line))


ABOUT_COMPANY = re.compile(r"^(?!We |You |In )(?:[A-Z][\w’'&]* ){1,3}(?:is|are|designs|develops|plays|specializes|has)\b|^[A-Z][\w ]+, an? [A-Z]\w+ (?:company|team)|\bone that rewards|recruiting will")
DUTY = re.compile(r"\b(?:develop|design|build|test|writ|implement|analy|research|maint|support|automat|work|creat|debug|integrat|verif|monitor|run|assist|improv|participat|take part|respond|perform|lead|conduct|collect|investigat|collaborat|identif|"
                  r"advis|document|help|manag|defin|contribut|explor|deliver|plan|execut|optimi|deploy|validat|handl|communicat)|פיתוח|בדיק|כתיב|תמיכה|ניתוח|עבודה|תכנון|תפעול|תחזוק|הקמ|הכנ|ביצוע|תיעוד|יישום|ניטור|סיוע|ליווי|ניהול", re.I)


def text_for(do, need):
    """The lines as they appear in the alert."""
    out = []
    for name, lines in (("🛠 <b>You'll do</b>", do), ("🎓 <b>They want</b>", need)):
        if lines:
            out += ["", name] + ["• " + html.escape(line) for line in lines]
    return "\n".join(out)
