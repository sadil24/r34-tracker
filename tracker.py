#!/usr/bin/env python3
"""Daily R34 GT-R listing tracker: scrape -> dedupe -> log -> stats -> dashboard."""
import csv, json, re, hashlib, statistics, time, unicodedata, datetime as dt
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs, unquote
from urllib import robotparser
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text())
DATA, DOCS = ROOT / "data", ROOT / "docs"
UA = CFG["user_agent"]
TODAY = dt.date.today().isoformat()
B, A = r"(?<![a-z0-9])", r"(?![a-z0-9])"   # word edges that also work next to Japanese text

PRICE_RE = re.compile(r"(¥|JPY|US\$|USD|A\$|AU\$|\$|€|£)\s?([\d,]{4,})|([\d,]{4,})\s?(円|JPY|USD)", re.I)
CUR = {"¥": "JPY", "JPY": "JPY", "円": "JPY", "$": "USD", "US$": "USD", "USD": "USD",
       "€": "EUR", "£": "GBP", "A$": "AUD", "AU$": "AUD"}
SEP = r"[\s\-_.⋅·•]?"
MSPEC, VSPEC = r"m" + SEP + r"spec", r"v" + SEP + r"spec"
NUR = r"n(?:ue|u|ü)r"
NUR_M = MSPEC + r".{0,12}" + NUR + r"|" + NUR + r".{0,12}" + MSPEC + r"|mスペック.{0,12}ニュル|ニュル.{0,12}mスペック"
VARIANTS = [  # first match wins; English and Japanese
    ("Z-tune", r"z-?tune|zチューン"),
    ("N1", B + r"n1" + A),
    ("M-Spec Nür", NUR_M),
    ("V-Spec II Nür", B + r"n(?:ue|u|ü)r|ニュル"),
    ("M-Spec", MSPEC + "|mスペック"),
    ("V-Spec II", r"(" + VSPEC + r"|vスペック)[\s\-_]?(ii|2)(?!\d)"),
    ("V-Spec", VSPEC + "|vスペック"),
]
COLORS = [
    ("Midnight Purple III", r"(midnight purple|ミッドナイトパープル)\s?(iii|3)(?!\d)|" + B + r"lx0" + A),
    ("Midnight Purple II", r"(midnight purple|ミッドナイトパープル)\s?(ii|2)(?!\d)|" + B + r"lv4" + A),
    ("Midnight Purple", r"midnight purple|ミッドナイトパープル"),
    ("Millennium Jade", r"mill?enn?ium jade|ミレニアムジェイド|" + B + r"(jw0|mj)" + A),
    ("Lightning Yellow", r"lightning yellow|ライトニングイエロー|" + B + r"ev1" + A),
    ("Active Red", r"active red|アクティブレッド|" + B + r"ar2" + A),
    ("Silica Breath", r"silica (breath|brass)|シリカブレス|" + B + r"ey0" + A),
    ("Bayside Blue", r"bay\s?side blue|ベイサイドブルー|" + B + r"tv2" + A),
]
FIELDS = ["id", "source", "sources", "title", "url", "urls", "chassis", "variant", "color",
          "price_usd", "first_seen", "last_seen", "status"]


def norm(s):
    return unicodedata.normalize("NFKC", s or "")


def parse_price(text):
    m = re.search(r"([\d,.]+)\s?万円", text)  # 3,800万円 = 38,000,000 yen
    if m:
        try:
            usd = round(float(m.group(1).replace(",", "")) * 10000 * CFG["fx_to_usd"]["JPY"])
            if usd >= CFG["min_price_usd"]:
                return usd
        except ValueError:
            pass
    for m in PRICE_RE.finditer(text):
        cur = CUR.get((m.group(1) or m.group(4)).upper(), "USD")
        usd = round(int((m.group(2) or m.group(3)).replace(",", "")) * CFG["fx_to_usd"][cur])
        if usd >= CFG["min_price_usd"]:
            return usd
    return None


def is_gtr(t):
    t = t.lower()
    if re.search(r"gt-?t(?![a-z])|replica|diecast|model car|1/\d+|body kit|ミニカー|プラモ", t):
        return False
    return bool(re.search(r"bnr34", t)
                or (re.search(B + r"r34" + A, t) and re.search(r"gt-?r", t))
                or (re.search(r"スカイライン", t) and re.search(r"gt-?r", t) and re.search(r"(?<!\d)34(?!\d)", t))
                # only the R34 GT-R was built in 1999-2002, so "Skyline GT-R" + that year is enough
                or (re.search(r"skyline", t) and re.search(r"gt-?r", t)
                    and re.search(r"(?<!\d)(1999|2000|2001|2002)(?!\d)", t)
                    and not re.search(r"bcnr33|bnr32|" + B + r"r3[235]" + A, t)))


