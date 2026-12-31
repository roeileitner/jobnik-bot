"""Reads a dedicated mailbox for job alert emails (LinkedIn, Workday, and other closed career sites).

Python standard library only (imaplib + email). Inactive unless MAIL_USER and MAIL_PASS are set in the environment
(on the server: /etc/jobnik.env):
    MAIL_USER      email address / IMAP username of the dedicated job-alerts mailbox
    MAIL_PASS      IMAP password or app password (never commit or share)
    MAIL_HOST      IMAP server (default: imap.gmail.com)
    MAIL_PORT      IMAP SSL port (default: 993)
    MAIL_FOLDER    mailbox folder to read (default: INBOX)
"""
import email
import email.header
import email.utils
import html
import imaplib
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import bot

TIMEOUT = 20
MAX_MESSAGES = 50
FIRST_LOOKBACK_HOURS = 24

# Anchor text that is a button or navigation link, never a job title
SKIP_LINK_TEXT = re.compile(
    r"^(?:view(?: job| all| more| in browser)?|apply(?: now)?|see (?:all|more)(?: jobs)?|learn more|read more|"
    r"manage(?: alerts?)?|unsubscribe|help|privacy|settings|click here|here|open|details|job alert|my jobs|"
    r"edit alert|create alert|sign in|log ?in|linkedin|workday|https?://.*)$",
    re.I,
)
SKIP_URL = re.compile(
    r"unsubscribe|opt[-_]?out|preferences|settings|privacy|terms|help\.|support\.|feedback|manage[-_]?alert|"
    r"linkedin\.com/(?:comm/)?(?:mynetwork|feed|messaging|notifications|psettings|help|legal|e/v2)|"
    r"mailto:|javascript:",
    re.I,
)
LINKEDIN_NOISE = re.compile(
    r"^(?:actively recruiting|easy apply|be an early applicant|promoted|view job|apply|save|dismiss|"
    r"\d+ (?:school )?alumni|\d+ connections?|top applicant|your profile matches|fast growing|"
    r"company alumni|hiring multiple|response time|new)$",
    re.I,
)
COMPANY_SUFFIX = re.compile(
    r"\s*(?:,?\s*\b(?:inc\.?|ltd\.?|llc|corp\.?|corporation|co\.?|limited|gmbh|plc|israel|international|group|holdings))\s*$",
    re.I,
)


def configured():
    return bool(os.environ.get("MAIL_USER") and os.environ.get("MAIL_PASS"))


