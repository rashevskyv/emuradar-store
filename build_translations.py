#!/usr/bin/env python3
"""Build translations/index.json: Ukrainian translations of Switch games for Kefir Hub.

    python build_translations.py --repo owner/emuradar-store     build, upload own archives to release 'translations'
    python build_translations.py --no-upload --out out/          write the index and the archives to out/ only
    python build_translations.py --check translations/index.json [--urls]

Sources, in this order:
    1. GameShelf (public API): every Switch and Switch 2 translation that has a zip.
    2. translations/manual.json: translations kept in GitHub repositories. Such a row also pins the id, the language
       of the game and the same translation on SWUK. GameShelf stays the page; the file is the newer of the two.
SWUK has a catalog of its own. Kefir Hub reads it directly; here it only explains version codes ("v196608").

The format is that of https://files.swuk.com.ua/catalog/index.json plus `source`, `same_as` and `status`.
An answer that cannot be read never removes an entry: the last good one stays.
Standard library only.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import zipfile
from datetime import datetime

import build_store as bs

GAMESHELF = "https://gameshelf.com.ua/api/v1"
SWUK = "https://files.swuk.com.ua/catalog/index.json"
PLATFORMS = {"switch": "switch1", "switch2": "switch2"}
KINDS = {"human": "manual", "ai": "ai", "ai_proof": "manual_ai"}
TAG = "translations"
NOTES = "Archives of translations that have no archive of their own. Written by the translations workflow only."
PASSPORT = re.compile(r"(?:mods/kefir_translation|(?:enabled_[^/]+/)?(?:kefir_)?translation)\.json", re.I)


class Problem(Exception):
    """This translation cannot be offered now. The text goes to the report."""


class Net:
    def json(self, url):
        return json.loads(bs.download(url))

    def api(self, path):
        return bs.api_get(path)

    def read(self, url):
        return bs.download(url)

    def zip(self, url):
        return zipfile.ZipFile(bs.RangeFile(url))


# ---- small rules ------------------------------------------------------------------

def unix(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def number(version):
    """"1.0" -> (1,), "9" -> (9,). Empty when it is not only numbers and dots."""
    if not re.fullmatch(r"[vV]?\d+(\.\d+)*", version or ""):
        return ()
    out = [int(n) for n in version.lstrip("vV").split(".")]
    while len(out) > 1 and not out[-1]:
        out.pop()
    return tuple(out)


def game_version(raw, codes):
    """("v1.5.0") -> ("1.5.0", "1.5.0"); "v196608" is the number of the update, not a version: see codes."""
    raw = (raw or "").strip()
    if re.fullmatch(r"[vV]?\d+(\.\d+)+", raw):
        return raw.lstrip("vV"), raw.lstrip("vV")
    known = codes.get(raw, "")
    return known, f"{known} ({raw})" if known else raw


def version_codes(swuk, tid, row, old):
    """{"v196608": "1.0.5"} of this game: from SWUK, else from the row, else what the index has already."""
    out = {}
    builds = [b for t in (old, *swuk.get(tid, {}).get("translations", [])) for b in t.get("builds", [])]
    for b in builds:
        m = re.fullmatch(r"(\S+) \((v\d+)\)", b.get("version_label") or "")
        if m:
            out[m[2]] = m[1]
    return {**row.get("versions", {}), **out}


def display_name(author):
    name = f"Українізація ({author})" if author else "Українізація"
    return name if len(name.encode()) <= 64 else "Українізація"


def read_passport(zf, tid):
    """What the archive says about itself: {version, id, game_version, content_sha256, game_language}."""
    names = [(n, n.replace("\\", "/")) for n in zf.namelist()]
    marker = f"/{tid}/".lower()
    mine = [(n, p.lower().split(marker, 1)[1]) for n, p in names if marker in "/" + p.lower() and not p.endswith("/")]
    if not mine:
        raise Problem(f"the archive has no folder of {tid}")
    for name, rest in sorted(mine, key=lambda x: "kefir_" in x[1]):   # the new file name wins
        if PASSPORT.fullmatch(rest):
            return passport_fields(zf.read(name))
    return {}


def passport_fields(data):
    try:
        p = json.loads(data.decode("utf-8-sig"))
        t, u = p.get("translation") or {}, p.get("update") or {}
    except (ValueError, AttributeError):
        return {}
    return {"version": t.get("version", ""), "game_language": t.get("game_language", ""), "id": u.get("translation_id", ""),
            "game_version": u.get("game_version", ""), "content_sha256": u.get("content_sha256", "")}


# ---- where a file comes from ------------------------------------------------------

def archive(url, size, sha256, updated_at, passport, version, ident):
    own = passport.get("id") == ident and passport.get("content_sha256")
    return {"translation_version": passport.get("version") or version, "updated_at": updated_at, "size": size,
            "content_sha256": own or sha256, "archive_sha256": sha256, "url": url,
            "_game": passport.get("game_version", ""), "_language": passport.get("game_language", "")}


def gameshelf_file(t):
    files = [f for f in t.get("files") or [] if f.get("format") == "zip" and f.get("kind") == "patch"]
    return files[0] if files else None   # ponytail: one archive per translation, the first; no record has more today


def from_gameshelf(f, t, ident, passport, old, net):
    """Only a new file is downloaded: GameShelf gives SHA-1, Kefir Hub checks SHA-256."""
    sha = next((b["archive_sha256"] for b in old.get("builds", []) if b.get("archive_sha1") == f["sha1"]), None)
    if not sha:
        data = net.read(f["url"])
        if hashlib.sha1(data).hexdigest() != f["sha1"] or len(data) != f["size"]:
            raise Problem(f"{f['filename']}: the file differs from its record")
        sha = hashlib.sha256(data).hexdigest()
    b = archive(f["url"], f["size"], sha, unix(t["updated_at"]), passport, t["version"], ident)
    b["archive_sha1"] = f["sha1"]
    return b


def from_release(row, tid, net, notes):
    rel = net.api(f"/repos/{row['repo']}/releases/latest")
    assets = [a for a in rel["assets"] if a["name"].lower().endswith(".zip") and row.get("asset", "") in a["name"]]
    if len(assets) != 1:
        raise Problem(f"{rel['tag_name']} of {row['repo']} has {len(assets)} archives that fit")
    a = assets[0]
    digest = a.get("digest") or ""
    if not digest.startswith("sha256:"):
        raise Problem(f"{a['name']}: GitHub gives no SHA-256")
    passport = read_passport(net.zip(a["browser_download_url"]), tid)
    b = archive(a["browser_download_url"], a["size"], digest[7:], unix(a["updated_at"]), passport,
                rel["tag_name"].lstrip("vV"), row["id"])
    try:
        ahead = str(net.json(f"https://raw.githubusercontent.com/{row['repo']}/HEAD/manifest.json")["translation_version"])
    except Exception:  # noqa: BLE001 - not every repository has this file
        ahead = ""
    if number(ahead) > number(b["translation_version"]):
        notes.append(f"{row['id']}: {row['repo']} has version {ahead}, its release {b['translation_version']}")
    return b


def from_index(row, tid, net):
    """The repository has a catalog of its own: its record is taken as it is."""
    doc = net.json(f"https://raw.githubusercontent.com/{row['repo']}/HEAD/{row['index']}")
    for t in doc["titles"].get(tid, {}).get("translations", []):
        if t["translation_id"] == row["id"]:
            newest = max(t["builds"], key=lambda b: b["updated_at"])
            return {**newest, "_game": newest["game_version"], "_language": t.get("game_language", "")}
    raise Problem(f"{row['index']} of {row['repo']} has no {row['id']}")


def from_folder(row, tid, game, net, release, index_url):
    """The repository has the files but no archive that Kefir Hub can install: make one."""
    repo, folder = row["repo"], row["build"]["from"].strip("/")
    commit = net.api(f"/repos/{repo}/commits?path={folder}&per_page=1")[0]
    tree = net.api(f"/repos/{repo}/git/trees/{commit['sha']}?recursive=1")
    if tree.get("truncated"):
        raise Problem(f"{repo}: the list of files is not complete")
    blobs = {e["path"][len(folder) + 1:]: e["sha"] for e in tree["tree"]
             if e["type"] == "blob" and e["path"].startswith(folder + "/")}
    raw = f"https://raw.githubusercontent.com/{repo}/{commit['sha']}/{folder}/"
    passports = [p for p in blobs if PASSPORT.fullmatch(p)]
    version = passport_fields(net.read(raw + passports[0])).get("version") if passports else ""
    files = {p: sha for p, sha in sorted(blobs.items()) if p not in passports}
    if not version or not files:
        raise Problem(f"{repo}/{folder}: no files or no version")
    content = hashlib.sha256("".join(f"{p}\0{sha}\n" for p, sha in files.items()).encode()).hexdigest()

    def make():
        passport = {"format": 1, "title_id": tid,
                    "translation": {"name": "Українізація", "lang": "uk", "game_language": row.get("game_language", ""),
                                    "version": version},
                    "update": {"type": "catalog_index", "index_url": index_url, "translation_id": row["id"],
                               "game_version": game, "content_sha256": content}}
        out = {"translation.json": json.dumps(passport, ensure_ascii=False, indent=2).encode()}
        for p, sha in files.items():
            data = net.read(raw + urllib.parse.quote(p))
            if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != sha:
                raise Problem(f"{repo}: {p} came damaged")
            out[p] = data
        return zip_bytes({f"{row['build']['to'].strip('/')}/{p}": d for p, d in out.items()})

    # the version of the game is in the passport: another one is another archive
    key = hashlib.sha256(f"{content} {game}".encode()).hexdigest()[:8]
    url, size, sha256 = release.get(f"{row['id']}_{version}_{key}.zip", make)
    return {"translation_version": version, "updated_at": unix(commit["commit"]["committer"]["date"]), "size": size,
            "content_sha256": content, "archive_sha256": sha256, "url": url, "_game": "", "_language": ""}


def zip_bytes(files):
    """Stored, not packed: the same files always give the same archive, and the files are packed already (.zs)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name in sorted(files):
            z.writestr(zipfile.ZipInfo(name, bs.ZIP_TIME), files[name])
    return buf.getvalue()