def tag(text, table, default):
    for name, rx in table:
        if re.search(rx, text, re.I):
            return name
    return default


def find_chassis(text, unique=False):
    found = set(re.findall(r"bnr34[\s\-_#:]*(\d{6})", text, re.I))
    if unique:
        return found.pop() if len(found) == 1 else ""
    return min(found) if found else ""


_robots = {}
def allowed(url):
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"

    if base not in _robots:
        rp = robotparser.RobotFileParser()

        try:
            robots_url = base + "/robots.txt"

            r = requests.get(
                robots_url,
                headers={"User-Agent": UA},
                timeout=15
            )

            print(
                f"[ROBOTS] {base} "
                f"HTTP={r.status_code} "
                f"FINAL_URL={r.url}"
            )

            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                print(
                    f"[ROBOTS_WARNING] {base} "
                    f"Could not retrieve robots.txt successfully"
                )
                rp.parse([])

        except requests.exceptions.RequestException as e:
            print(
                f"[ROBOTS_ERROR] {base} "
                f"{type(e).__name__}: {e}"
            )
            rp.parse([])

        _robots[base] = rp

    permitted = _robots[base].can_fetch(UA, url)

    print(
        f"[ROBOTS_CHECK] {url} "
        f"ALLOWED={permitted}"
    )

    return permitted


ddef get(url):

    print(f"\n[REQUEST_START] {url}")

    if not allowed(url):
        print(f"[ROBOTS_DISALLOWED] {url}")
        return None

    time.sleep(CFG["delay_seconds"])

    try:
        start = time.monotonic()

        r = requests.get(
            url,
            headers={
                "User-Agent": UA,
                "Accept-Language": "en,ja;q=0.8"
            },
            timeout=30
        )

        elapsed = round(time.monotonic() - start, 2)

        print(
            f"[HTTP_RESPONSE] "
            f"STATUS={r.status_code} "
            f"TIME={elapsed}s "
            f"FINAL_URL={r.url} "
            f"CONTENT_TYPE={r.headers.get('Content-Type', 'unknown')} "
            f"BYTES={len(r.content)}"
        )

        if r.status_code != 200:
            print(
                f"[HTTP_ERROR] "
                f"STATUS={r.status_code} "
                f"URL={url}"
            )
            return None

        content_type = r.headers.get(
            "Content-Type", ""
        ).lower()

        if "html" not in content_type:
            print(
                f"[CONTENT_WARNING] "
                f"Unexpected content type: {content_type}"
            )

        r.encoding = (
            r.apparent_encoding
            if r.encoding in (None, "ISO-8859-1")
            else r.encoding
        )

        print(f"[REQUEST_SUCCESS] {url}")

        return r.text

    except requests.exceptions.Timeout as e:
        print(f"[TIMEOUT] {url}: {e}")

    except requests.exceptions.ConnectionError as e:
        print(f"[CONNECTION_ERROR] {url}: {e}")

    except requests.exceptions.RequestException as e:
        print(
            f"[REQUEST_ERROR] "
            f"{type(e).__name__}: {e}"
        )

    return None


def canon(u):
    return u.split("#")[0]


def shape(u):
    p = urlparse(u)
    segs = [x for x in p.path.split("/") if x]
    return (p.netloc, tuple(segs[:-1]), tuple(sorted(parse_qs(p.query))))


def cards(soup, selector, page_url):
    """Yield (card element, main link, url). A card grows from a link until it would
    contain a link to a *different* listing (same URL pattern, different address)."""
    if selector:
        for el in soup.select(selector):
            a = el.find("a", href=True)
            if a:
                yield el, a, canon(urljoin(page_url, a["href"]))
        return
    info = {}
    for a in soup.find_all("a", href=True):
        h = a["href"].strip()
        if h and not h.startswith(("#", "javascript:", "mailto:", "tel:")):
            u = canon(urljoin(page_url, h)); info[id(a)] = (u, shape(u))

    def has_peer(node, u, sh):
        return any(id(x) in info and info[id(x)][0] != u and info[id(x)][1] == sh
                   for x in node.find_all("a", href=True))

    patterns = {}
    for u, sh in info.values():
        patterns.setdefault(sh, set()).add(u)
    seen = set()
    for a in soup.find_all("a", href=True):
        if id(a) not in info:
            continue
        u, sh = info[id(a)]
        # a one-off link (e.g. "Dealer", "Contact") is not a listing unless it clearly names an R34
        if len(patterns[sh]) < 2 and not is_gtr(norm(a.get_text(" ", strip=True)) + " " + norm(unquote(u))):
            continue
        node = a
        while node.parent and len(node.parent.get_text(" ", strip=True)) < 1200 \
                and not has_peer(node.parent, u, sh):
            node = node.parent
        if id(node) in seen:
            continue
        seen.add(id(node))
        same = [x for x in node.find_all("a", href=True) if id(x) in info and info[id(x)][1] == sh] or [a]
        best = max(same, key=lambda x: len(x.get_text(strip=True)))
        yield node, best, info[id(best)][0]


