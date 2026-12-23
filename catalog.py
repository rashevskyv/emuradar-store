#!/usr/bin/env python3
"""Build catalog.json: one entry per GitHub repo listed in the SwitchPorts README or a side list
(RecompNX, Switch Ports Daily, Port Tracker).

    python catalog.py                  fetch the README, merge manual.json
    python catalog.py --readme FILE    use a saved copy (offline)

Output is sorted and indented so diffs stay readable. Standard library only.
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.request
from collections import Counter

ROOT = os.path.dirname(os.path.abspath(__file__))
README_URL = "https://raw.githubusercontent.com/ChanseyIsTheBest/SwitchPorts/main/README.md"
# RecompNX (Switch launcher for recomps, gbatemp.net/threads/recompnx-v1-0-0.687413): its built-in game list.
RECOMPNX_URL = "https://raw.githubusercontent.com/CodyG0228/RecompNX/main/romfs/catalog.json"
# Switch Ports Daily: a hand-checked list of Switch ports, one card per game with every repo that ports it.
SPD_URL = "https://starkillervv.github.io/switch-ports-daily/catalogue.html"
# Port Tracker: every port, recompilation and emulator its GitHub search finds, with the systems each runs on.
HAILS_URL = "https://vi.hails.app/catalog/ports.json"
# Kefir Hub reads this store next to ours and keys installs by package name, so a new package never takes its names.
HBSTORE_URL = "https://switch.cdn.fortheusers.org/repo.json"
HAILS_MIN_STARS = 2   # nobody checks this list by hand and the store ships binaries: skip repos no one has starred
USER_AGENT = "emuradar-store-catalog"

COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
SECTION_RE = re.compile(r"^###\s+(.+?)\s*$")
GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.I)
CELL_SEP_RE = re.compile(r"^:?-{3,}:?$")
FIRST_KEYS = ("name", "title", "repo", "section", "version_hint")


# ---- README parsing --------------------------------------------------------------

def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def is_separator(cells):
    return bool(cells) and all(CELL_SEP_RE.match(c) for c in cells)


def column(header, names, default):
    if header:
        for i, h in enumerate(header):
            if h in names:
                return i
    return default


def parse_readme(text):
    """Return (rows, rows_without_link). Each row: title, repo, section, version_hint."""
    lines = COMMENT_RE.sub("", text).splitlines()
    rows = []
    no_link = 0
    section = None
    header = None
    for i, raw in enumerate(lines):
        line = raw.strip()
        m = SECTION_RE.match(line)
        if m:
            section, header = m.group(1), None
            continue
        if "|" not in line:
            header = None
            continue
        cells = split_row(line)
        if is_separator(cells):
            continue
        nxt = split_row(lines[i + 1]) if i + 1 < len(lines) and "|" in lines[i + 1] else []
        if is_separator(nxt):
            header = [c.lower() for c in cells]
            continue
        if not any(cells):
            continue
        title_i = column(header, ("title", "game"), 0)
        version_i = column(header, ("version",), 1)
        g = GITHUB_RE.search(line)
        if not g:
            no_link += 1
            continue
        repo_name = re.sub(r"\.git$", "", g.group(2))
        rows.append({
            "title": cells[title_i] if title_i < len(cells) else "",
            "repo": f"{g.group(1)}/{repo_name}",
            "section": section or "",
            "version_hint": cells[version_i] if version_i < len(cells) else "",
        })
    return rows, no_link


# ---- names -----------------------------------------------------------------------

def slugify(text):
    return re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-")


def assign_names(repos):
    """Repo name slug; on a collision every clashing repo gets its owner prefixed."""
    base = [slugify(r.split("/")[1]) or slugify(r.replace("/", "-")) for r in repos]
    counts = Counter(base)
    names = []
    for repo, b in zip(repos, base):
        names.append(slugify(repo.replace("/", "-")) if counts[b] > 1 else b)
    seen = set()
    out = []
    for n in names:  # last resort, only if two different repos still give one slug
        cand, k = n, 2
        while cand in seen:
            cand, k = f"{n}-{k}", k + 1
        seen.add(cand)
        out.append(cand)
    return out


def derived_title(repo):
    return re.sub(r"[-_]+", " ", repo.split("/")[1]).strip()


# ---- catalog ---------------------------------------------------------------------

def load_manual(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        items = json.load(f)
    for item in items:
        if not isinstance(item.get("repo"), str) or item["repo"].count("/") != 1:
            raise ValueError(f"manual.json: entry needs repo 'owner/name': {item!r}")
        if not isinstance(item.get("disabled", False), bool):
            raise ValueError(f"manual.json: 'disabled' must be true or false: {item!r}")
    return items


RECOMPNX_SYSTEMS = {"N64": "Nintendo 64", "GC": "GameCube", "X360": "Xbox 360", "PLAYSTATION-2": "PlayStation 2",
                    "PC-DOS": "PC (DOS)", "GAME-BOY-ADVANCE": "Gameboy Advance", "NINTENDO-DS": "Nintendo DS",
                    "IOS": "iOS"}


def recompnx_rows(data):
    """RecompNX catalog.json -> rows like the README's; section = the game's original platform."""
    return [{"title": g.get("title") or "", "repo": g["repo"], "version_hint": "",
             "section": RECOMPNX_SYSTEMS.get(g.get("system"), g.get("system") or ""), "list": "recompnx",
             **({"description": g["description"]} if g.get("description") else {})}
            for g in data.get("games", []) if isinstance(g.get("repo"), str) and g["repo"].count("/") == 1]


def spd_rows(page):
    """Switch Ports Daily catalogue.html -> rows: every repo of each game card with a playable or early build."""
    rows = []
    for card in re.findall(r'<article class="card\b.*?</article>', page, re.S):
        status = re.search(r'data-status="([^"]*)"', card)
        repos = re.search(r'data-repos="([^"]*)"', card) or re.search(r'data-repo="([^"]*)"', card)
        title = re.search(r"<h3>(.*?)</h3>", card, re.S)
        if not (status and status.group(1) in ("released", "early") and repos and title):
            continue
        name = re.sub(r"<span class=\"sub\">.*?</span>", "", title.group(1), flags=re.S)
        name = " ".join(html.unescape(re.sub(r"<[^>]+>", "", name)).split())
        system = re.search(r"<dt>Original</dt><dd>([^,<(]*)", card)
        for part in repos.group(1).split("|"):
            repo = re.sub(r"\.git$", "", part.split(":")[0].strip())
            if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                rows.append({"title": name, "repo": repo, "version_hint": "", "list": "spd",
                             "section": html.unescape(system.group(1)).strip() if system else ""})
    return rows


SWITCH_WORD_RE = re.compile(r"(?:^|[-_. ])(?:nx|nro|n?switch|nsw|libnx|horizon|hos)[-_ ]?[12]?(?=$|[-_. ])", re.I)
ARCHIVE_RE = re.compile(r"\.(?:zip|7z|tar|tgz|txz|tar\.gz|tar\.xz)$", re.I)


def has_switch_build(port):
    """The latest release has an .nro, or an archive that the file or the repo name marks as a Switch build."""
    files = (port.get("release") or {}).get("files") or []
    named = bool(SWITCH_WORD_RE.search(port["repo"].split("/")[1]))
    return any(f.lower().endswith(".nro") or
               (ARCHIVE_RE.search(f) and (named or SWITCH_WORD_RE.search(ARCHIVE_RE.sub("", f)))) for f in files)


def hails_rows(data):
    """Port Tracker ports.json -> rows: ports that run on Switch and ship a Switch build."""
    rows = []
    for p in data["ports"]:
        if p.get("gone") or p.get("rom") or p.get("archived") or p.get("antivirus_note"):
            continue
        nro = any(f.lower().endswith(".nro") for f in (p.get("release") or {}).get("files") or [])
        if not ("Switch" in p.get("runs_on", []) or nro) or p.get("stars", 0) < HAILS_MIN_STARS or not has_switch_build(p):
            continue
        emulator = p.get("kind") == "emulator"
        systems = [x for x in p.get("from", []) if x != "Switch"]
        rows.append({"title": (p.get("games") or [""])[0] if len(p.get("games") or []) == 1 else "", "repo": p["repo"],
                     "version_hint": "", "list": "hails", "section": "Emulators" if emulator else (systems or [""])[0],
                     **({"category": "emu"} if emulator else {})})
    return rows


def kept_rows(previous, gone=()):
    """Side-list entries of the last catalog.json. A repo stays listed when its list is down or drops it for a day;
    build_store.py removes it when it has no release any more."""
    return [{k: v for k, v in e.items() if k != "name"} for e in previous if e.get("list") and e["repo"].lower() not in gone]


def build_catalog(readme_text, manual=(), extra=(), previous=(), hbstore=()):
    rows, no_link = parse_readme(readme_text)
    by_repo = {}
    duplicates = 0
    for row in rows:
        key = row["repo"].lower()
        if key in by_repo:
            duplicates += 1
            continue
        by_repo[key] = row
    from_extra = set()
    for row in extra:  # side lists only add repos the README does not have; the first list with a repo wins
        key = row["repo"].lower()
        if key not in by_repo:
            by_repo[key] = dict(row)
            from_extra.add(key)
        elif key in from_extra and row.get("list") == "spd":
            by_repo[key]["list"] = "spd"   # hand-checked there: kept even when its slug is taken
    for item in manual:  # manual entries win over parsed ones, field by field
        key = item["repo"].lower()
        from_extra.discard(key)  # a repo named in manual.json is kept as listed there
        if item.get("disabled") is True:  # drop the row, parsed or not; nothing is added
            by_repo.pop(key, None)
            continue
        extra = {k: v for k, v in item.items() if k not in ("name", "disabled") and v not in (None, "")}
        if key in by_repo:
            by_repo[key].update(extra)
        else:
            by_repo[key] = {"title": "", "repo": item["repo"], "section": "", "version_hint": "", **extra}

    listed = sorted((e for k, e in by_repo.items() if k not in from_extra), key=lambda e: e["repo"].lower())
    for item, name in zip(listed, assign_names([e["repo"] for e in listed])):
        item["name"] = name
    # A side-list repo never renames a package: consoles find updates by name. When its slug is taken, a port from the
    # hand-checked Switch Ports Daily gets its owner as prefix; from the other lists it is a fork and is left out.
    # Repos of the last catalog.json go first, so they keep their names.
    used = {e["name"] for e in listed}
    known = {e["repo"].lower() for e in previous}
    items = list(listed)
    for key in sorted(from_extra, key=lambda k: (k not in known, k)):
        item = by_repo[key]
        name = slugify(item["repo"].split("/")[1])
        if name in hbstore and key not in known:
            continue   # the same app is already in the other store
        if not name or name in used:
            name = slugify(item["repo"].replace("/", "-"))
            if item.get("list") != "spd" or name in used:
                continue
        used.add(name)
        item["name"] = name
        items.append(item)
    for item in items:
        item["title"] = item.get("title") or derived_title(item["repo"])
    entries = []
    for item in sorted(items, key=lambda e: e["name"]):
        ordered = {k: item.get(k, "") for k in FIRST_KEYS}
        for k in sorted(item):
            if k not in ordered:
                ordered[k] = item[k]
        entries.append(ordered)
    return {
        "source": README_URL,
        "rows_without_github_link": no_link,
        "duplicate_rows": duplicates,
        "entries": entries,
    }


def fetch_readme(source):
    if os.path.exists(source):
        with open(source, encoding="utf-8") as f:
            return f.read()
    req = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--readme", default=README_URL, help="URL or local file of the README")
    ap.add_argument("--recompnx", default=RECOMPNX_URL, help="URL or local file of the RecompNX catalog.json")
    ap.add_argument("--spd", default=SPD_URL, help="URL or local file of the Switch Ports Daily catalogue.html")
    ap.add_argument("--hails", default=HAILS_URL, help="URL or local file of the Port Tracker ports.json")
    ap.add_argument("--hbstore", default=HBSTORE_URL, help="URL or local file of the fortheusers repo.json")
    ap.add_argument("--manual", default=os.path.join(ROOT, "manual.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "catalog.json"))
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    try:
        with open(args.out, encoding="utf-8") as f:
            previous = json.load(f)["entries"]
    except (OSError, ValueError, KeyError):
        previous = []
    extra, gone = [], set()

    def hails(text):
        data = json.loads(text)
        gone.update(p["repo"].lower() for p in data["ports"] if p.get("gone"))
        return hails_rows(data)

    for name, source, parse in (("RecompNX", args.recompnx, lambda t: recompnx_rows(json.loads(t))),
                                ("Switch Ports Daily", args.spd, spd_rows), ("Port Tracker", args.hails, hails)):
        try:
            rows = parse(fetch_readme(source))
            print(f"{name}: {len(rows)} repos")
            if not rows:
                print(f"warning: {name} gave no repos, its format may have changed")
            extra += rows
        except Exception as e:  # noqa: BLE001  a dead side list must not stop the store
            print(f"warning: {name} list skipped: {e}")
    extra += kept_rows(previous, gone)
    try:
        hbstore = {p["name"].lower() for p in json.loads(fetch_readme(args.hbstore))["packages"]}
    except Exception as e:  # noqa: BLE001
        print(f"warning: hbstore names not checked: {e}")
        hbstore = set()
    catalog = build_catalog(fetch_readme(args.readme), load_manual(args.manual), extra, previous, hbstore)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n")
    print(f"{len(catalog['entries'])} entries, {catalog['rows_without_github_link']} rows without a GitHub link, "
          f"{catalog['duplicate_rows']} duplicate rows -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
