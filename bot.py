"""Student job alerts for tech companies in Israel, sent to Telegram.

    python bot.py test       send yourself a test message
    python bot.py check      read every board once and print what works (sends nothing)
    python bot.py scan       one scan; new student jobs are sent the moment each board is read
    python bot.py loop       scan every 5 minutes until you press Ctrl+C

Needs Python 3.9+ and nothing else: only the standard library is used.
It reads public job pages and writes to one place, your Telegram chat. It never applies to anything.

Order of this file: settings, filter, downloading, one reader per kind of job board, Telegram, scanning.
"""
import concurrent.futures as cf
import contextlib
import csv
import gzip
import hashlib
import html
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    ISRAEL_TIME = ZoneInfo("Asia/Jerusalem")
except Exception:  # Windows without time zone data
    ISRAEL_TIME = timezone(timedelta(hours=2))

HERE = os.path.dirname(os.path.abspath(__file__))
COMPANIES = os.path.join(HERE, "companies.csv")
STATE = os.environ.get("STATE_FILE") or os.path.join(HERE, "state.json")

# ---------------------------------------------------------------- settings
SCAN_EVERY_MINUTES = 5
WORKERS = 24            # boards read at the same time
PER_HOST = 4            # ... but never more than this many at once on one website
TIMEOUT = 20            # seconds
SHARED_SITES = {"myworkdayjobs.com": 0.25}  # many companies on one system: read as one website, with this many seconds between requests
GIVE_UP_AFTER = 8       # refusals by a shared site in one scan; the rest of its boards then wait for the next scan
MAX_BYTES = 30_000_000
LONGEST_DOWNLOAD = 60   # seconds for one whole answer, so that one very slow website cannot hold up the scan
SUMMARY_HOUR = 9        # the daily "still alive" message, Israel time
MIN_GAP_MINUTES = {"sitemap": 15, "elbit": 10, "links": 9, "eightfold": 9, "avature": 9, "weka": 9, "workday": 9}  # large files or strict sites: read less often than every scan
USER_AGENT = "Mozilla/5.0 (compatible; student-job-bot/1.0; personal job alerts)"

# ---------------------------------------------------------------- filter: which jobs are sent
STUDENT = re.compile(r"\b(students?|interns?|internships?|co-?op|undergrad(uate)?s?)\b|סטודנט|מתמח|התמחות", re.I)
# "Student Success Manager", "Internship Program Lead" and similar are jobs about students, not for them
ABOUT_STUDENTS = re.compile(r"student[- ](success|affairs|recruit\w*|experience|advis\w+|life|services)|"
                            r"\b(head|director|vp)\b|graduate student (?:advis|coord)", re.I)
# software, data, AI and security: marked with a star
CORE = re.compile(r"software|firmware|embedded|develop(?:er|ing)|programm|\bswe\b|back[- ]?end|front[- ]?end|full[- ]?stack|"
                  r"algorithm|machine learning|deep learning|\bml\b|\bai\b|\bllm|computer (?:vision|science)|"
                  r"data (?:scien|engineer|platform)|devops|cyber|security|malware|linux|kernel|compiler|c\+\+|\bjava\b|python|"
                  r"automation|\bgpu\b|cloud|תוכנה|פיתוח|מפתח|אלגורית|סייבר|מדעי המחשב|למידת מכונה|אוטומציה|אבטחת מידע", re.I)
# other fields: never sent, unless the title also has a software word
OTHER_FIELD = re.compile(r"mechanic|chemi|material|practical engineer|technician|aerodynam|\bnd[it]\b|servo|waste|\bcivil|industrial|optic|physic(?!al design)|electr|hardware|analog|\brf\b|\bvlsi|layout|"
                         r"\bdft\b|biolog|\blab\b|clinical|pharma|medical|mechatron|manufactur|process engineer|production|quality (?:control|engineer)|"
                         r"supply|logistic|planner|procure|buyer|purchas|warehouse|operations|graphic|motion|video|archit\w+ student|"
                         r"מכונות|טכנאי|הנדסאי|כימי|חומרים|אזרחית|תעשי|אופטי|פיזיק|חשמל|אלקטרוניק|חומרה|ביולוג|מעבדה|רכש|לוגיסט|ייצור|אדריכל", re.I)
# business fields: only "software" or "developer" in the title can bring these back
BUSINESS = re.compile(r"market|\bhr\b|human resource|\bpeople and\b|welfare|recruit|talent|\blegal|\blaw\b|financ|account|econom|tax\b|audit|(?<!pre)(?<!pre-)sales|"
                      r"business development|customer success|content|copywrit|social media|\bpr\b|office|admin|translat|payroll|"
                      r"שיווק|רווחה|מתמחים עתידיים|יחידת הביטחון|פיתוח עסקי|משאבי אנוש|גיוס|משפט|חשבונ|ראיית חשבון|רואה חשבון|כספים|כלכל|מכירות|תוכן|אדמינ|מזכיר|שכר", re.I)