class Release:
    """Assets of release 'translations'. An asset is never replaced: its name has the hash of its content."""

    def __init__(self, repo, out=None):
        self.repo, self.out, self.assets = repo, out, None

    def _list(self):
        rel = bs.api_get(f"/repos/{self.repo}/releases/tags/{TAG}", allow404=True)
        return {a["name"]: a for a in (rel or {}).get("assets", [])}

    def get(self, name, make):
        if self.out:
            data = make()
            with open(os.path.join(self.out, name), "wb") as f:
                f.write(data)
            return (f"https://github.com/{self.repo}/releases/download/{TAG}/{name}", len(data),
                    hashlib.sha256(data).hexdigest())
        if self.assets is None:
            self.assets = self._list()
        if name not in self.assets:
            data = make()
            if bs._gh(["release", "view", TAG, "--repo", self.repo]).returncode:
                self._run("create", TAG, "--repo", self.repo, "--title", "Translations", "--notes", NOTES, "--prerelease")  # never "Latest"
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, name)
                with open(path, "wb") as f:
                    f.write(data)
                self._run("upload", TAG, path, "--repo", self.repo)
            self.assets = self._list()
            if self.assets[name]["digest"] != "sha256:" + hashlib.sha256(data).hexdigest():
                raise Problem(f"{name}: GitHub has another file")
        a = self.assets[name]
        return a["browser_download_url"], a["size"], a["digest"][7:]

    @staticmethod
    def _run(*args):
        r = bs._gh(["release", *args])
        if r.returncode:
            raise Problem(f"gh release {args[0]}: {r.stderr.strip()}")


