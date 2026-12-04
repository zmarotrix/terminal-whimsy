"""Keep "Blizzard said" written up: every step except the writing, for a scheduled run.

  python tools/said_update.py prep            refresh the news, then print a digest of the posts that need an entry
  python tools/said_update.py apply FILE      add the entries in FILE, build, publish, wait for the deploy, check live
  python tools/said_update.py apply FILE --dry    the same, but stop before committing (for testing)

Run both from the worktree "G:/Projects/Terminal Whimsy (Blizzard said)" (branch blizzard-said). It exists so these
commits never pick up other sessions' unsaved work in the main folder. Both commands reset that worktree to origin/main
first, so it never needs cleaning.

prep
  - starts the "Refresh news and deploy" workflow unless one ran in the last 45 minutes, and waits for it
  - finds the gaps with tools/said_gaps.py
  - settles the obvious ones on its own (a podcast's forum thread when the episode is listed, a post whose text
    matches one already covered, such as an EU copy of a US post): apply adds them to that entry's "also"
  - prints, for each post left, its text (hotfix and tuning posts as their lines from data/hotfixes.json), plus the
    recent entries to match against, and the path to write decisions to. "NOTHING NEW" when there's nothing to do.

apply FILE (JSON):
  {"add":     [entry, ...],                        new entries for data/src/official.json, same fields as the others
   "fold":    [{"url": post, "into": url}, ...],   a post that repeats an entry's news: added to that entry's "also"
   "curated": [{"old": text, "new": text}, ...]}   exact replacements in tools/curated.py (countdowns, roadmap dates)
  Checks the entries (fields, topic, kind, no em dashes), adds them and the automatic folds, requires 0 gaps, builds,
  stamps, commits only the files it changed, pushes to main, waits for the deploy and checks the live data.js.
"""
import datetime as dt, difflib, html, json, os, re, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import said_gaps  # noqa: E402

REPO = "zmarotrix/terminal-whimsy"
LIVE = "https://zmarotrix.github.io/terminal-whimsy/data.js"
UA = "TerminalWhimsyWire/1.0 (+https://github.com/zmarotrix/terminal-whimsy)"
OFFICIAL = os.path.join(ROOT, "data", "src", "official.json")
CURATED = os.path.join(ROOT, "tools", "curated.py")
DECISIONS = os.path.join(tempfile.gettempdir(), "tw-blizzard-said.json")
TOPICS = {"launch", "raids", "classes", "gear", "leveling", "hotfix", "realms", "economy", "pvp", "professions",
          "ui-addons", "roadmap", "business", "lore", "other"}
KINDS = {"article", "blue-post", "blue-reply", "patch-notes", "hotfix", "interview", "social", "faq"}
TEXT_CAP, LINES_CAP = 3000, 70


def sh(*cmd, check=True):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise SystemExit("! %s failed: %s" % (" ".join(cmd[:3]), (r.stderr or r.stdout).strip()[-500:]))
    return r.stdout.strip()


def say(*a):
    print(*a, flush=True)


# ---------- git and the workflow ----------
def fresh_checkout():
    sh("git", "fetch", "-q", "origin")
    sh("git", "checkout", "-q", "-B", "blizzard-said", "origin/main")
    sh("git", "reset", "-q", "--hard", "origin/main")       # this worktree only ever holds the task's own work


def runs(n=5):
    out = sh("gh", "run", "list", "-R", REPO, "--workflow", "site.yml", "--limit", str(n),
             "--json", "databaseId,status,conclusion,createdAt,headSha,event")
    return json.loads(out or "[]")


def watch(run_id):
    sh("gh", "run", "watch", str(run_id), "-R", REPO, "--exit-status", check=False)
    r = json.loads(sh("gh", "run", "view", str(run_id), "-R", REPO, "--json", "conclusion"))
    return r.get("conclusion") or "unknown"