STRONG_SOFTWARE = re.compile(r"software|developer|firmware|programm|תוכנה|מפתח", re.I)
ADVANCED_ONLY = re.compile(r"\bph\.?\s?d|\bmba\b|post-?doc|\bm\.?\s?s\.?\s?c\b|\bmaster'?s\b|דוקטור|תואר שני", re.I)
FIRST_DEGREE = re.compile(r"\bb\.?\s?sc|\bbs|\bb\.?a\b|bachelor|undergrad|תואר ראשון", re.I)

ISRAEL = re.compile(r"\b(?:israel|isr\b|tlv\b|tel[- ]?aviv|jaffa|yafo|jerusalem|haifa|herzl[ie]|hertzl|petac?k?h[- ]?ti[kq]v|ramat[- ]?(gan|ha)|"
                    r"ra'?a?nana|netanya|rehovot|be'?er[- ]?she|yokne'?am|yoqneam|hod[- ]?ha|kfar[- ]?(saba|netter|monash)|caesarea|"
                    r"kiryat|qiryat|yavne|ne[s]+[- ]?t?zion|migdal[- ]?ha|rosh[- ]?ha|airport[- ]city|bnei[- ]?brak|givata?yim|"
                    r"holon|bat[- ]yam|rishon|modi'?in|ashdod|ashkelon|sderot|karmiel|nahariya|lod\b|or[- ]yehuda|"
                    r"bet[- ]shemesh|beit[- ]shemesh|matam\b)|"
                    r"ישראל|תל[- ]?אביב|ירושלים|חיפה|הרצלי|פתח[- ]?תקו|רמת[- ]|רעננה|נתניה|רחובות|באר[- ]?שבע|יקנעם|הוד השרון|"
                    r"כפר סבא|קיסריה|קרית|קריית|יבנה|נס ציונה|מגדל העמק|ראש העין|בני ברק|גבעתיים|חולון|ראשון לציון|מודיעין|"
                    r"אשדוד|אשקלון|שדרות|כרמיאל|אור יהודה|בית שמש|מרכז|שפלה|שרון", re.I)  # no bare "IL": also Illinois


def grade(job):
    """2 = software, data, AI or security, 1 = other student job that may fit, 0 = do not send."""
    title = job["title"]
    if not (STUDENT.search(title) or re.search(r"\bintern(ship)?\b|\bstudent\b|סטודנט", job.get("kind") or "", re.I)):
        return 0
    if ABOUT_STUDENTS.search(title) or not in_israel(job):
        return 0
    if ADVANCED_ONLY.search(title) and not FIRST_DEGREE.search(title):
        return 0
    if BUSINESS.search(title) and not STRONG_SOFTWARE.search(title):
        return 0
    if CORE.search(title):
        return 2
    return 0 if OTHER_FIELD.search(title) else 1


def in_israel(job):
    return bool(job.get("israel") or ISRAEL.search(job.get("where") or ""))


# ---------------------------------------------------------------- downloading
_hosts, _hosts_lock = {}, threading.Lock()
_next_turn, _refusals = {}, {}  # shared sites: when the next request may start, how often they refused in this scan


@contextlib.contextmanager
def wait_turn(host):
    """Space out the requests to a site that many companies share."""
    if host in SHARED_SITES:
        with _hosts_lock:
            if _refusals.get(host, 0) >= GIVE_UP_AFTER:
                raise RuntimeError(f"{host} refuses requests for now")
            start = max(time.time(), _next_turn.get(host, 0))
            _next_turn[host] = start + SHARED_SITES[host]
        time.sleep(max(0, start - time.time()))
    yield


