#!/usr/bin/env python3
"""Daily R34 GT-R listing tracker: scrape -> log -> stats -> dashboard."""
import csv, json, re, hashlib, statistics, time, datetime as dt
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib import robotparser
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text())
DATA, DOCS = ROOT / "data", ROOT / "docs"
UA = CFG["user_agent"]
TODAY = dt.date.today().isoformat()

PRICE_RE = re.compile(r"(¥|JPY|US\$|USD|A\$|AU\$|\$|€|£)\s?([\d,]{4,})|([\d,]{4,})\s?(円|JPY|USD)", re.I)
CUR = {"¥": "JPY", "JPY": "JPY", "円": "JPY", "$": "USD", "US$": "USD", "USD": "USD",
       "€": "EUR", "£": "GBP", "A$": "AUD", "AU$": "AUD"}
VARIANTS = [  # first match wins
    ("Z-tune", r"z-?tune"),
    ("N1", r"\bn1\b"),
    ("M-Spec Nür", r"m-?spec.{0,12}n[uü]r|n[uü]r.{0,12}m-?spec"),
    ("V-Spec II Nür", r"n[uü]r"),
    ("M-Spec", r"m-?spec"),
    ("V-Spec II", r"v-?spec\s?(ii|2)\b"),
    ("V-Spec", r"v-?spec"),
]
COLORS = [
    ("Midnight Purple III", r"midnight purple\s?(iii|3)|\blx0\b"),
    ("Midnight Purple II", r"midnight purple\s?(ii|2)|\blv4\b"),
    ("Midnight Purple", r"midnight purple"),
    ("Millennium Jade", r"mill?enn?ium jade|\bjw0\b"),
    ("Lightning Yellow", r"lightning yellow|\bev1\b"),
    ("Active Red", r"active red|\bar2\b"),
    ("Silica Breath", r"silica (breath|brass)|\bey0\b"),
    ("Bayside Blue", r"bay\s?side blue|\btv2\b"),
]
FIELDS = ["id", "source", "title", "url", "variant", "color", "price_usd",
          "first_seen", "last_seen", "status"]


def parse_price(text):
    m = re.search(r"([\d,.]+)\s?万円", text)  # e.g. 3,800万円 = 38,000,000 yen
    if m:
        usd = round(float(m.group(1).replace(",", "")) * 10000 * CFG["fx_to_usd"]["JPY"])
        if usd >= CFG["min_price_usd"]:
            return usd
    for m in PRICE_RE.finditer(text):
        cur = CUR.get((m.group(1) or m.group(4)).upper(), "USD")
        usd = round(int((m.group(2) or m.group(3)).replace(",", "")) * CFG["fx_to_usd"][cur])
        if usd >= CFG["min_price_usd"]:
            return usd
    return None


def is_gtr(t):
    t = t.lower()
    if re.search(r"gt-?t\b|replica|diecast|model car|1/\d+|body kit", t):
        return False
    return bool(re.search(r"bnr34", t) or (re.search(r"\br34\b", t) and re.search(r"gt-?r", t)))


def tag(text, table, default):
    for name, rx in table:
        if re.search(rx, text, re.I):
            return name
    return default


_robots = {}
def allowed(url):
    p = urlparse(url); base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        rp = robotparser.RobotFileParser()
        try:
            r = requests.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=15)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:
            rp.parse([])
        _robots[base] = rp
    return _robots[base].can_fetch(UA, url)


def get(url):
    if not allowed(url):
        print(f"  robots.txt disallows {url}; skipped"); return None
    time.sleep(CFG["delay_seconds"])
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en"}, timeout=30)
    except Exception as e:
        print(f"  error {e}"); return None
    if r.status_code != 200:
        print(f"  HTTP {r.status_code} for {url}"); return None
    return r.text


def cards(soup, selector):
    if selector:
        for el in soup.select(selector):
            yield el, el.find("a", href=True)
        return
    seen = set()  # generic: grow from each link until the container would hold a second listing
    for a in soup.find_all("a", href=True):
        node = a
        while node.parent and len(node.parent.get_text(" ", strip=True)) < 700 \
                and len({x["href"] for x in node.parent.find_all("a", href=True)}) <= 1:
            node = node.parent
        if id(node) not in seen:
            seen.add(id(node)); yield node, a


