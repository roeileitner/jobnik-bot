"""Find the job board of every company in companies.csv that does not have one yet.

    python discover.py            all companies without a board (about 10-20 minutes)
    python discover.py Mint LILT  only these

For each company it looks for a link to a known job board on the company's own website, then tries the company's
name on the common job boards. A board counts only if it answers AND lists at least one job in Israel, because
another company abroad may use the same name. A board without a new job for over a year does not count either. Results are written into companies.csv; what was not found goes to
not_found.txt. To add a company, append a line with just its name (and website, if you know it): `Acme,,,acme.com`
"""
import concurrent.futures as cf
import csv
import html
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import bot

bot.TIMEOUT = 10
bot.LONGEST_DOWNLOAD = 20
PATIENCE = 90  # seconds for the website of one company
NOT_FOUND = os.environ.get("NOT_FOUND_FILE") or os.path.join(bot.HERE, "not_found.txt")
PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([\w-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("lever", r"jobs\.(?:eu\.)?lever\.co/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)"),
    ("recruitee", r"https?://([\w-]+)\.recruitee\.com"),
    ("workable", r"apply\.workable\.com/([\w-]+)"),
]
IGNORE = {"embed", "www", "api", "j", "js", "job", "jobs", "oneclick-ui", "careers"}
SUFFIX = r"[ .-]*(security|technologies|technology|ai|io|labs|systems|software|solutions|medical|robotics|digital|group|israel|ltd|inc)$"


def boards_in(page):
    """Every job board address that appears in a web page."""
    page = page.replace("\\/", "/").replace("&amp;", "&")
    found = []
    uid = re.search(r"(?:company|comeet)[-_]?uid[\"']?\s*[:=]\s*[\"']([0-9A-Fa-f]{2}\.[0-9A-Fa-f]{3})[\"']", page)
    token = re.search(r"(?:\b|_)token[\"']?\s*[:=]\s*[\"']([0-9A-F]{16,60})[\"']", page)
    if uid and token:
        found.append(("comeet", f"{uid[1]}:{token[1]}"))
    found += [("comeet", f"{u}:{t}") for u, t in re.findall(r"careers-api/2\.0/company/([0-9A-F]{2}\.[0-9A-F]{3})/positions\?token=([0-9A-F]{16,60})", page)]
    found += [("comeet", b) for b in re.findall(r"comeet\.com?/jobs/([\w.-]+/[0-9A-Fa-f]{2}\.[0-9A-Fa-f]{3})", page)]
    for host, tenant, site in re.findall(r"https://(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", page):
        found.append(("workday", f"{host}/{tenant}/{site}"))
    for host, site in re.findall(r"https://([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)", page):
        found.append(("oracle", f"{host}/{site}"))
    for ats, pattern in PATTERNS:
        for name in re.findall(pattern, page):
            if name.lower() not in IGNORE:
                eu = ats == "lever" and f"jobs.eu.lever.co/{name}" in page
                found.append((ats, "eu:" + name if eu else urllib.parse.unquote(name)))
    return list(dict.fromkeys(found))


def works(ats, board):
    try:
        jobs = bot.READERS[ats](board)
        dates = [j["posted"] for j in jobs if j["posted"]]
        if dates and max(dates) < datetime.now(timezone.utc) - timedelta(days=500):
            return False  # an old board the company no longer uses
        return any(bot.in_israel(j) for j in jobs)
    except Exception:
        return False


def page_or_nothing(url):
    try:
        return bot.download(url)
    except Exception:
        return ""


def find(row):
    name = row["name"].lower()
    short = re.sub(SUFFIX, "", name)
    joined, dashed, brief = re.sub(r"[^a-z0-9]", "", name), re.sub(r"[^a-z0-9]+", "-", name).strip("-"), re.sub(r"[^a-z0-9]", "", short)
    if not joined:
        return None
    # 1. the company's own website
    give_up = time.time() + PATIENCE
    sites = [row["site"]] if row["site"] else ([name.replace(" ", "")] if re.fullmatch(r"[\w -]+\.(ai|io|com|live)", name) else [])
    if not row["site"]:
        sites += [f"{joined}.{end}" for end in ("com", "ai", "io", "co.il")]
        if name.endswith("security"):
            sites.append(f"{brief}.security")
    for site in dict.fromkeys(sites):
        if time.time() > give_up:
            break
        home = page_or_nothing(f"https://{site}/") or page_or_nothing(f"https://www.{site}/")
        if not home:
            continue
        links = re.findall(r'href=["\']([^"\'#]*(?:career|jobs|join-us|positions)[^"\'#]*)["\']', home, re.I)
        links = [urllib.parse.urljoin(f"https://{site}/", u) for u in links]
        tried = set()
        pages = [home] + [page_or_nothing(u) for u in list(dict.fromkeys(links + [f"https://{site}/careers"]))[:4] if u.startswith("https://") and time.time() < give_up]
        # sites that show Comeet jobs in their own design name the board only on the page of a single job
        one_job = [urllib.parse.urljoin(f"https://{site}/", html.unescape(u)) for page in pages
                   for u in re.findall(r'href=["\']([^"\']*[/=][0-9A-F]{2}\.[0-9A-F]{3}\b[^"\']*)["\']', page) if "comeet.co" not in u]
        pages += [page_or_nothing(u) for u in one_job[:1] if u.startswith("https://")]
        for page in pages:
            for ats, board in boards_in(page)[:8]:
                if (ats, board) not in tried and works(ats, board):
                    return ats, board
                tried.add((ats, board))
    # 2. the company's name on the common job boards
    for slug in dict.fromkeys([joined, dashed] + ([brief] if len(brief) > 4 else [])):
        for ats in ("greenhouse", "ashby", "lever", "smartrecruiters"):
            if works(ats, slug):
                return ats, slug
    return None


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    only = {a.lower() for a in sys.argv[1:]}
    with open(bot.COMPANIES, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r.update({k: (r.get(k) or "").strip() for k in ("name", "ats", "board", "site")})
    todo = [r for r in rows if not r["ats"] and r["name"] and (not only or r["name"].lower() in only)]
    print(f"looking for {len(todo)} companies")
    missing = []
    with cf.ThreadPoolExecutor(int(os.environ.get("SEARCH_WORKERS") or 32)) as pool:
        waiting = {pool.submit(find, r): r for r in todo}
        for n, done in enumerate(cf.as_completed(waiting), 1):
            r = waiting[done]
            try:
                result = done.result()
            except Exception:
                result = None
            if result:
                r["ats"], r["board"] = result
                print(f"[{n}/{len(todo)}] {r['name']}: {result[0]} {result[1]}", flush=True)
            else:
                missing.append(r["name"])
    with open(bot.COMPANIES, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, ["name", "ats", "board", "site"], lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    if not only:
        with open(NOT_FOUND, "w", encoding="utf-8") as f:
            f.write("\n".join(sorted(missing, key=str.lower)) + "\n")
    print(f"found {len(todo) - len(missing)}, not found {len(missing)}")


if __name__ == "__main__":
    main()
