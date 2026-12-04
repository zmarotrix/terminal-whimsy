"""Fetch WoW Forever news for The Wire.

Reads tools/feeds.json (the source list), pulls each feed with the standard library only, keeps items that
mention Forever (or every item, for sources that are Forever-only), merges them with the previous news.json,
and writes the newest items. A source that fails is logged and skipped; if every source fails, the old file
is left untouched so the site keeps its last good news.

  python tools/fetch_news.py --out data/news.json [--dry]
"""
import argparse, datetime as dt, email.utils, html, json, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
UA = "TerminalWhimsyWire/1.0 (+https://github.com/zmarotrix/terminal-whimsy)"
KEEP = 220            # items kept in news.json
MAX_AGE_DAYS = 120    # older items drop off
SUMMARY = 260         # characters of summary kept

ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
YT = "{http://www.youtube.com/xml/schemas/2015}"


def get(url, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read()


def clean(s, n=SUMMARY):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def iso(value):
    """Any feed date -> ISO 8601 UTC, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / (1000 if value > 1e11 else 1), dt.timezone.utc).isoformat().replace("+00:00", "Z")
    v = str(value).strip()
    try:
        d = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


# ---------- parsers: each returns [{title, url, date, summary, who?}] ----------

def p_rss(raw, src):
    root = ET.fromstring(raw)
    out = []
    for it in root.iter("item"):
        title = re.sub(r"\s+[—–-]\s+World of Warcraft\s+[—–-]\s+Blizzard News$", "", clean(it.findtext("title"), 220))
        pub = it.find("source")                      # Google News: the publisher
        who = clean(it.findtext("{http://purl.org/dc/elements/1.1/}creator"), 60) or None
        summary = clean(it.findtext("description"))
        if pub is not None and pub.text:
            who = pub.text.strip()
            if title.endswith(" - " + who):
                title = title[: -len(who) - 3]
            summary = ""                             # Google's description only repeats the title
            if any(h in (pub.get("url") or "") for h in src.get("skipPublishers", [])):
                continue
        out.append(dict(title=title, url=(it.findtext("link") or "").strip(),
                        date=iso(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date")),
                        summary=summary, who=who, cats=[c.text or "" for c in it.findall("category")]))
    for e in root.iter(ATOM + "entry"):
        link = e.find(ATOM + "link[@rel='alternate']") or e.find(ATOM + "link")
        summ = e.findtext(ATOM + "summary") or e.findtext(ATOM + "content") or e.findtext(MEDIA + "group/" + MEDIA + "description")
        out.append(dict(title=clean(e.findtext(ATOM + "title"), 200), url=link.get("href") if link is not None else "",
                        date=iso(e.findtext(ATOM + "published") or e.findtext(ATOM + "updated")),
                        summary=clean(summ), who=clean(e.findtext(ATOM + "author/" + ATOM + "name"), 60) or None))
    return out


def p_reddit(raw, src):
    out = []
    for c in json.loads(raw)["data"]["children"]:
        d = c["data"]
        if d.get("stickied") and src.get("skipSticky"):
            continue
        out.append(dict(title=clean(d["title"], 200), url="https://www.reddit.com" + d["permalink"],
                        date=iso(d["created_utc"]), summary=clean(d.get("selftext")), who="u/" + d.get("author", ""),
                        score=d.get("score", 0), flair=d.get("link_flair_text")))
    return out


def p_bluesky(raw, src):
    out = []
    for f in json.loads(raw).get("feed", []):
        p = f["post"]
        if f.get("reason"):           # reposts of other accounts: skip
            continue
        rec = p["record"]
        rkey = p["uri"].rsplit("/", 1)[-1]
        text = rec.get("text", "")
        out.append(dict(title=clean(text, 140) or "(post)", url="https://bsky.app/profile/%s/post/%s" % (p["author"]["handle"], rkey),
                        date=iso(rec.get("createdAt")), summary=clean(text) if len(text) > 140 else "",
                        who="@" + p["author"]["handle"]))
    return out


def p_discourse(raw, src):
    """Discourse topic list (/c/..../l/latest.json, /latest.json) or posts list (groups/.../posts.json)."""
    j = json.loads(raw)
    base = src["base"].rstrip("/")
    out = []
    if isinstance(j, list) or "posts" in j or "latest_posts" in j:   # posts endpoints
        posts = j if isinstance(j, list) else j.get("posts") or j.get("latest_posts") or []
        cats, title_cats = set(src.get("cats", [])), set(src.get("catsIfTitle", []))
        for p in posts:
            cat = int(p.get("category_id") or 0)
            title = p.get("topic_title") or p.get("title") or ""
            if cats and cat not in cats and not (cat in title_cats and "forever" in title.lower()):
                continue
            slug, tid = p.get("slug") or p.get("topic_slug"), p.get("topic_id")
            if int(p.get("post_number") or 1) > 1:     # a blue reply inside a player thread
                title = "Blizzard replied in “%s”" % title
            out.append(dict(title=clean(title, 200), url="%s/t/%s/%s/%s" % (base, slug, tid, p.get("post_number", 1)),
                            date=iso(p.get("created_at")), summary=clean(p.get("excerpt") or p.get("raw") or p.get("cooked")),
                            who=(p.get("username") or p.get("name") or "") + (" (%s)" % p["user_title"] if p.get("user_title") else ""),
                            topic=tid))
        return out
    for t in j.get("topic_list", {}).get("topics", []):
        out.append(dict(title=clean(t["title"], 200), url="%s/t/%s/%s" % (base, t["slug"], t["id"]),
                        date=iso(t.get("created_at")), summary=clean(t.get("excerpt"))))
    return out


def p_blizzard(raw, src):
    """news.blizzard.com blog list JSON (shape found by tools/feeds.json 'paths')."""
    j = json.loads(raw)
    items = j
    for k in src.get("listPath", []):
        items = items[k]
    out = []
    for a in items:
        g = lambda path: _dig(a, path)
        url = g(src["fields"]["url"]) or ""
        if url.startswith("/"):
            url = "https://news.blizzard.com" + url
        out.append(dict(title=clean(g(src["fields"]["title"]), 200), url=url, date=iso(g(src["fields"]["date"])),
                        summary=clean(g(src["fields"].get("summary", "")))))
    return out


def _dig(o, path):
    for k in str(path).split("."):
        if not k:
            continue
        if isinstance(o, list):
            o = o[int(k)] if k.isdigit() and int(k) < len(o) else None
        elif isinstance(o, dict):
            o = o.get(k)
        else:
            return None
    return o


PARSERS = {"rss": p_rss, "atom": p_rss, "reddit": p_reddit, "bluesky": p_bluesky, "discourse": p_discourse, "blizzard": p_blizzard}


def matches(item, src):
    if src.get("category") and src["category"] not in item.get("cats", []):
        return False
    if src.get("linkContains") and src["linkContains"] not in item["url"]:
        return False
    if src.get("all"):
        return True
    text = (item["title"] + " " + (item.get("summary") or "")).lower()
    words = src.get("match") or ["wow forever", "wow: forever", "warcraft: forever", "warcraft forever", "#wowforever", "wowforever"]
    if not any(w in text for w in words):
        return False
    return not any(w in text for w in src.get("exclude", []))


def fetch_raw(src):
    accept = "application/json" if src["type"] in ("reddit", "bluesky", "discourse", "blizzard") else "application/rss+xml, application/atom+xml, application/xml, text/xml"
    raw = get(src["url"].replace("{days}", "7"), accept)
    pages = src.get("pages", 1)
    if src["type"] == "discourse" and pages > 1:   # Blizzard can post more than 20 times between runs: read further back
        posts = json.loads(raw).get("posts", [])
        for _ in range(pages - 1):
            if not posts:
                break
            oldest = min(p["created_at"] for p in posts)
            more = json.loads(get(src["url"] + ("&" if "?" in src["url"] else "?") + "before=" + urllib.parse.quote(oldest), accept)).get("posts", [])
            if not more:
                break
            ids = {q["id"] for q in posts}
            posts += [p for p in more if p["id"] not in ids]
            time.sleep(1)
        raw = json.dumps({"posts": posts}).encode()
    return raw


def fetch_all(feeds):
    """-> (items, number of sources that answered, {source: {"ok", "fetched", "kept", "error"}})"""
    got, ok, status = [], 0, {}
    for src in feeds:
        if src.get("off"):
            continue
        try:
            items = PARSERS[src["type"]](fetch_raw(src), src)
            ok += 1
        except Exception as e:  # one bad source never stops the rest
            print("  ! %-28s %s" % (src["name"], e), file=sys.stderr)
            status[src["name"]] = {"ok": False, "fetched": 0, "kept": 0, "error": str(e)[:200]}
            continue
        kept, seen_topics = 0, set()
        items.sort(key=lambda i: i.get("date") or "")          # first post of a thread wins
        for it in items:
            if not it.get("url") or not it.get("title") or not it.get("date"):
                continue
            if src["type"] == "reddit" and it.get("score", 0) < src.get("minScore", 0):
                continue
            if not matches(it, src):
                continue
            it.update(source=src["name"], label=src["label"])
            if src.get("icon"):
                it["icon"] = src["icon"]
            if src["type"] == "discourse" and src.get("onePerTopic"):
                if it.get("topic") in seen_topics:
                    continue
                seen_topics.add(it.get("topic"))
            for k in ("score", "flair", "cats", "topic"):
                it.pop(k, None)
            if not it.get("who"):
                it.pop("who", None)
            if it.get("summary"):                    # Reddit's RSS footer
                it["summary"] = re.sub(r"\s*submitted by\s+/u/\S+.*$", "", it["summary"]).strip()
            if not it.get("summary"):
                it.pop("summary", None)
            got.append(it)
            kept += 1
        status[src["name"]] = {"ok": True, "fetched": len(items), "kept": kept, "error": None}
        print("  %-30s %3d fetched, %3d kept" % (src["name"], len(items), kept))
        time.sleep(1)
    return got, ok, status


def update_health(path, status, today):
    """data/health.json: per source, the last day it answered, the last day it gave anything, and its failure streak.
    Only days are stored, so a healthy source changes the file at most once a day."""
    try:
        h = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        h = {}
    for name, st in status.items():
        e = h.setdefault(name, {"lastOk": None, "lastItems": None, "fails": 0, "error": None})
        if st["ok"]:
            e.update(lastOk=today, fails=0, error=None)
            if st["fetched"]:
                e["lastItems"] = today
        else:
            e["fails"] = e.get("fails", 0) + 1
            e["error"] = st["error"]
    for name in list(h):
        if name not in status:
            del h[name]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(h, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    return h


def norm_url(u):
    return re.sub(r"[?#].*$", "", u).rstrip("/").lower()


MONTHS = r"(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)"


def title_key(t):
    """Same story, different region or date style: 'X - November 14' == 'X -15 November'."""
    t = re.sub(MONTHS, " ", t.lower())
    t = re.sub(r"(wow|world of warcraft)\s*:?\s*forever", " ", t)
    return re.sub(r"[^a-z]+", "", t)[:70]


def merge(old, new, feeds):
    order = {f["name"]: k for k, f in enumerate(feeds)}
    caps = {f["name"]: f.get("cap", 60) for f in feeds}
    by, first = {}, {norm_url(i["url"]): i["date"] for i in old}
    for it in old + new:                       # new wins over old for the same URL...
        if it["source"] in order:
            k = norm_url(it["url"])
            if k in first:                     # ...but keeps the date we first saw (Google News re-dates stories)
                it = dict(it, date=min(first[k], it["date"]))
            by[k] = it
    # same headline from two places: keep the official one, then the source listed first, then the earliest
    seen, out, per = {}, [], {}
    rank = {"official": 0, "social": 1, "press": 2, "community": 3}
    for it in sorted(by.values(), key=lambda i: (rank.get(i["label"], 9), order[i["source"]], i["date"])):
        k = title_key(it["title"])
        if k in seen:
            continue
        seen[k] = 1
        out.append(it)
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=MAX_AGE_DAYS)).isoformat()
    out = [i for i in out if i["date"] >= cut[:19]]
    out.sort(key=lambda i: i["date"], reverse=True)
    capped = []
    for i in out:                              # newest N per source, so one noisy source can't drown the rest
        per[i["source"]] = per.get(i["source"], 0) + 1
        if per[i["source"]] <= caps[i["source"]]:
            capped.append(i)
    return capped[:KEEP]


def archive_blizzard(path, items):
    """Blizzard's own posts, kept for good. news.json drops items after 120 days or once 220 newer ones push them out,
    and the site's "Blizzard said" page fills its gaps from here, so it mustn't lose them."""
    try:
        doc = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        doc = {"items": []}
    keep = ("title", "url", "date", "who", "source", "summary", "tags")
    by = {norm_url(i["url"]): i for i in doc.get("items", [])}
    for i in items:
        if i.get("label") == "official" and norm_url(i["url"]) not in by:
            by[norm_url(i["url"])] = dict({k: i[k] for k in keep if i.get(k)}, label="official")
    out = sorted(by.values(), key=lambda i: i["date"], reverse=True)
    if out != doc.get("items"):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"items": out}, f, ensure_ascii=False, indent=1)
            f.write("\n")
    return len(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "..", "data", "news.json"))
    ap.add_argument("--feeds", default=os.path.join(HERE, "feeds.json"))
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--no-hotfixes", action="store_true")
    a = ap.parse_args()
    data_dir = os.path.dirname(os.path.abspath(a.out))
    feeds = json.load(open(a.feeds, encoding="utf-8"))["feeds"]
    live = [f for f in feeds if not f.get("off")]
    try:
        prev = json.load(open(a.out, encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    old = prev.get("items", [])
    new, ok, status = fetch_all(feeds)
    if not a.no_hotfixes and not a.dry:
        import hotfixes
        try:
            hf_ok = hotfixes.run(os.path.join(data_dir, "hotfixes.json"))
            status["Hotfix thread"] = {"ok": hf_ok, "fetched": 1 if hf_ok else 0, "kept": 0, "error": None if hf_ok else "every hotfix thread failed"}
        except Exception as e:   # the hotfix log never takes the news down with it
            print("  ! hotfix log: %s" % e, file=sys.stderr)
            status["Hotfix thread"] = {"ok": False, "fetched": 0, "kept": 0, "error": str(e)[:200]}
    if not a.dry:
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        update_health(os.path.join(data_dir, "health.json"), status, today)
    if ok == 0:
        print("every source failed: keeping the old news file", file=sys.stderr)
        return 0
    items = merge(old, new, live)
    if not a.dry:
        archive_blizzard(os.path.join(data_dir, "blizzard.json"), items)
    import stories
    st = stories.build(items)
    print("%d items (%d new since last run) in %d stories, from %d/%d sources" % (
        len(items), len({norm_url(i["url"]) for i in items} - {norm_url(i["url"]) for i in old}), len(st), ok, len(live)))
    if a.dry:
        return 0
    strip = lambda L: [{k: v for k, v in i.items() if k not in ("tags", "classes")} for i in L]
    if strip(items) == strip(old) and prev.get("stories"):     # nothing changed: don't churn the timestamp
        return 0
    doc = {"updated": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
           "sources": [f["name"] for f in live], "stories": st, "items": items}
    os.makedirs(data_dir, exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