def download(url, body=None, headers=None):
    """GET (or POST when there is a body) one address and return its text. One retry for a passing fault."""
    host = urllib.parse.urlsplit(url).netloc
    host = next((site for site in SHARED_SITES if host.endswith("." + site)), host)
    with _hosts_lock:
        gate = _hosts.setdefault(host, threading.Semaphore(PER_HOST))
    head = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip", **(headers or {})}
    data = None
    if body is not None:
        data, head["Content-Type"] = json.dumps(body).encode(), "application/json"
    for attempt in (1, 2):
        try:
            with gate, wait_turn(host), urllib.request.urlopen(urllib.request.Request(url, data, head), timeout=TIMEOUT) as answer:
                parts, size, started = [], 0, time.time()
                while part := answer.read1(1 << 16):
                    parts.append(part)
                    size += len(part)
                    if size > MAX_BYTES:
                        raise ValueError("answer too large")
                    if time.time() - started > LONGEST_DOWNLOAD:
                        raise ValueError("answer too slow")
                raw = b"".join(parts)
                if answer.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode(answer.headers.get_content_charset() or "utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code == 429 and host in SHARED_SITES:  # everybody waits, not only this board
                pause = error.headers.get("Retry-After") or ""
                with _hosts_lock:
                    _refusals[host] = _refusals.get(host, 0) + 1
                    _next_turn[host] = max(_next_turn.get(host, 0), time.time() + min(int(pause) if pause.isdigit() else 10, 30))
            if attempt == 2 or error.code not in (429, 500, 502, 503, 504):
                raise
            if error.code == 429:
                time.sleep(8)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(2)


def get_json(url, body=None, headers=None):
    return json.loads(download(url, body, headers))


def when(value):
    """Turn the date formats used by job boards into a datetime, or None."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        text = re.sub(r"\.\d+", "", str(value).strip()).replace("Z", "+00:00")
        text = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", text)
        found = datetime.fromisoformat(text)
    except (ValueError, OSError, OverflowError):
        try:
            found = datetime.strptime(str(value), "%B %d, %Y")
        except ValueError:
            return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def job(id, title, url, where="", posted=None, kind="", israel=False, updated=None):
    return {"id": str(id), "title": html.unescape(title or "").strip(), "url": url or "", "where": where or "",
            "posted": when(posted), "updated": when(updated), "kind": kind or "", "israel": israel}


# ---------------------------------------------------------------- one reader per kind of job board
# Each takes the "board" column of companies.csv and returns a list of jobs. A reader raises an error when the
# answer does not look like a job list, so a changed website is reported instead of looking like "no jobs".
def greenhouse(board):
    return [job(j["id"], j["title"], j["absolute_url"], (j.get("location") or {}).get("name"), j.get("first_published"))
            for j in get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")["jobs"]]


def lever(board):
    api = "api.eu.lever.co" if board.startswith("eu:") else "api.lever.co"
    out = []
    for j in get_json(f"https://{api}/v0/postings/{board.split(':')[-1]}?mode=json"):
        c = j.get("categories") or {}
        out.append(job(j["id"], j["text"], j["hostedUrl"], ", ".join(c.get("allLocations") or [c.get("location") or ""]),
                       j.get("createdAt"), c.get("commitment"), j.get("country") == "IL"))
    return out


def ashby(board):
    out = []
    for j in get_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(board)}")["jobs"]:
        if j.get("isListed") is False:
            continue
        places = [j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or ""
        out.append(job(j["id"], j["title"], j["jobUrl"], ", ".join(filter(None, places)), j.get("publishedAt"),
                       j.get("employmentType"), country in ("Israel", "IL")))
    return out


def comeet(board):
    """Two address forms: 'uid:token' (Comeet's careers API) or 'name/uid' (the public page on comeet.com)."""
    if ":" in board:
        uid, token = board.split(":")
        jobs = get_json(f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={token}")
    else:
        page = download(f"https://www.comeet.com/jobs/{board}")
        start = re.search(r"COMPANY_POSITIONS_DATA\s*=\s*", page)
        if not start:
            raise ValueError("no job list on the page")
        jobs = json.JSONDecoder().raw_decode(page, start.end())[0]
    if not isinstance(jobs, list):
        raise ValueError("no job list")
    out = []
    for j in jobs:
        if j.get("is_internal"):
            continue
        place = j.get("location") or {}
        out.append(job(j["uid"], j["name"], j.get("url_detected_page") or j.get("url_comeet_hosted_page") or j.get("url_active_page"),
                       ", ".join(filter(None, dict.fromkeys([place.get("name"), place.get("city")]))), None,
                       f"{j.get('employment_type') or ''} {j.get('experience_level') or ''}", place.get("country") == "IL", j.get("time_updated")))
    return out


def smartrecruiters(board):
    out, start, total = [], 0, 1
    while start < min(total, 1000):
        page = get_json(f"https://api.smartrecruiters.com/v1/companies/{board}/postings?limit=100&country=il&offset={start}")
        total, start = page["totalFound"], start + 100
        for j in page["content"]:
            place = j.get("location") or {}
            out.append(job(j["id"], j["name"], f"https://jobs.smartrecruiters.com/{board}/{j['id']}", place.get("city"),
                           j.get("releasedDate"), " ".join((j.get(k) or {}).get("label") or "" for k in ("typeOfEmployment", "experienceLevel")),
                           (place.get("country") or "").lower() == "il"))
    return out


def workable(board):
    return [job(j.get("shortcode") or j["url"], j["title"], j.get("url") or j.get("shortlink"),
                ", ".join(filter(None, [j.get("city"), j.get("country")])), j.get("published_on"), j.get("employment_type"))
            for j in get_json(f"https://www.workable.com/api/accounts/{board}")["jobs"]]


def recruitee(board):
    return [job(j["id"], j["title"], j["careers_url"], j.get("location") or f"{j.get('city')}, {j.get('country')}",
                (j.get("published_at") or "").replace(" UTC", "+00:00"), j.get("employment_type_code"))
            for j in get_json(f"https://{board}.recruitee.com/api/offers/")["offers"]]


_plans = {}  # Workday boards: the searches that find their jobs in Israel, and until when these may be reused


def workday(board):
    """host/tenant/site. Uses the site's own location filter (a plain "Israel", or else every Israeli city it lists).
    Workday counts the requests for all companies together. So the whole list is read every few hours, and in between
    only its top: the newest jobs come first."""
    plan = _plans.pop(board, None)  # a search that fails is not used again
    if plan and plan["until"] > time.time():
        jobs = workday_jobs(board, plan["searches"], newest=True)
        if jobs:
            _plans[board] = plan
            return jobs
    searches = workday_searches(board)
    jobs = workday_jobs(board, searches)
    _plans[board] = {"searches": searches, "until": int(time.time() + random.uniform(4, 8) * 3600)}
    return jobs


def workday_searches(board):
    host, tenant, site = board.split("/")
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    ask = lambda facets, words, offset: get_json(api + "/jobs", {"appliedFacets": facets, "limit": 20, "offset": offset, "searchText": words})
    first = ask({}, "", 0)
    if "jobPostings" not in first:
        raise ValueError("no job list")
    facets, student_types = {}, []

    def look(items, name=None):  # filters can be nested: Location > Country > Israel
        for item in items or []:
            param = item.get("facetParameter") or name
            label = (item.get("descriptor") or "").strip()
            if item.get("id") and param == "workerSubType" and STUDENT.search(label):
                student_types.append(item["id"])
            elif item.get("id") and re.search("location|country", param or "", re.I) and ISRAEL.search(label):
                facets.setdefault(param, []).append((label.lower() != "israel", item["id"]))
            look(item.get("values"), param)
    look(first.get("facets"))
    searches, plain = [], []  # (filters, words, kind, all results are in Israel)
    if facets:
        param = min(facets, key=lambda p: (min(facets[p])[0], -len(facets[p])))  # prefer one plain "Israel" over a list of cities
        plain = [i for partial, i in facets[param] if not partial]
        here = {param: plain or [i for _, i in facets[param]]}
        searches.append((here, "", "", True))
        if student_types:  # the site's own "Intern / Student" label finds jobs whose title does not say so
            searches.append(({**here, "workerSubType": student_types}, "", "student", True))
    if not plain:  # a list of cities can miss a new one
        searches += [({}, "Israel student", "", False), ({}, "Israel intern", "", False)]
    return searches


def workday_jobs(board, searches, newest=False):
    host, tenant, site = board.split("/")
    api, out = f"https://{host}/wday/cxs/{tenant}/{site}", {}
    ask = lambda facets, words, offset: get_json(api + "/jobs", {"appliedFacets": facets, "limit": 20, "offset": offset, "searchText": words})
    for chosen, words, kind, israel in searches:
        offset, total, fresh = 0, 1, True
        while offset < min(total, 60 if words else 600) and (fresh or not newest):
            page = ask(chosen, words, offset)
            total = total if offset else page.get("total", 0)  # later pages report 0
            fresh = not words and re.search("today|yesterday", ((page.get("jobPostings") or [{}])[-1].get("postedOn") or ""), re.I)
            for j in page.get("jobPostings") or []:
                path = j.get("externalPath")
                if not path or (path in out and not kind):
                    continue
                where = j.get("locationsText") or ""
                if re.match(r"\d+ locations?", where, re.I):  # "2 Locations": the first one is in the address
                    where += " " + path.split("/")[2].replace("-", " ") if path.count("/") > 2 else ""
                age = re.search(r"(today)|(yesterday)|(\d+) days? ago", j.get("postedOn") or "", re.I)
                days = None if not age or "+" in j["postedOn"] else 0 if age[1] else 1 if age[2] else int(age[3])
                day = None if days is None else (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
                out[path] = job(path, j.get("title"), f"https://{host}/{site}{path}", where, day, kind, israel)
            offset += 20
    return list(out.values())


def amazon(country):
    out = {}
    for word in ("student", "intern"):
        page = get_json("https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
            {"normalized_country_code[]": country, "base_query": word, "result_limit": 100, "sort": "recent"}))
        for j in page["jobs"]:
            out[j["id_icims"]] = job(j["id_icims"], j["title"], "https://www.amazon.jobs" + j["job_path"], j.get("city"),
                                     j.get("posted_date"), "", j.get("country_code") == "ISR")
    return list(out.values())


def google(place):
    """The results page has no feed, but every job link holds its number and title. Google's own "Intern" level comes first."""
    out, base = {}, "https://www.google.com/about/careers/applications/"
    for search, kind in (("target_level=INTERN_AND_APPRENTICE", "intern"), ("q=student", "")):
        page = download(f"{base}jobs/results/?location={place}&{search}")
        if "jobs/results" not in page:
            raise ValueError("no job list on the page")
        for number, slug in re.findall(r"jobs/results/(\d{10,})-([a-z0-9-]+)", page):
            out.setdefault(number, job(number, slug.replace("-", " ").title(), f"{base}jobs/results/{number}-{slug}", place, None, kind, True))
    return list(out.values())


def apple(place):
    out, cities = {}, {"6109": "Jerusalem", "0865": "Herzliya", "1451": "Haifa"}  # the number ends with an office code
    for word in ("student", "intern"):
        page = download(f"https://jobs.apple.com/en-il/search?location={place}&search={word}")
        if "jobs.apple.com" not in page and "/details/" not in page:
            raise ValueError("no job list on the page")
        for number, slug in re.findall(r"/en-il/details/([\d-]+)/([a-z0-9-]+)", page):
            role, _, office = number.partition("-")  # the same job at three offices is one job, so one alert
            city = cities.get(office, "Israel")
            if role not in out:
                out[role] = job(role, slug.replace("-", " ").title(), f"https://jobs.apple.com/en-il/details/{number}/{slug}", city, None, "", True)
            elif city not in out[role]["where"]:
                out[role]["where"] += ", " + city
    return list(out.values())


def eightfold(board):
    """host/domain, or host/domain/student for a large site: Microsoft refuses many quick requests, so ask it only for student jobs."""
    host, domain, *few = board.split("/")
    out = {}

    def ask(words, start):
        page = get_json(f"https://{host}/api/pcsx/search?" + urllib.parse.urlencode(
            {"domain": domain, "query": words, "location": "Israel", "start": start, "sort_by": "timestamp"}))["data"]
        for j in page["positions"]:
            out[j["id"]] = job(j["id"], j["name"], f"https://{host}/careers/job/{j['id']}", ", ".join(j.get("locations") or []), j.get("postedTs"))
        return len(page["positions"]), page["count"]
    if few:
        ask("student", 0)
        time.sleep(3)
        ask("intern", 0)
        return list(out.values())
    got, total = ask("", 0)
    while got < min(total, 400):
        time.sleep(1)
        more, _ = ask("", got)
        if not more:
            break
        got += more
    return list(out.values())


def oracle(board):
    host, site = board.split("/")
    out = {}
    for search in ("location=Israel", "keyword=student", "keyword=intern"):  # the newest student jobs too, in case a place is written oddly
        page = get_json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                        f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=100,"
                        f"{search},sortBy=POSTING_DATES_DESC")
        for j in page["items"][0]["requisitionList"]:
            places = [j.get("PrimaryLocation") or ""] + [s.get("Name") or "" for s in j.get("secondaryLocations") or []]
            out[j["Id"]] = job(j["Id"], j["Title"], f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                               ", ".join(places), j.get("PostedDate"), "", j.get("PrimaryLocationCountry") == "IL")
    return list(out.values())


def ibm(country):
    """IBM's own job search, the one its careers page uses. Its "Internship" label covers students too."""
    found = get_json("https://www-api.ibm.com/search/api/v2", {
        "appId": "careers", "scopes": ["careers2"], "query": {"bool": {"must": []}}, "size": 100, "sort": [{"dcdate": "desc"}],
        "post_filter": {"term": {"field_keyword_05": country}},
        "_source": ["title", "url", "field_keyword_18", "field_keyword_19", "dcdate"]})["hits"]["hits"]
    return [job(j["_id"], j["_source"]["title"], j["_source"]["url"], j["_source"].get("field_keyword_19"), j["_source"].get("dcdate"),
                j["_source"].get("field_keyword_18"), True) for j in found]


def sitemap(host):
    """Career sites whose public sitemap lists every job as /job/<city>/<title>/<company number>/<job number>."""
    page = download(f"https://{host}/sitemap.xml", headers={"Accept": "application/xml, text/xml, */*"})
    pages = [page]
    if "<sitemapindex" in page:
        pages = [download(html.unescape(u)) for u in re.findall(r"<loc>\s*([^<\s]+)", page)[:10]]
    if not any("<loc>" in p for p in pages):
        raise ValueError("no sitemap")
    out = {}
    for text in pages:
        for url, city, slug, number in re.findall(r"<loc>\s*(https://[^<\s]*?/job/([^/<]+)/([^/<]+)/\d+/(\d+))/?\s*</loc>", text):
            out[number] = job(number, urllib.parse.unquote(slug).replace("-", " ").title(), html.unescape(url), city.replace("-", " ").title())
    return list(out.values())


def links(board):
    """Companies that list their jobs as plain links on their own page. The board is "page address  pattern of a job link",
    with "  IL" at the end for a company whose jobs are all in Israel, because such pages often leave the place out."""
    address, pattern, *only_here = board.split("  ")
    out = {}
    # what stands between one link and the next belongs to the first: some sites write the place there
    for href, inside, after in re.findall(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>((?:(?!<a\b).){0,3000})", download(address), re.S):
        url = urllib.parse.urljoin(address, html.unescape(href))
        if not re.search(pattern, url):
            continue
        words, beside = ([re.sub(r"\s+", " ", html.unescape(w)).strip() for w in re.split(r"<[^>]+>", part)] for part in (inside, after))
        words = [w for w in words if re.search(r"[^\W\d_]{2}", w)]  # title, team, place... in an order that differs per site
        if not words or (url in out and not STUDENT.search(" ".join(words))):
            continue
        title = next((w for w in words if STUDENT.search(w)), words[0])
        in_address = ISRAEL.search(urllib.parse.unquote(urllib.parse.urlsplit(url).path).replace("-", " "))
        place = ", ".join(w for w in words if ISRAEL.search(w)) or (in_address[0].title() if in_address else ", ".join(dict.fromkeys(w for w in beside if ISRAEL.search(w) and len(w) < 120)))
        number = re.search(r"comeet_pos=([\w.]+)", url)  # the rest of such an address can change
        out[url] = job(number[1] if number else url, re.sub(r"\s*#\d+$", "", title), url, place, None, "", bool(only_here))
    if not out:
        raise ValueError("no job links on the page")
    return list(out.values())


def varonis(host):
    jobs = get_json(f"https://{host}/api/getRequisitions")["data"]
    return [job(j["eId"], j["title"], (j.get("jobLocations") or [{}])[0].get("jobDetailsUrl") or f"https://{host}/",
                f"{j.get('locationCity') or ''}, {j.get('locationCountry') or ''}".strip(", "), None, "", j.get("locationCountry") == "Israel")
            for j in jobs]


def weka(address):
    """The page carries its whole job list as data for its own scripts."""
    page = download(address).replace('\\"', '"')
    jobs = re.findall(r'"id":(\d{6,}),"title":"([^"]+)","offices":\[.*?\],"location":"([^"]*)"', page)
    if not jobs:
        raise ValueError("no job list on the page")
    return [job(number, title.replace("\\\\u0026", "&").replace("\\u0026", "&"), address + "#open-positions", place) for number, title, place in jobs]


def avature(address):
    """The job feeds (RSS) of an Avature career site; the description of each job is its country.
    A search for "Israel" also finds jobs elsewhere, but jobs without a country are nearly always Israeli ones."""
    out = {}
    for words in ("Israel", "Israel student", "Israel intern"):
        page = download(f"https://{address}/SearchJobs/{urllib.parse.quote(words)}/feed/?folderRecordsPerPage=100")
        if "<rss" not in page:
            raise ValueError("no job feed")
        for item in re.findall(r"<item>(.*?)</item>", page, re.S):
            title, place, url = (re.search(rf"<{tag}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>", item, re.S)[1].strip() for tag in ("title", "description", "link"))
            day = re.search(r"<pubDate>\w+, (\d+ \w+ \d{4})", item)
            out[url] = job(url.rsplit("/", 1)[-1], html.unescape(title), url, html.unescape(place),
                           day and datetime.strptime(day[1], "%d %b %Y").strftime("%Y-%m-%d"), "", not place)
    return list(out.values())


def taleo(address):
    """The first page of an older Taleo site: the 25 newest jobs. A place starts with its country, such as "IL-IL-Tel Aviv"."""
    rows = re.findall(r"'(\w+)','(\w[\w .]*-[^']*)','false',[^)]*?'(\w{3} \d\d?, \d{4})','Apply'.*?'Submission for the position: (.*?) - \(Job Number: \1\)'",
                      download(f"https://{address}/joblist.ftl"), re.S)
    if not rows:
        raise ValueError("no job list on the page")
    return [job(number, urllib.parse.unquote(title.replace("\\'", "'")).strip(), f"https://{address}/jobdetail.ftl?job={number}",
                place.split("-")[-1].strip(), datetime.strptime(day, "%b %d, %Y").strftime("%Y-%m-%d"), "", place.startswith(("IL-", "Israel-")))
            for number, place, day, title in rows]


def elbit(host):
    jobs = get_json(f"https://{host}/cron/jobs.json")
    if not isinstance(jobs, list):
        raise ValueError("no job list")
    return [job(j["jobId"], j["jobTitle"], f"https://{host}/job/?jid={j['jobId']}", j.get("area"), j.get("openDate"), "", True)
            for j in jobs if str(j.get("status", 1)) == "1"]


READERS = {f.__name__: f for f in (greenhouse, lever, ashby, comeet, smartrecruiters, workable, recruitee, workday, amazon,
                                   google, apple, eightfold, oracle, ibm, sitemap, links, varonis, weka, avature, taleo, elbit)}


# ---------------------------------------------------------------- Telegram
def telegram(text, silent=False, markup=True):
    """Send one message. Errors never include the address, because the address contains your token."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not set (see README)")
    body = json.dumps({"chat_id": chat, "text": text, "disable_notification": silent, "link_preview_options": {"is_disabled": True},
                       **({"parse_mode": "HTML"} if markup else {})}).encode()
    for attempt in range(4):
        try:
            request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=TIMEOUT):
                return
        except urllib.error.HTTPError as error:
            answer = error.read().decode("utf-8", "replace")
            if error.code == 400 and markup:  # never let one oddly formatted title block every later alert
                return telegram(html.unescape(re.sub(r"<[^>]+>", "", re.sub(r'<a href="([^"]*)">', r"\1 ", text))), silent, markup=False)
            if error.code != 429 and error.code < 500:
                raise RuntimeError(f"Telegram refused the message ({error.code}): {answer[:200]}") from None
            found = re.search(r'"retry_after":\s*(\d+)', answer)
            time.sleep(min(int(found[1]) if found else 3, 60) + 1)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(3)
    raise RuntimeError("Telegram could not be reached")


def telegram_lines(lines, silent=False):
    """Send a long list as several messages: Telegram's limit is 4096 characters."""
    chunk = ""
    for line in lines:
        if chunk and len(chunk) + len(line) > 3800:
            telegram(chunk, silent)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        telegram(chunk, silent)


def link(j):
    return f'<a href="{html.escape(j["url"], quote=True)}">{html.escape(j["title"][:200])}</a>'


def look_up_date(j):
    """Some lists have no dates, but the page of the job itself often does. Only used for jobs that are about to be sent."""
    if not j["posted"] and not j["updated"]:
        # Workday lists say only "30+ days ago"; the data behind the page of the job has the day
        address = re.sub(r"^https://([^./]+)(\.[^/]*myworkdayjobs\.com)/([^/]+)/job/", r"https://\1\2/wday/cxs/\1/\3/job/", j["url"])
        try:
            found = re.search(r'\\?"(?:datePosted|postDateInGMT|postingDate|startDate)\\?"\s*:\s*\\?"(\d{4}-\d\d-\d\d[^"\\]*)', download(address))
            j["posted"] = when(found[1]) if found else None
        except Exception:  # an alert without a date is better than no alert
            pass
    return j


def date_text(j, short=False):
    day = j["posted"] or j["updated"]
    if not day:
        return "no date given"
    exact = day.strftime("%H%M") != "0000"  # some boards give only the day
    day = day.astimezone(ISRAEL_TIME) if exact else day
    text = day.strftime("%d %b" + " %Y" * (not short or day.year != datetime.now(ISRAEL_TIME).year) + ", %H:%M" * (exact and not short))
    return ("" if short else "Posted ") + text if j["posted"] else ("updated " if short else "Updated ") + text


def alert(company, j, star):
    lines = [f"{'⭐' if star else '🔔'} <b>{html.escape(company)}</b>", link(j)]
    if j["where"]:
        lines.append("📍 " + html.escape(j["where"][:120]))
    lines.append("🗓 " + date_text(j)[0].upper() + date_text(j)[1:])
    return "\n".join(lines)


# ---------------------------------------------------------------- scanning
def key_of(row):
    """Name of a board in the state. Comeet boards have two address forms, so only the company number counts."""
    uid = re.search(r"(?:^|/)([0-9A-Fa-f]{2}\.[0-9A-Fa-f]{3})(?::|$)", row["board"]) if row["ats"] == "comeet" else None
    return f"{row['ats']}|{uid[1].upper() if uid else row['board']}"


def load_companies():
    """Rows of companies.csv that have a board. The same board listed under two names is read once."""
    with open(COMPANIES, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["ats"]]
    unknown = {r["ats"] for r in rows} - set(READERS)
    if unknown:
        raise SystemExit(f"companies.csv: unknown board type {sorted(unknown)}")
    return list({key_of(r): r for r in reversed(rows)}.values())[::-1]


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"boards": {}, "seen": {}, "sent": []}


def save_state(state):
    old = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")
    for id in [k for k, d in state["seen"].items() if d < old]:  # change it in place: scan() keeps using the same dictionary
        del state["seen"][id]
    del state["sent"][:-300]
    state["workday"] = dict(_plans)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, indent=0, sort_keys=True)
    os.replace(STATE + ".tmp", STATE)


def memory_id(key, j):
    """How a job is remembered. The saved state is public and many job numbers contain the title, so only a code is kept."""
    return hashlib.sha256(f"{key}|{j['id']}".encode()).hexdigest()[:24]


def read_all(rows):
    """Read all boards at once. Yields (row, jobs, error) as soon as each board answers."""
    _refusals.clear()
    rows = random.sample(rows, len(rows))  # if a shared site stops answering halfway, it is not always the same boards that miss out
    with cf.ThreadPoolExecutor(WORKERS) as pool, cf.ThreadPoolExecutor(PER_HOST) as slow:  # waiting for a shared site must not hold up the others
        waiting = {(slow if any(s in r["board"] for s in SHARED_SITES) else pool).submit(READERS[r["ats"]], r["board"]): r for r in rows}
        for done in cf.as_completed(waiting):
            try:
                yield waiting[done], done.result(), None
            except Exception as error:  # one broken board must never stop the others
                yield waiting[done], [], f"{type(error).__name__}: {error}"[:150]


def scan():
    state, now, today = load_state(), time.time(), datetime.now(timezone.utc).strftime("%Y-%m-%d")
    boards, seen = state["boards"], state["seen"]
    _plans.clear()
    _plans.update(state.get("workday", {}))
    rows = []
    for r in load_companies():
        gap = MIN_GAP_MINUTES.get(r["ats"], 0) * 60
        if now - boards.get(key_of(r), {}).get("read", state.get("tried", {}).get(key_of(r), 0)) >= gap - 30:
            rows.append(r)
    first_time, failed, sent = [], [], 0
    try:
        for r, jobs, error in read_all(rows):
            key = key_of(r)
            info = boards.get(key)
            if error:
                failed.append(key)
                if info:
                    info["fails"] = info.get("fails", 0) + 1
                    if r["ats"] in MIN_GAP_MINUTES:
                        info["read"] = int(now)  # a site that says "too many requests" is left alone for a while too
                else:
                    state.setdefault("never", {})[key] = error
                    if r["ats"] in MIN_GAP_MINUTES:
                        state.setdefault("tried", {})[key] = int(now)
                continue
            state.setdefault("never", {}).pop(key, None)
            state.setdefault("tried", {}).pop(key, None)
            wanted = [(grade(j), j) for j in jobs if j["url"].startswith("https://")]
            wanted = [(g, j) for g, j in wanted if g]
            if info is None:  # first look at this company: its open jobs go into one list at the end
                first_time.append((key, r["name"], wanted))
                continue
            info["fails"] = 0
            if r["ats"] in MIN_GAP_MINUTES:
                info["read"] = int(now)
            told = set()  # two openings with the same title and place, published together, are one alert
            for g, j in wanted:
                id, same = memory_id(key, j), (j["title"], j["where"])
                if id not in seen and same not in told:
                    telegram(alert(r["name"], look_up_date(j), g == 2))
                    sent += 1
                    told.add(same)
                    state["sent"].append(int(now))
                    seen[id] = today
                    save_state(state)  # at once: a run that is stopped halfway must not repeat this alert
                seen[id] = today  # only after Telegram accepted it, so a failed message is tried again
        if first_time:
            found = sorted(((-g, name.lower(), name, j, memory_id(key, j)) for key, name, w in first_time for g, j in w), key=lambda x: x[:2])
            found = [x for x in found if x[4] not in seen]  # already sent in a list that was cut off halfway
            with cf.ThreadPoolExecutor(PER_HOST) as pool:
                list(pool.map(look_up_date, [x[3] for x in found]))
            head = f"📋 <b>{len(found)} student jobs already open</b> at {len(first_time)} newly added companies\n"
            for start in range(0, len(found), 10):  # each part is remembered as soon as Telegram accepted it
                part = found[start:start + 10]
                telegram("\n".join([head] * (start == 0) + [f"{'⭐' if g == -2 else '▫️'} <b>{html.escape(name)}</b>: {link(j)} · {date_text(j, short=True)}" for g, _, name, j, _ in part]))
                seen.update({id: today for *_, id in part})
                save_state(state)
            for key, _, w in first_time:
                boards[key] = {"fails": 0}
        summary(state, rows, failed)
    finally:
        if len(failed) < len(rows):  # if nothing answered, the internet connection is the problem: record nothing
            save_state(state)
    print(f"{datetime.now(ISRAEL_TIME):%H:%M:%S} read {len(rows) - len(failed)} of {len(rows)} boards in {time.time() - now:.0f}s, sent {sent}")


def summary(state, rows, failed):
    """Once a day: proof that the bot is alive, and which boards stopped working."""
    local = datetime.now(ISRAEL_TIME)
    if local.hour < SUMMARY_HOUR or state.get("summary") == local.strftime("%Y-%m-%d") or len(failed) == len(rows):
        return
    names = {key_of(r): r["name"] for r in load_companies()}
    broken = sorted(names[k] for k, b in state["boards"].items() if b.get("fails", 0) >= 20 and k in names)
    broken += sorted(names[k] for k in state.get("never", {}) if k in names)
    day = sum(t > time.time() - 86400 for t in state["sent"])
    lines = [f"✅ Bot is running: {len(names) - len(broken)} of {len(names)} boards working, {day} alerts in the last 24 hours."]
    if broken:
        lines.append(f"⚠️ Not working ({len(broken)}): " + html.escape(", ".join(broken))[:3000])
    telegram_lines(lines, silent=True)
    state["summary"] = local.strftime("%Y-%m-%d")


def check():
    good = total = israel = 0
    student = []
    for r, jobs, error in sorted(read_all(load_companies()), key=lambda x: (x[2] is not None, x[0]["name"].lower())):
        if error:
            print(f"FAIL  {r['name']:<32} {r['ats']:<15} {error}")
            continue
        here = [j for j in jobs if in_israel(j)]
        picked = [j for j in jobs if grade(j)]
        good, total, israel = good + 1, total + len(jobs), israel + len(here)
        student += [(grade(j), r["name"], j) for j in picked]
        print(f"ok    {r['name']:<32} {r['ats']:<15} {len(jobs):>5} jobs {len(here):>4} in Israel {len(picked):>3} student")
    print(f"\n{good} boards work: {total} jobs, {israel} in Israel, {len(student)} student jobs\n")
    if os.environ.get("GITHUB_ACTIONS"):  # the logs there are public: no job titles
        return
    for g, name, j in sorted(student, key=lambda x: (-x[0], x[1].lower())):
        print("*" if g == 2 else " ", name, "|", j["title"], "|", j["where"], "|", j["url"])


def load_env_file():
    """For running on your own computer: read KEY=value lines from a file called .env next to this one."""
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                key, equals, value = line.strip().partition("=")
                if equals and not key.startswith("#"):
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Hebrew titles in a Windows console
    load_env_file()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "test":
        telegram("👋 Your student job bot can reach you.")
        print("sent")
    elif command == "check":
        check()
    elif command == "scan":
        scan()
    elif command == "loop":
        while True:
            started = time.time()
            try:
                scan()
            except Exception as error:
                print("scan failed:", error)
            time.sleep(max(5, SCAN_EVERY_MINUTES * 60 - (time.time() - started)))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