# ---- the index --------------------------------------------------------------------

def gameshelf(net):
    """[(game, translation)] of all pages of both platforms."""
    out = []
    for platform in PLATFORMS:
        page = pages = 1
        while page <= pages:
            doc = net.json(f"{GAMESHELF}/games?platform={platform}&per_page=100&page={page}")
            pages, page = doc["pages"], page + 1
            for item in doc["items"]:
                game = net.json(f"{GAMESHELF}/games/{platform}/{item['slug']}")
                out += [(game, t) for t in game["translations"]]
    if not out:
        raise Problem("GameShelf answered with an empty list")
    return out


def row_of(t, rows):
    """The row of manual.json about this GameShelf record: by its number, else by its link to the same repository."""
    link = (t.get("external_url") or "").lower() + "/"
    tid = ((t.get("rom") or {}).get("title_id") or "").upper()
    for r in rows:
        if r.get("gameshelf") == t["id"]:
            return r
    for r in rows:
        if r.get("repo") and r.get("title_id") == tid and f"github.com/{r['repo']}/".lower() in link:
            return r
    return {}


def entry(ident, row, game, t, old, swuk, net, release, index_url, notes):
    """One translation with its title, or None when there is no file to offer."""
    rom = (t or {}).get("rom") or {}
    tid = (rom.get("title_id") or row.get("title_id") or "").upper()
    if not re.fullmatch(r"[0-9A-F]{16}", tid):
        raise Problem(f"title id {tid or 'is missing'}")
    version, label = game_version(rom.get("update"), version_codes(swuk, tid, row, old))

    build = None
    if row.get("index"):
        build = from_index(row, tid, net)
    elif row.get("build"):
        build = from_folder(row, tid, version, net, release, index_url)
    elif row.get("repo"):
        build = from_release(row, tid, net, notes)
    f, passport = gameshelf_file(t) if t else None, {}
    if f:
        try:
            passport = read_passport(net.zip(f["url"]), tid)
        except Problem as e:   # only a wrong file; a site that does not answer must not change the choice
            if not build:
                raise
            notes.append(f"{ident}: the file on GameShelf cannot be used: {e}")
            f = None
    if f:
        # the record of a game may say "5" while its file is still the fourth: the file knows better
        mine = passport.get("version") or t["version"]
        if build and number(mine) < number(build["translation_version"]):
            notes.append(f"{ident}: GameShelf has the file of version {mine}, its record says {t['version']}; "
                         f"the file of version {build['translation_version']} is taken from {row['repo']}")
        else:
            build = from_gameshelf(f, t, ident, passport, old, net)
    if not build:
        return None

    own, language = build.pop("_game"), build.pop("_language")
    if own and own != "*":
        version = label = own
    if label and not version:
        notes.append(f"{ident}: nobody says which version of the game {label} is")
    author = (t and (t.get("by") or ", ".join(t.get("authors") or []))) or row.get("author", "")
    out = {
        "translation_id": ident,
        "author": author,
        "display_name": display_name(author),
        "game_language": row.get("game_language") or language,
        "translation_type": KINDS.get((t or {}).get("method"), row.get("translation_type", "")),
        "has_voice": bool((t or row).get("has_voice")),
        "status": (t or row).get("status", ""),
        "source": {"id": "gameshelf", "name": "GameShelf", "url": game["url"]} if t else
                  {"id": "emuradar", "name": "EmuRadar", "url": f"https://github.com/{row['repo']}"},
        "same_as": row.get("same_as", []),
        "builds": [{"game_version": version, "version_label": label, "is_primary": True, **{
            k: v for k, v in build.items() if k not in ("game_version", "version_label", "is_primary")}}],
    }
    if tid in swuk and not out["same_as"] and not row:
        notes.append(f"{ident}: {game['title']} is on SWUK too. The same translation? Then add `same_as` to manual.json")
    title = {
        "name": game["title"] if game else row["name"],
        "platform": PLATFORMS[game["platform"]["slug"]] if game else row["platform"],
        "page_url": out["source"]["url"],
        "cover_url": (game.get("cover_small") or game.get("cover") or "") if game else "",
    }
    return tid, title, out