def parse_page(html, page_url, src):
    out = []
    for card, a, u in cards(BeautifulSoup(html, "html.parser"), src.get("item"), page_url):
        text = norm(card.get_text(" ", strip=True))
        link_text = norm(a.get_text(" ", strip=True))
        slug = norm(unquote(urlparse(u).path.rsplit("/", 1)[-1]))
        ident = f"{link_text} {slug}"
        other_model = re.search(r"bcnr33|bnr32|" + B + r"r3[235]" + A, ident, re.I) and \
            not re.search(r"bnr34|" + B + r"r34" + A, ident, re.I)
        blob = f"{text} {slug}"
        if other_model or not is_gtr(blob) or re.search(r"\bsold\b|売約済", text, re.I):
            continue
        out.append({"source": src["name"], "url": u,
                    "title": (link_text if len(link_text) >= 20 else text)[:140],
                    "variant": tag(blob, VARIANTS, "GT-R"), "color": tag(blob, COLORS, ""),
                    "chassis": find_chassis(blob), "price_usd": parse_price(text)})
    return out


def page_urls(src):
    base = src["url"]
    for i in range(1, int(src.get("pages", 1)) + 1):
        if "{n}" in base:
            yield base.replace("{n}", str(i))
        elif i == 1:
            yield base
        else:
            yield f"{base}{'&' if '?' in base else '?'}{src.get('page_param', 'page')}={i}"


def scrape(src):
    out, got_page = {}, False
    for url in page_urls(src):
        html = get(url)
        if html is None:
            if not got_page:
                return None          # first page failed: treat the source as down
            break
        got_page = True
        new = [it for it in parse_page(html, url, src) if it["url"] not in out]
        if not new:
            break                    # ran out of pages
        out.update({it["url"]: it for it in new})
    return list(out.values())


def to_usd(amount, cur):
    rate = CFG["fx_to_usd"].get(str(cur).upper())
    usd = round(float(str(amount).replace(",", "")) * rate) if rate else None
    return usd if usd and usd >= CFG["min_price_usd"] else None


def detail_price(html):
    """Price from a listing's own page: structured data first, then page text."""
    soup = BeautifulSoup(html, "html.parser")
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except Exception:
            continue
        for node in (data if isinstance(data, list) else [data]):
            for n in (node.get("@graph", [node]) if isinstance(node, dict) else []):
                offers = n.get("offers") if isinstance(n, dict) else None
                for o in (offers if isinstance(offers, list) else [offers] if offers else []):
                    if isinstance(o, dict) and (o.get("price") or o.get("lowPrice")):
                        try:
                            p = to_usd(o.get("price") or o.get("lowPrice"), o.get("priceCurrency", "USD"))
                        except (ValueError, TypeError):
                            p = None
                        if p:
                            return p
    amt = soup.find("meta", property=re.compile(r"(product|og):price:amount"))
    cur = soup.find("meta", property=re.compile(r"(product|og):price:currency"))
    if amt and amt.get("content"):
        try:
            p = to_usd(amt["content"], cur["content"] if cur else "USD")
            if p:
                return p
        except ValueError:
            pass
    text = norm(soup.get_text(" ", strip=True))
    m = re.search(r"(price|価格)[^\d$¥€£]{0,25}", text, re.I)
    return (parse_price(text[m.end() - 1:m.end() + 40]) if m else None) or parse_price(text)


def fill_missing_prices(found, known):
    budget = CFG.get("max_detail_fetches", 150)
    for items in found.values():
        for it in items or []:
            if it["price_usd"]:
                continue
            if known.get(it["url"]):
                it["price_usd"] = int(known[it["url"]]); continue
            if budget <= 0:
                continue
            html = get(it["url"]); budget -= 1
            if html:
                it["price_usd"] = detail_price(html)
                it["chassis"] = it["chassis"] or find_chassis(norm(html), unique=True)
                print(f"  detail page: {it['title'][:50]} -> {it['price_usd']}")


def read_csv(path):
    return list(csv.DictReader(open(path, encoding="utf-8"))) if path.exists() else []


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore"); w.writeheader(); w.writerows(rows)


def listing_id(it):
    return hashlib.sha1((("BNR34-" + it["chassis"]) if it["chassis"] else it["url"]).encode()).hexdigest()[:12]


