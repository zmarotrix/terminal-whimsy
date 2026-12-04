"""List Blizzard posts that "Blizzard said" has no hand-written entry for yet.

The site fills these gaps in the browser with short "unchecked" entries (app.js: addHotSaid, addAutoSaid). This finds
the same gaps, with the same matching, so someone can write them up in data/src/official.json:

  - each hotfix or tuning post in data/hotfixes.json
  - each Blizzard post in data/blizzard.json (Blizzard's posts from The Wire, never trimmed), except Wowhead's copies

A forum post is matched by its own post number, a news article by its id. An entry in official.json covers its "url"
and every url in its "also" list. Blizzard posts whose title matches an entry's title are covered too.

  python tools/said_gaps.py            one line per gap, oldest first
  python tools/said_gaps.py --json     the same as JSON
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
MONTHS = "(january|february|march|april|may|june|july|august|september|october|november|december)"


def post_key(u):
    m = re.search(r"/t/(?:[^/]*[^\d/][^/]*/)?(\d+)(?:/(\d+))?", u)
    if m:
        return "t%s/%s" % (m.group(1), m.group(2) or 1)
    m = re.search(r"/article/(\d+)", u)
    if m:
        return "a" + m.group(1)
    m = re.search(r"blue-tracker/topic/\w+/(\d+)", u)
    if m:
        return "t%s/1" % m.group(1)
    return re.sub(r"[?#].*$", "", u)


def title_key(t):
    t = re.sub("blizzard replied in", "", t.lower())
    return re.sub("[^a-z]+", "", re.sub(MONTHS, "", t))


def load(name, default):
    try:
        return json.load(open(name, encoding="utf-8"))
    except (OSError, ValueError):
        return default


def gaps():
    said = load(os.path.join(DATA, "src", "official.json"), [])
    hot = load(os.path.join(DATA, "hotfixes.json"), {}).get("lines", [])
    bliz = load(os.path.join(DATA, "blizzard.json"), {}).get("items", [])
    keys = {post_key(u) for s in said for u in [s["url"]] + s.get("also", [])}
    titles = {title_key(s["title"]) for s in said}
    out = []
    by = {}
    for l in hot:
        k = post_key(l["url"])
        if k not in keys:
            by.setdefault(k, []).append(l)
    for k, ls in by.items():
        l = ls[0]
        areas = {}
        for x in ls:
            areas[x["area"]] = areas.get(x["area"], 0) + 1
        keys.add(k)
        titles.add(title_key(l.get("src") or ""))
        out.append({"date": l["date"], "kind": "patch-notes" if l.get("src") else "hotfix", "url": l["url"], "who": l.get("who"),
                    "title": l.get("src") or "Hotfixes for " + l["date"], "lines": len(ls),
                    "areas": sorted(areas, key=lambda a: -areas[a])})
    for i in bliz:
        if i.get("source") == "Wowhead Blue Tracker":
            continue
        k, tk = post_key(i["url"]), title_key(i["title"])
        if k in keys or tk in titles:
            continue
        keys.add(k)
        titles.add(tk)
        reply = i["title"].startswith("Blizzard replied in")
        out.append({"date": i["date"][:10], "kind": "article" if i.get("source") == "Blizzard News" else "blue-reply" if reply else "blue-post",
                    "url": i["url"], "who": i.get("who"), "title": i["title"], "summary": i.get("summary", "")})
    return sorted(out, key=lambda g: g["date"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    G = gaps()
    if "--json" in sys.argv:
        print(json.dumps(G, ensure_ascii=False, indent=1))
    else:
        for g in G:
            extra = " (%d lines: %s)" % (g["lines"], ", ".join(g["areas"][:3])) if "lines" in g else ""
            print("%s  %-11s %s%s\n            %s" % (g["date"], g["kind"], g["title"], extra, g["url"]))
        print("%d post%s without a hand-written entry" % (len(G), "" if len(G) == 1 else "s"))