def flatten(index):
    return {t["translation_id"]: (tid, {k: v for k, v in title.items() if k not in ("translations", "updated_at")}, t)
            for tid, title in (index or {}).get("titles", {}).items() for t in title["translations"]}


def build_index(prev, rows, net, release, index_url):
    """(titles, notes). `prev`: the index as it is now, or None."""
    old, notes, out = flatten(prev), [], {}
    try:
        swuk = net.json(SWUK)["titles"]
    except Exception as e:  # noqa: BLE001 - the versions it explained are in the index already
        swuk = {}
        notes.append(f"SWUK does not answer: {e!r}")
    try:
        shelf = gameshelf(net)
    except Exception as e:  # noqa: BLE001
        shelf = None
        notes.append(f"GameShelf does not answer, its last entries stay: {e!r}")
        out = {i: x for i, x in old.items() if x[2]["source"]["id"] == "gameshelf"}

    jobs = [(row_of(t, rows), game, t) for game, t in shelf or []]
    seen = [row.get("id") for row, _, _ in jobs]
    jobs += [(row, None, None) for row in rows if row.get("repo") and row["id"] not in seen and row["id"] not in out]
    for row, game, t in jobs:
        ident = row.get("id") or f"gs_{t['id']}"
        try:
            made = entry(ident, row, game, t, old.get(ident, (0, 0, {}))[2], swuk, net, release, index_url, notes)
            if not made:
                notes.append(f"{ident}: {game['title']} has no file yet")
                continue
            wrong = problems({"schema": 1, "titles": {made[0]: {**made[1], "translations": [made[2]]}}})
            if wrong:
                raise Problem("; ".join(wrong))
            out[ident] = made
        except Exception as e:  # noqa: BLE001 - one bad record must not stop the others
            notes.append(f"{ident}: {e if isinstance(e, Problem) else repr(e)}" + ("; the last entry stays" if ident in old else ""))
            if ident in old:
                out[ident] = old[ident]

    titles = {}
    for ident, (tid, title, t) in sorted(out.items(), key=lambda x: (x[1][0], x[0])):
        to = titles.setdefault(tid, {**title, "updated_at": 0, "translations": []})
        to["translations"].append(t)
        to["updated_at"] = max([to["updated_at"], *(b["updated_at"] for b in t["builds"])])
    return titles, notes