def update(found):
    rows = {r["id"]: r for r in read_csv(DATA / "listings.csv")}
    for r in rows.values():  # upgrade rows saved by older versions
        r["sources"] = r.get("sources") or (r.get("source", "") if r.get("status") == "active" else "")
        r["urls"] = r.get("urls") or r.get("url", "")
        r["chassis"] = r.get("chassis") or ""
    hist = {(h["date"], h["id"]): h for h in read_csv(DATA / "price_history.csv")}
    ok = {n for n, items in found.items() if items is not None}
    seen, new_ids = {}, []
    for name, items in found.items():
        for it in items or []:
            lid = listing_id(it)
            seen.setdefault(lid, set()).add(name)
            if lid not in rows:
                rows[lid] = {"id": lid, "first_seen": TODAY, "sources": "", "urls": "", "price_usd": "",
                             "source": name, "url": it["url"], "title": it["title"], "chassis": "", "color": "", "variant": ""}
                new_ids.append(lid)
            r = rows[lid]
            r["urls"] = " ".join(sorted(set(r["urls"].split()) | {it["url"]}))
            r["chassis"] = it["chassis"] or r["chassis"]
            r["color"] = it["color"] or r.get("color", "")
            if it["variant"] != "GT-R" or not r.get("variant"):
                r["variant"] = it["variant"]
            if it["price_usd"]:
                r["price_usd"] = it["price_usd"]
                hist[(TODAY, lid)] = {"date": TODAY, "id": lid, "price_usd": it["price_usd"]}
    for r in rows.values():
        # keep sources that failed today untouched; refresh the ones that worked
        cur = {s for s in r["sources"].split(";") if s and s not in ok} | seen.get(r["id"], set())
        r["sources"] = ";".join(sorted(cur))
        r["status"] = "active" if cur else "gone"
        if r["id"] in seen:
            r["last_seen"] = TODAY
    write_csv(DATA / "listings.csv", list(rows.values()), FIELDS)
    write_csv(DATA / "price_history.csv", list(hist.values()), ["date", "id", "price_usd"])
    return rows, new_ids


def daily_stats(rows):
    stats = [s for s in read_csv(DATA / "daily_stats.csv") if s["date"] != TODAY]
    groups = {}
    for r in rows.values():
        if r["status"] == "active" and r.get("price_usd"):
            for g in (r["variant"], "ALL"):
                groups.setdefault(g, []).append(int(r["price_usd"]))
    for g, ps in sorted(groups.items()):
        stats.append({"date": TODAY, "variant": g, "count": len(ps),
                      "median": round(statistics.median(ps)), "mean": round(statistics.mean(ps))})
    write_csv(DATA / "daily_stats.csv", stats, ["date", "variant", "count", "median", "mean"])
    return stats


def coverage(found):
    today = []
    for name, items in found.items():
        today.append({"date": TODAY, "source": name,
                      "found": len(items or []), "priced": sum(1 for i in items or [] if i["price_usd"]),
                      "status": "FAILED" if items is None else "EMPTY" if not items else "ok"})
    old = [c for c in read_csv(DATA / "coverage.csv") if c["date"] != TODAY]
    write_csv(DATA / "coverage.csv", old + today, ["date", "source", "found", "priced", "status"])
    return today


def verdict(r):
    ref, p = CFG["reference_usd"].get(r["variant"]), r.get("price_usd")
    if not p:
        return "no price"
    if not ref:
        return ""
    p = int(p)
    return "below range" if p < ref[0] * 0.85 else "low end" if p < ref[0] else \
           "above range" if p > ref[1] * 1.15 else "high end" if p > ref[1] else "in range"


def build_dashboard(rows, new_ids, stats, cov):
    listings = [{**r, "is_new": r["id"] in new_ids or r["first_seen"] == TODAY, "verdict": verdict(r)}
                for r in rows.values() if r["status"] == "active"]
    html = (ROOT / "dashboard_template.html").read_text(encoding="utf-8")
    payload = json.dumps({"today": TODAY, "listings": listings, "stats": stats, "coverage": cov})
    (DOCS / "index.html").write_text(html.replace("__DATA__", payload.replace("</", "<\\/")), encoding="utf-8")


def main():
    DATA.mkdir(exist_ok=True); DOCS.mkdir(exist_ok=True)
    found = {}
    for src in CFG["sources"]:
        if not src.get("enabled") or src["url"].startswith("PASTE"):
            continue
        print(f"Scraping {src['name']}")
        found[src["name"]] = scrape(src)
        print(f"  -> {'FAILED' if found[src['name']] is None else len(found[src['name']])} listings")
    known = {}
    for r in read_csv(DATA / "listings.csv"):
        for u in (r.get("urls") or r.get("url", "")).split():
            known[u] = r.get("price_usd")
    fill_missing_prices(found, known)
    rows, new_ids = update(found)
    stats = daily_stats(rows)
    build_dashboard(rows, new_ids, stats, coverage(found))
    print(f"Done. {sum(r['status'] == 'active' for r in rows.values())} active, {len(new_ids)} new today.")


if __name__ == "__main__":
    main()