def refresh():
    """start the news workflow unless it ran lately, and wait for it"""
    now = dt.datetime.now(dt.timezone.utc)
    last = runs(1)
    if last and last[0]["status"] != "completed":
        say("news refresh: one is running, waiting:", watch(last[0]["databaseId"]))
        return
    if last and now - dt.datetime.fromisoformat(last[0]["createdAt"].replace("Z", "+00:00")) < dt.timedelta(minutes=45):
        say("news refresh: ran %s, skipped" % last[0]["createdAt"])
        return
    before = {r["databaseId"] for r in runs(5)}
    sh("gh", "workflow", "run", "site.yml", "-R", REPO)
    for _ in range(20):
        time.sleep(4)
        new = [r for r in runs(5) if r["databaseId"] not in before]
        if new:
            say("news refresh:", watch(new[0]["databaseId"]))
            return
    say("news refresh: started, but the run didn't show up; using the data on main")


# ---------- reading posts ----------
def get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def to_text(h):
    h = re.sub(r"<aside class=\"quote.*?</aside>", " ", h, flags=re.S)          # the player being quoted
    h = re.sub(r"<(script|style|nav|header|footer|svg)\b.*?</\1>", " ", h, flags=re.S | re.I)
    h = re.sub(r"</(p|li|h\d|div|tr|section)>|<br\s*/?>", "\n", h, flags=re.I)
    h = re.sub(r"<li[^>]*>", "- ", h, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", h))
    lines = [re.sub(r"\s+", " ", l).strip() for l in t.split("\n")]
    return "\n".join(l for l in lines if l and not re.fullmatch(r"[-\s]+", l))


def post_text(g):
    u = g["url"]
    try:
        m = re.search(r"https://(\w+)\.forums\.blizzard\.com/en/wow/t/[^/]+/(\d+)/(\d+)", u)
        if m:
            p = json.loads(get("https://%s.forums.blizzard.com/en/wow/posts/by_number/%s/%s.json" % m.groups()))
            return to_text(p.get("cooked", ""))[:TEXT_CAP]
        t = to_text(get(u, "text/html")).split("\n")
        title = g["title"].lower()
        start = max([k for k, l in enumerate(t[:60]) if l.lower() == title] or [0]) + 1
        body = [l for l in t[start:] if not re.fullmatch(r"\d+|Comments|Blizzard Entertainment", l)]
        stop = next((k for k, l in enumerate(body) if l.startswith(("Read more stories", "Related Articles"))), len(body))
        return "\n".join(body[:stop])[:TEXT_CAP]
    except Exception as e:
        return "(couldn't fetch: %s; open the url)" % e


def hot_lines(url):
    k = said_gaps.post_key(url)
    L = [l for l in json.load(open(os.path.join(ROOT, "data", "hotfixes.json"), encoding="utf-8"))["lines"]
         if said_gaps.post_key(l["url"]) == k]
    out = []
    for l in L[:LINES_CAP]:
        s = "%s | %s" % (" > ".join(l["path"]) or "General", l["text"][:220])
        if l.get("subs"):
            s += " [" + "; ".join(x[:80] for x in l["subs"][:4]) + "]"
        if l.get("note"):
            s += " (note: %s)" % l["note"][:200]
        out.append(s)
    if len(L) > LINES_CAP:
        out.append("... and %d more lines" % (len(L) - LINES_CAP))
    return "\n".join(out)


# ---------- obvious duplicates, settled without a reader ----------
def auto_folds(G, said):
    """[(gap url, entry url)] for gaps that repeat an entry: a podcast's forum thread, or the same text as a covered post"""
    by_key = {}
    for s in said:
        for u in [s["url"]] + s.get("also", []):
            by_key[said_gaps.post_key(u)] = s["url"]
    bliz = said_gaps.load(os.path.join(ROOT, "data", "blizzard.json"), {}).get("items", [])
    covered = [i for i in bliz if said_gaps.post_key(i["url"]) in by_key and i.get("summary")]
    who = lambda i: (i.get("who") or "").split(" (")[0].lower()
    out = []
    for g in G:
        m = re.search(r"podcast.*episode\s*(\d+)", g["title"], re.I)
        if m:
            hit = next((s["url"] for s in said if re.search(r"podcast episode %s\b" % m.group(1), s["title"], re.I)), None)
            if hit:
                out.append((g["url"], hit, "same podcast episode"))
                continue
        if g.get("summary"):
            a = re.sub(r"\s+", " ", g["summary"].lower())[:220]
            best = max(covered, key=lambda i: difflib.SequenceMatcher(None, a, i["summary"].lower()[:220]).ratio() if who(i) == who(g) else 0,
                       default=None)
            if best and who(best) == who(g) and difflib.SequenceMatcher(None, a, best["summary"].lower()[:220]).ratio() >= 0.8:
                out.append((g["url"], by_key[said_gaps.post_key(best["url"])], "same text as " + best["url"]))
    return out


def recent(said, since):
    return "\n".join("%s | %s | %s | %s" % (s["date"], s["kind"], s["title"], s["url"])
                     for s in said if s["date"] >= since)


def prep(args):
    if "--no-refresh" not in args:
        refresh()
    if "--no-git" not in args:
        fresh_checkout()
    said = json.load(open(OFFICIAL, encoding="utf-8"))
    G = said_gaps.gaps()
    folds = auto_folds(G, said)
    folded = {f[0] for f in folds}
    left = [g for g in G if g["url"] not in folded]
    for f in folds:
        say("settled: %s -> also of %s (%s)" % f)
    if not left:
        say("NOTHING NEW" if not folds else "Nothing to write. Run apply with an empty file to publish the folds: "
            "echo {} > \"%s\" && python tools/said_update.py apply \"%s\"" % (DECISIONS, DECISIONS))
        return
    since = (dt.date.fromisoformat(min(g["date"] for g in left)) - dt.timedelta(days=10)).isoformat()
    say("\n%d post%s need an entry or a fold. Write decisions to: %s\n" % (len(left), "" if len(left) == 1 else "s", DECISIONS))
    for n, g in enumerate(left, 1):
        say("=== %d. %s | %s | %s" % (n, g["date"], g["kind"], g["title"]))
        say("url: %s\nwho: %s" % (g["url"], g.get("who") or ("Blizzard Entertainment" if g["kind"] == "article" else "?")))
        if "lines" in g:
            say("%d lines, most in %s:\n%s" % (g["lines"], ", ".join(g["areas"][:3]), hot_lines(g["url"])))
        else:
            say(post_text(g))
        say("")
    say("=== Entries since %s, to fold into instead of repeating:\n%s" % (since, recent(said, since)))


# ---------- apply ----------
def check_entry(e):
    errs = [f for f in ("date", "title", "summary", "topic", "kind", "url", "who") if not e.get(f)]
    if e.get("topic") not in TOPICS:
        errs.append("topic %r" % e.get("topic"))
    if e.get("kind") not in KINDS:
        errs.append("kind %r" % e.get("kind"))
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", e.get("date", "")):
        errs.append("date %r" % e.get("date"))
    words = e.get("title", "") + " " + e.get("summary", "")
    if "—" in words:
        errs.append("em dash")
    if re.search(r":\s*[^.:]+,\s[^.:]+,?\sand\s", e.get("title", "")):
        errs.append("title has a colon and a list of three")
    for w in re.findall(r"\b(every|everything|seamless|comprehensive|ultimate|essential|dive in)\b", words, re.I):
        say("  note: %r in %r (VOICE.md: only when counted)" % (w, e["title"]))
    return errs


def apply(path, dry=False):
    d = json.load(open(path, encoding="utf-8")) if path else {}
    bad = [(e.get("title"), check_entry(e)) for e in d.get("add", [])]
    bad = [b for b in bad if b[1]]
    if bad:
        raise SystemExit("! fix these entries and run apply again:\n" + "\n".join("  %s: %s" % b for b in bad))
    for attempt in (1, 2):
        fresh_checkout()
        said = json.load(open(OFFICIAL, encoding="utf-8"))
        folds = [(g, into) for g, into, _ in auto_folds(said_gaps.gaps(), said)] + [(f["url"], f["into"]) for f in d.get("fold", [])]
        have = {s["url"] for s in said}
        for g, into in folds:
            s = next((s for s in said if s["url"] == into or s["title"] == into), None)
            if not s:
                raise SystemExit("! fold target not found: %s" % into)
            if g not in s.get("also", []) and g != s["url"]:
                s.setdefault("also", []).append(g)
        said += [e for e in d.get("add", []) if e["url"] not in have]
        said.sort(key=lambda s: s["date"], reverse=True)
        open(OFFICIAL, "w", encoding="utf-8", newline="\n").write(json.dumps(said, indent=1, ensure_ascii=False))
        if d.get("curated"):
            c = open(CURATED, encoding="utf-8").read()
            for r in d["curated"]:
                if c.count(r["old"]) != 1:
                    raise SystemExit("! curated.py: %r found %d times" % (r["old"][:60], c.count(r["old"])))
                c = c.replace(r["old"], r["new"])
            open(CURATED, "w", encoding="utf-8", newline="\n").write(c)
        left = said_gaps.gaps()
        if left:
            raise SystemExit("! still without an entry:\n" + "\n".join("  %s %s" % (g["date"], g["url"]) for g in left))
        say(sh("python", "tools/build_data.py").splitlines()[-1])
        sh("python", "tools/stamp.py")
        changed = sh("git", "diff", "--name-only").splitlines()
        allowed = {"data/src/official.json", "data.js", "tools/curated.py"}
        extra = [f for f in changed if f not in allowed and not f.endswith((".html", ".js"))]
        if extra:
            raise SystemExit("! unexpected changes, not publishing: %s" % extra)
        if not changed:
            say("Nothing changed. Nothing to publish.")
            return
        if dry:
            say("dry run, not committing. Changed:", changed)
            say(sh("git", "diff", "--stat"))
            return
        titles = [e["title"] for e in d.get("add", [])]
        msg = "Blizzard said: " + ("; ".join(titles)[:180] if titles else "fold %d repeat post%s into their entries" % (len(folds), "" if len(folds) == 1 else "s"))
        sh("git", "commit", "-q", "-m", msg + "\n\nWritten up by the scheduled Blizzard said task (tools/said_update.py).", "--", *changed)
        ahead = sh("git", "log", "--oneline", "origin/main..HEAD").splitlines()
        if len(ahead) != 1:
            raise SystemExit("! expected one commit ahead of origin/main, found %d" % len(ahead))
        sha = sh("git", "rev-parse", "HEAD")
        if subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=ROOT, capture_output=True).returncode == 0:
            break
        say("push rejected (main moved); starting over from the new main")
    else:
        raise SystemExit("! push rejected twice; nothing published")
    say("pushed %s: %s" % (sha[:7], msg))
    for _ in range(30):
        time.sleep(5)
        mine = [r for r in runs(5) if r["headSha"] == sha]
        if mine:
            say("deploy:", watch(mine[0]["databaseId"]))
            break
    else:
        say("deploy: run not found; check Actions")
    want = [e["url"] for e in d.get("add", [])] + [g for g, _ in folds]
    for _ in range(6):
        live = get(LIVE + "?x=%d" % time.time(), "*/*")
        miss = [u for u in want if u not in live]
        if not miss:
            say("live: all %d new urls are on the site" % len(want))
            return
        time.sleep(20)
    say("live: still missing %d of %d after 2 minutes (GitHub Pages can lag): %s" % (len(miss), len(want), miss[:3]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    if a[:1] == ["prep"]:
        prep(a[1:])
    elif a[:1] == ["apply"]:
        files = [x for x in a[1:] if not x.startswith("--")]
        apply(files[0] if files else None, dry="--dry" in a)
    else:
        print(__doc__)