def decode_header_text(value):
    if not value:
        return ""
    parts = []
    for chunk, charset in email.header.decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", "replace"))
        else:
            parts.append(chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def message_date(msg):
    raw = msg.get("Date")
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def message_bodies(msg):
    """Return (html_text, plain_text) from an email.message.Message."""
    html_parts, plain_parts = [], []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            if ctype not in ("text/html", "text/plain"):
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
            (html_parts if ctype == "text/html" else plain_parts).append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            text = payload.decode(msg.get_content_charset() or "utf-8", "replace")
            (html_parts if msg.get_content_type() == "text/html" else plain_parts).append(text)
    return "\n".join(html_parts), "\n".join(plain_parts)


class _BlockParser(HTMLParser):
    """Flattens HTML into a sequence of ('link', href, text) and ('text', line) tokens in reading order."""

    BLOCKS = {"p", "div", "tr", "td", "th", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "hr"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self._skip = 0
        self._href = None
        self._buf = []

    def _flush(self):
        raw = "".join(self._buf)
        self._buf.clear()
        if self._href is not None:
            lines = [re.sub(r"[\s\u00a0\u200b\ufeff]+", " ", ln).strip() for ln in raw.splitlines()]
            lines = [ln for ln in lines if ln]
            self.items.append(("link", self._href, lines[0] if lines else ""))
            for extra in lines[1:]:
                self.items.append(("text", "", extra))
        else:
            text = re.sub(r"[\s\u00a0\u200b\ufeff]+", " ", raw).strip()
            if text:
                self.items.append(("text", "", text))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "a":
            self._flush()
            self._href = dict(attrs).get("href") or ""
        elif tag in self.BLOCKS:
            if self._href is None:
                self._flush()
            else:
                self._buf.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if tag == "a":
            self._flush()
            self._href = None
        elif tag in self.BLOCKS:
            if self._href is None:
                self._flush()
            else:
                self._buf.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self._buf.append(data)


def html_tokens(page):
    parser = _BlockParser()
    parser.feed(page)
    parser.close()
    parser._flush()
    return parser.items


# ---------------------------------------------------------------- company name normalization
def all_companies():
    """All rows from companies.csv, including companies without a scraped board."""
    import csv
    try:
        with open(bot.COMPANIES, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def company_index(rows):
    """Build lookup tables from companies.csv so email alerts map cleanly to known company names (for /mute)."""
    by_workday, by_domain, by_name = {}, {}, {}
    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        by_name[clean_company_key(name)] = name
        site = (r.get("site") or "").strip().lower().removeprefix("www.")
        if site:
            by_domain[site] = name
        if r.get("ats") == "workday" and r.get("board"):
            parts = r["board"].split("/")
            if len(parts) >= 2:
                by_workday[parts[0].lower()] = name
                by_workday[parts[1].lower()] = name
    return {"workday": by_workday, "domain": by_domain, "name": by_name}


def clean_company_key(name):
    text = re.sub(r"\s+", " ", (name or "").strip())
    for _ in range(2):
        text = COMPANY_SUFFIX.sub("", text).strip()
    return re.sub(r"[^a-z0-9\u0590-\u05ff]+", "", text.lower())


def match_company(raw, index, fallback=""):
    for candidate in (raw, fallback):
        if not candidate:
            continue
        key = clean_company_key(candidate)
        if key and key in index["name"]:
            return index["name"][key]
    return (raw or fallback or "Job Alert").strip()[:80]


# ---------------------------------------------------------------- URL helpers
def unwrap_url(url):
    """Extract an embedded target URL from common email tracking redirects if present."""
    url = html.unescape((url or "").strip())
    if not url.startswith("http"):
        return ""
    parsed = urllib.parse.urlsplit(url)
    params = urllib.parse.parse_qs(parsed.query)
    for key in ("url", "u", "target", "redirect", "dest", "destination", "link"):
        for val in params.get(key, []):
            if val.startswith("http"):
                return val
    return url


def clean_workday_url(url):
    """Return (host, tenant, canonical_path, clean_url) for a myworkdayjobs.com job link, or None."""
    url = unwrap_url(url)
    m = re.match(
        r"https?://(([\w-]+)(?:\.wd\d+)?\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)(/(?:job|details)/[^?#\s]+)",
        url,
        re.I,
    )
    if not m:
        return None
    host, tenant, site, path = m[1].lower(), m[2].lower(), m[3], m[4].rstrip("/")
    return host, tenant, f"/{site}{path}", f"https://{host}/{site}{path}"


def linkedin_job_id(url):
    url = unwrap_url(url)
    for pat in (
        r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)",
        r"linkedin\.com/[^?\s]*[?&]currentJobId=(\d+)",
    ):
        m = re.search(pat, url, re.I)
        if m:
            return m[1]
    return None


def linkedin_company_from_url(url):
    """Extract company slug from URLs like /jobs/view/physical-design-intern-at-marvell-4123456789."""
    url = unwrap_url(url)
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/[^/?#]+-at-([a-z0-9-]+)-\d+", url, re.I)
    return m[1].replace("-", " ").title() if m else ""


def title_from_workday_path(path):
    slug = path.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"[_-](?:JR|R|REQ)?\d[\w-]*$", "", slug)
    return urllib.parse.unquote(slug).replace("-", " ").replace("_", " ").strip()


def location_from_workday_path(path):
    parts = [p for p in path.split("/") if p]
    if "job" in parts:
        idx = parts.index("job")
        if idx + 1 < len(parts) - 1:
            return urllib.parse.unquote(parts[idx + 1]).replace("-", " ").strip()
    return ""


# ---------------------------------------------------------------- parsers
def parse_linkedin(subject, html_body, plain_body, index):
    """Extract jobs from a LinkedIn job alert email."""
    out = {}  # job_id -> (company, job_dict)
    email_in_israel = bool(bot.ISRAEL.search(subject))

    if html_body:
        tokens = html_tokens(html_body)
        for i, (kind, href, text) in enumerate(tokens):
            if kind != "link":
                continue
            jid = linkedin_job_id(href)
            if not jid:
                continue
            title = text.strip()
            if not title or len(title) < 4 or SKIP_LINK_TEXT.match(title):
                continue
            if jid in out and len(out[jid][1]["title"]) >= len(title):
                continue
            # Look ahead a few tokens (stopping at the next different job link) for company and location
            nearby = []
            for n_kind, n_href, n_text in tokens[i + 1:i + 12]:
                if n_kind == "link":
                    other_id = linkedin_job_id(n_href)
                    if other_id and other_id != jid:
                        break
                    if not n_text or SKIP_LINK_TEXT.match(n_text):
                        continue
                    nearby.append(n_text)
                elif n_text:
                    nearby.append(n_text)
            company, where = _extract_linkedin_meta(nearby, title)
            if not company:
                company = linkedin_company_from_url(href)
            company = match_company(company, index, "LinkedIn")
            israel = bool(bot.ISRAEL.search(where)) or (not where and email_in_israel)
            url = f"https://www.linkedin.com/jobs/view/{jid}/"
            out[jid] = (company, bot.job(jid, title, url, where, None, "", israel))

    if not out and plain_body:
        lines = [ln.strip() for ln in plain_body.splitlines() if ln.strip()]
        for i, line in enumerate(lines):
            urls = [u.rstrip(").,;>") for u in re.findall(r"https?://\S+", line)]
            matched = next(((u, linkedin_job_id(u)) for u in urls if linkedin_job_id(u)), None)
            if not matched or matched[1] in out:
                continue
            raw_url, jid = matched
            prev = [ln for ln in lines[max(0, i - 4):i] if "http://" not in ln and "https://" not in ln and not LINKEDIN_NOISE.match(ln)]
            if not prev:
                continue
            title = prev[0]
            company, where = _extract_linkedin_meta(prev[1:], title)
            if not company:
                company = linkedin_company_from_url(raw_url)
            company = match_company(company, index, "LinkedIn")
            israel = bool(bot.ISRAEL.search(where)) or (not where and email_in_israel)
            url = f"https://www.linkedin.com/jobs/view/{jid}/"
            out[jid] = (company, bot.job(jid, title, url, where, None, "", israel))

    return [("mail|linkedin", company, j) for company, j in out.values()]


def _extract_linkedin_meta(lines, title):
    cleaned = []
    for line in lines:
        line = re.sub(r"\s+", " ", line).strip(" ·•|-")
        if not line or line.lower() == title.lower() or LINKEDIN_NOISE.match(line) or SKIP_LINK_TEXT.match(line):
            continue
        cleaned.append(line)
    if not cleaned:
        return "", ""
    first = cleaned[0]
    for sep in (" · ", " • ", " - "):
        if sep in first:
            company, where = first.split(sep, 1)
            return company.strip(), where.strip()
    if bot.ISRAEL.search(first) and len(cleaned) == 1:
        return "", first
    company = first
    where = cleaned[1] if len(cleaned) > 1 else ""
    return company, where


def parse_workday(subject, sender_name, html_body, plain_body, index):
    """Extract jobs from a Workday job alert email."""
    out = {}  # canonical_id -> (company, job_dict)
    email_in_israel = bool(bot.ISRAEL.search(subject))
    # If the user named the Workday alert after Student/Intern (e.g. "Israel Intern"), trust Workday's job-type filter
    kind_hint = "student" if bot.STUDENT.search(subject) else ""

    if html_body:
        tokens = html_tokens(html_body)
        for i, (kind, href, text) in enumerate(tokens):
            if kind != "link":
                continue
            wd = clean_workday_url(href)
            if not wd:
                continue
            host, tenant, cpath, clean_url = wd
            cid = f"{host}{cpath}"
            title = text.strip()
            if not title or len(title) < 4 or SKIP_LINK_TEXT.match(title):
                title = title_from_workday_path(cpath)
            if not title:
                continue
            if cid in out and len(out[cid][1]["title"]) >= len(title):
                continue
            where = location_from_workday_path(cpath)
            for n_kind, n_href, n_text in tokens[i + 1:i + 6]:
                if n_kind == "link" and clean_workday_url(n_href):
                    break
                if n_text and bot.ISRAEL.search(n_text) and len(n_text) < 120:
                    where = n_text
                    break
            company = index["workday"].get(host) or index["workday"].get(tenant) or match_company(sender_name, index, tenant.title())
            israel = bool(bot.ISRAEL.search(where)) or (not where and email_in_israel)
            out[cid] = (company, bot.job(cid, title, clean_url, where, None, kind_hint, israel))

    if not out and plain_body:
        lines = [ln.strip() for ln in plain_body.splitlines() if ln.strip()]
        for i, line in enumerate(lines):
            for match in re.findall(r"https?://\S+", line):
                wd = clean_workday_url(match.rstrip(").,;>"))
                if not wd:
                    continue
                host, tenant, cpath, clean_url = wd
                cid = f"{host}{cpath}"
                if cid in out:
                    continue
                prev = lines[i - 1] if i > 0 and not lines[i - 1].startswith("http") else ""
                title = prev if prev and len(prev) >= 4 and not SKIP_LINK_TEXT.match(prev) else title_from_workday_path(cpath)
                where = location_from_workday_path(cpath)
                for adj in lines[max(0, i - 2):min(len(lines), i + 3)]:
                    if adj != title and not adj.startswith("http") and bot.ISRAEL.search(adj) and len(adj) < 120:
                        where = adj
                        break
                company = index["workday"].get(host) or index["workday"].get(tenant) or match_company(sender_name, index, tenant.title())
                israel = bool(bot.ISRAEL.search(where)) or (not where and email_in_israel)
                out[cid] = (company, bot.job(cid, title, clean_url, where, None, kind_hint, israel))

    return [("mail|workday", company, j) for company, j in out.values()]


GENERALIST_MAIL = ("drushim.co.il", "alljobs.co.il", "indeed.com", "glassdoor.com", "jobmaster.co.il")


def relative_date(lines, ref_dt):
    """Extrapolate a job's posting date from relative text like 'Just posted', '1 day ago', '3 days ago', '2 hours ago'."""
    if not ref_dt:
        return None
    for text in lines:
        if "+" in text:  # e.g. "30+ days ago" is not an exact opening date
            continue
        if re.search(r"\b(?:just posted|today)\b|היום|פורסם כעת", text, re.I):
            return ref_dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        if re.search(r"\byesterday\b|אתמול|לפני יום\b", text, re.I):
            return (ref_dt.astimezone(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        m = re.search(r"\b(\d+)\s+days?\s+ago\b|לפני\s+(\d+)\s+ימים", text, re.I)
        if m:
            days = int(m[1] or m[2])
            return (ref_dt.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        m = re.search(r"\b(\d+)\s+hours?\s+ago\b|לפני\s+(\d+)\s+שעות", text, re.I)
        if m:
            hours = int(m[1] or m[2])
            return (ref_dt.astimezone(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0)
    return None


def parse_generic(subject, sender_name, sender_addr, html_body, mail_dt, index):
    """Fallback for job alert emails from other closed companies (Meta, IAI, Rafael, AMD, etc.) and generalist boards."""
    if not html_body:
        return []
    domain = sender_addr.rsplit("@", 1)[-1].lower() if "@" in sender_addr else ""
    base_domain = ".".join(domain.split(".")[-2:]) if domain.count(".") >= 1 else domain
    generalist = any(domain == g or domain.endswith("." + g) for g in GENERALIST_MAIL)
    default_company = index["domain"].get(domain) or index["domain"].get(base_domain) or match_company(sender_name, index, base_domain.split(".")[0].title())
    email_in_israel = bool(bot.ISRAEL.search(subject)) or domain.endswith(".co.il")

    out = {}
    tokens = html_tokens(html_body)
    for i, (kind, href, text) in enumerate(tokens):
        if kind != "link":
            continue
        url = unwrap_url(href)
        if not url.startswith("https://") or SKIP_URL.search(url):
            continue
        title = text.strip()
        if not title or len(title) < 6 or len(title) > 180 or SKIP_LINK_TEXT.match(title) or not bot.STUDENT.search(title):
            continue
        nearby = []
        for n_kind, _, n_text in tokens[i + 1:i + 10]:
            if n_kind == "link":
                break
            if n_text:
                nearby.append(n_text)
        company, where = default_company, ""
        if "linkedin.com" in domain:
            li_company, li_where = _extract_linkedin_meta(nearby, title)
            if li_company:
                company = match_company(li_company, index, default_company)
            if li_where:
                where = li_where
        elif generalist and nearby:
            for sep in (" - ", " · ", " • "):
                if sep in nearby[0]:
                    c_part, w_part = nearby[0].split(sep, 1)
                    if c_part.strip() and len(c_part.strip()) < 80:
                        company = match_company(c_part.strip(), index, default_company)
                        where = w_part.strip()
                        break
        if not where:
            for n_text in nearby:
                if bot.ISRAEL.search(n_text) and len(n_text) < 120:
                    where = n_text
                    break
        posted = relative_date(nearby, mail_dt)
        israel = bool(bot.ISRAEL.search(where)) or (not where and email_in_israel)
        clean = url.split("#", 1)[0]
        j = bot.job(clean, title, clean, where, posted, "", israel)
        if generalist and bot.grade(j) < 2 and clean_company_key(company) not in index["name"]:
            continue
        out.setdefault(clean, (company, j))
    return [("mail|other", company, j) for company, j in out.values()]


def parse_email(raw_bytes, companies_rows=None):
    """Parse one raw RFC822 email into a list of (key, company, job_dict) tuples."""
    msg = email.message_from_bytes(raw_bytes)
    subject = decode_header_text(msg.get("Subject"))
    sender_name, sender_addr = email.utils.parseaddr(decode_header_text(msg.get("From")))
    mail_dt = message_date(msg)
    html_body, plain_body = message_bodies(msg)
    index = company_index(companies_rows or [])
    combined = (html_body + "\n" + plain_body)

    jobs = []
    if "linkedin.com" in sender_addr.lower() or "linkedin.com/" in combined.lower():
        jobs = parse_linkedin(subject, html_body, plain_body, index)
    if not jobs and ("myworkday" in sender_addr.lower() or "myworkdayjobs.com" in combined.lower()):
        jobs = parse_workday(subject, sender_name, html_body, plain_body, index)
    if not jobs:
        jobs = parse_generic(subject, sender_name, sender_addr, html_body, mail_dt, index)
    return jobs


# ---------------------------------------------------------------- IMAP polling
def fetch_new(state, companies_rows=None):
    """Connect over IMAP-SSL and return (jobs, new_state).

    state is a dict stored in SQLite meta: {"validity": str, "uid": int}.
    On the first run (or if UIDVALIDITY changes), only reads recent messages (last 24h, up to MAX_MESSAGES)
    so an existing mailbox does not flood old alerts.
    """
    host = os.environ.get("MAIL_HOST") or "imap.gmail.com"
    port = int(os.environ.get("MAIL_PORT") or 993)
    user = os.environ.get("MAIL_USER", "")
    password = os.environ.get("MAIL_PASS", "")
    folder = os.environ.get("MAIL_FOLDER") or "INBOX"
    if not (user and password):
        return [], state or {}

    state = dict(state or {})
    jobs = []
    with imaplib.IMAP4_SSL(host, port, timeout=TIMEOUT) as box:
        box.login(user, password)
        status, _ = box.select(folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"could not open folder {folder}")
        validity = (box.response("UIDVALIDITY")[1][0] or b"").decode("ascii", "replace")
        last_uid = int(state.get("uid", 0)) if state.get("validity") == validity else 0

        if last_uid > 0:
            typ, data = box.uid("search", None, f"UID {last_uid + 1}:*")
        else:
            since = (datetime.now(timezone.utc) - timedelta(hours=FIRST_LOOKBACK_HOURS)).strftime("%d-%b-%Y")
            typ, data = box.uid("search", None, f"SINCE {since}")
        if typ != "OK":
            raise RuntimeError("IMAP search failed")

        uids = [int(u) for u in (data[0] or b"").split() if u.isdigit()]
        uids = [u for u in uids if u > last_uid][-MAX_MESSAGES:]
        max_uid = last_uid
        for uid in uids:
            typ, fetched = box.uid("fetch", str(uid), "(RFC822)")
            if typ != "OK":
                continue
            raw = next((item[1] for item in fetched if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes)), None)
            if raw:
                jobs.extend(parse_email(raw, companies_rows))
            if uid > max_uid:
                max_uid = uid
        return jobs, {"validity": validity, "uid": max_uid}