def scrape(src):
    html = get(src["url"])
    if html is None:
        return None
    soup, out = BeautifulSoup(html, "html.parser"), {}
    for card, a in cards(soup, src.get("item")):
        text = card.get_text(" ", strip=True)
        if not a or not is_gtr(text) or re.search(r"\bsold\b", text, re.I):
            continue
        url = urljoin(src["url"], a["href"])
        title = (a.get_text(" ", strip=True) or text)[:140]
        out[url] = {"source": src["name"], "title": title, "url": url,
                    "variant": tag(text, VARIANTS, "GT-R"), "color": tag(text, COLORS, ""),
                    "price_usd": parse_price(text)}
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
    text = soup.get_text(" ", strip=True)
    m = re.search(r"price[^\d$¥€£]{0,25}", text, re.I)   # prefer text right after the word "price"
    return (parse_price(text[m.end() - 1:m.end() + 40]) if m else None) or parse_price(text)


def fill_missing_prices(found, known):
    budget = CFG.get("max_detail_fetches", 40)
    for items in found.values():
        for it in items or []:
            if it["price_usd"] or budget <= 0:
                continue
            lid = hashlib.sha1(it["url"].encode()).hexdigest()[:12]
            if known.get(lid, {}).get("price_usd"):
                it["price_usd"] = int(known[lid]["price_usd"]); continue
            html = get(it["url"]); budget -= 1
            if html:
                it["price_usd"] = detail_price(html)
                print(f"  detail page: {it['title'][:50]} -> {it['price_usd']}")


def read_csv(path):
    return list(csv.DictReader(open(path, encoding="utf-8"))) if path.exists() else []


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields); w.writeheader(); w.writerows(rows)


def update(found_by_source):
    rows = {r["id"]: r for r in read_csv(DATA / "listings.csv")}
    history = read_csv(DATA / "price_history.csv")
    new_ids = []
    for name, items in found_by_source.items():
        if items is None:
            continue  # source failed today: don't mark its listings as gone
        seen = set()
        for it in items:
            lid = hashlib.sha1(it["url"].encode()).hexdigest()[:12]
            seen.add(lid)
            if lid not in rows:
                rows[lid] = {"id": lid, "first_seen": TODAY, **it}
                new_ids.append(lid)
            r = rows[lid]
            r.update(last_seen=TODAY, status="active", title=it["title"],
                     variant=it["variant"], color=it["color"] or r.get("color", ""))
            if it["price_usd"]:
                r["price_usd"] = it["price_usd"]
                history = [h for h in history if not (h["date"] == TODAY and h["id"] == lid)]
                history.append({"date": TODAY, "id": lid, "price_usd": it["price_usd"]})
        for r in rows.values():
            if r["source"] == name and r["id"] not in seen:
                r["status"] = "gone"
    write_csv(DATA / "listings.csv", list(rows.values()), FIELDS)
    write_csv(DATA / "price_history.csv", history, ["date", "id", "price_usd"])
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


def verdict(r):
    ref, p = CFG["reference_usd"].get(r["variant"]), r.get("price_usd")
    if not ref or not p:
        return "no price" if not p else ""
    p = int(p)
    return "below range" if p < ref[0] * 0.85 else "low end" if p < ref[0] else \
           "above range" if p > ref[1] * 1.15 else "high end" if p > ref[1] else "in range"


def build_dashboard(rows, new_ids, stats):
    listings = []
    for r in rows.values():
        if r["status"] == "active":
            listings.append({**r, "is_new": r["id"] in new_ids or r["first_seen"] == TODAY,
                             "verdict": verdict(r)})
    html = (ROOT / "dashboard_template.html").read_text(encoding="utf-8")
    payload = json.dumps({"today": TODAY, "listings": listings, "stats": stats})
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
    fill_missing_prices(found, {r["id"]: r for r in read_csv(DATA / "listings.csv")})
    rows, new_ids = update(found)
    stats = daily_stats(rows)
    build_dashboard(rows, new_ids, stats)
    print(f"Done. {len(new_ids)} new today. Dashboard: docs/index.html")


if __name__ == "__main__":
    main()