def problems(index):
    """What Kefir Hub would not read (mod_update.cpp: ReadCatalog, mod_translation.hpp: ReadPassport)."""
    out = []
    if index.get("schema") != 1:
        out.append("schema is not 1")
    for tid, title in index.get("titles", {}).items():
        where = f"{tid}:"
        if not re.fullmatch(r"[0-9A-F]{16}", tid):
            out.append(f"{where} not a title id")
        if not title.get("name") or title.get("platform") not in PLATFORMS.values():
            out.append(f"{where} no name or platform")
        for t in title["translations"]:
            where = f"{tid} {t.get('translation_id')}:"
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", t.get("translation_id") or ""):
                out.append(f"{where} bad id")
            if not 0 < len(t.get("display_name", "").encode()) <= 64:
                out.append(f"{where} bad name")
            if not t.get("builds"):
                out.append(f"{where} no builds")
            for u in (t["source"]["url"], title.get("page_url"), title.get("cover_url") or "https://"):
                if not (u or "").startswith("https://"):
                    out.append(f"{where} {u} is not https")
            for b in t.get("builds", []):
                if not b["url"].startswith("https://") or len(b["url"]) > 1024:
                    out.append(f"{where} bad url {b['url']}")
                if not isinstance(b["size"], int) or b["size"] <= 0 or not isinstance(b["updated_at"], int):
                    out.append(f"{where} bad size or date")
                if not re.fullmatch(r"[ -~]{1,16}", b["translation_version"]) or not re.fullmatch(r"[ -~]{0,32}", b["game_version"]):
                    out.append(f"{where} bad version")
                for k in ("content_sha256", "archive_sha256"):
                    if not re.fullmatch(r"[0-9a-f]{64}", b[k]):
                        out.append(f"{where} bad {k}")
    return out


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check(path, urls):
    index = load(path)
    wrong = problems(index)
    for tid, title in index["titles"].items():
        for t in title["translations"]:
            for b in t["builds"]:
                line = f"{tid} {t['translation_id']:36} {t['source']['id']:9} v{b['translation_version']:6} " \
                       f"game {b['game_version'] or '?':6} {b['size']:>10} {title['name']}"
                if urls:
                    size = bs.RangeFile(b["url"])._size
                    line += f" | answers, {size}"
                    if size != b["size"]:
                        wrong.append(f"{t['translation_id']}: the file has {size} bytes, the index says {b['size']}")
                print(line)
    print("\n".join(wrong) or "the index is correct")
    return 1 if wrong else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--repo", default="rashevskyv/emuradar-store")
    p.add_argument("--no-upload", action="store_true")
    p.add_argument("--out", default=os.path.join(bs.ROOT, "out"), help="with --no-upload: where to write")
    p.add_argument("--check", metavar="FILE")
    p.add_argument("--urls", action="store_true", help="with --check: ask every archive for its size")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if a.check:
        return check(a.check, a.urls)

    live = os.path.join(bs.ROOT, "translations", "index.json")
    path = os.path.join(a.out, "index.json") if a.no_upload else live
    os.makedirs(os.path.dirname(path), exist_ok=True)
    prev = load(live) if os.path.exists(live) else None
    titles, notes = build_index(prev, load(os.path.join(bs.ROOT, "translations", "manual.json")), Net(),
                                Release(a.repo, a.out if a.no_upload else None),
                                f"https://raw.githubusercontent.com/{a.repo}/main/translations/index.json")
    count = sum(len(t["translations"]) for t in titles.values())
    text = "\n".join([f"{count} translations of {len(titles)} games", *(f"- {n}" for n in notes)])
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    if not titles:
        return 1
    if prev and prev["titles"] == titles and not a.no_upload:
        print("no changes")
        return 0
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"schema": 1, "generated_at": int(time.time()), "site": f"https://github.com/{a.repo}", "titles": titles},
                  f, ensure_ascii=False, indent=1)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
