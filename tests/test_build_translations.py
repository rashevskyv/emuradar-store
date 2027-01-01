"""Offline tests of build_translations.py. The records are shortened copies of real ones (2027-01-01)."""
import copy
import hashlib
import io
import json
import os
import sys
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_translations as bt  # noqa: E402

TOTK, OOT, BIO, ROR = "0100F2C0115B6000", "0400486024DEC000", "0100AD10102B2000", "0100D1801A0F4000"
ROWS = [r for r in bt.load(os.path.join(bt.bs.ROOT, "translations", "manual.json"))
        if r["id"] in ("gs_345", "gs_234", "gs_275", "rashevskyv-bioshock-remastered-uk")]
GS, RAW = bt.GAMESHELF, "https://raw.githubusercontent.com/rashevskyv"


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def passport(version, **update):
    return json.dumps({"format": 1, "translation": {"name": "Українізація", "version": version}, "update": update}).encode()


def totk_zip(version):
    return make_zip({f"atmosphere/contents/{TOTK}/enabled_Ukrainian/kefir_translation.json": passport(version),
                     f"atmosphere/contents/{TOTK}/romfs/a.zs": b"text " + version.encode()})


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def site_file(n, data):
    return {"id": n, "filename": f"{n}.zip", "format": "zip", "kind": "patch", "size": len(data),
            "sha1": hashlib.sha1(data).hexdigest(), "url": f"https://gameshelf.com.ua/download/{n}/"}


def record(n, tid, update, version, by, files=(), **more):
    return {"id": n, "status": "wip", "method": "ai_proof", "has_voice": False, "version": version, "by": by, "source_lang": "EN",
            "external_url": None, "updated_at": "2026-12-29T23:21:06Z", "rom": {"title_id": tid, "update": update},
            "files": list(files), **more}


class FakeNet:
    """Answers from a dict; counts the files it gave away whole."""

    def __init__(self):
        self.old_totk, self.new_totk, self.ror = totk_zip("4"), totk_zip("5"), make_zip({f"atmosphere/contents/{ROR}/romfs/lang.json": b"{}"})
        self.oot = {"files/enabled_Ukrainian/kefir_translation.json": passport("9"), "files/romfs/Mals/EUru.zs": b"mals",
                    "files/romfs/translation.json": b"a file of the game"}
        self.games = {
            ("switch", "totk"): ("Tears of the Kingdom", record(345, TOTK, "v1.5.0", "5", "Picoripi", [site_file(466, self.old_totk)])),
            ("switch", "ror"): ("Risk of Rain Returns", record(275, ROR, "v196608", "1.0", "byBakAI", [site_file(273, self.ror)], method="ai")),
            ("switch2", "oot"): ("Ocarina of Time", record(234, OOT, "v131072", "9", "Picoripi")),
        }
        self.bio = {"schema": 1, "titles": {BIO: {"translations": [{
            "translation_id": "rashevskyv-bioshock-remastered-uk", "display_name": "Українізація", "game_language": "en-US",
            "builds": [{"game_version": "1.0.2", "translation_version": "2", "content_sha256": "9" * 64, "archive_sha256": "c" * 64,
                        "size": 931073722, "updated_at": 1798797838, "url": "https://github.com/x/releases/download/v2/b.zip"}]}]}}}
        self.down, self.whole = set(), []

    def json(self, url):
        if any(url.startswith(d) for d in self.down):
            raise OSError("down")
        if url == bt.SWUK:
            return {"titles": {ROR: {"translations": [{"builds": [{"version_label": "1.0.5 (v196608)"}]}]}}}
        if url.startswith(f"{GS}/games?"):
            platform = url.split("platform=")[1].split("&")[0]
            return {"pages": 1, "items": [{"slug": s} for p, s in self.games if p == platform]}
        if url.startswith(f"{GS}/games/"):
            platform, slug = url.split("/")[-2:]
            title, t = self.games[platform, slug]
            return {"title": title, "platform": {"slug": platform}, "url": f"https://gameshelf.com.ua/{platform}/{slug}/",
                    "cover_small": "https://gameshelf.com.ua/c.webp", "translations": [copy.deepcopy(t)]}
        if url == f"{RAW}/BioShockRemastered-Ukrainian-translation/HEAD/index.json":
            return copy.deepcopy(self.bio)
        raise OSError(url)

    def api(self, path):
        if "ZeldaTotK" in path:
            return {"tag_name": "v5", "assets": [
                {"name": f"ZeldaTotK_UA_{n}_LayeredFS.zip", "size": len(self.new_totk), "updated_at": "2026-12-29T23:22:31Z",
                 "digest": "sha256:" + hashlib.sha256(self.new_totk).hexdigest(), "browser_download_url": f"https://github.com/totk/{n}.zip"}
                for n in ("Switch_1.5.0", "Switch2_1.4.3")]}
        if "/commits?" in path:
            return [{"sha": "abc", "commit": {"committer": {"date": "2026-12-29T23:00:00Z"}}}]
        return {"truncated": False, "tree": [{"type": "blob", "path": p, "sha": blob(d)} for p, d in self.oot.items()]
                + [{"type": "blob", "path": "README.md", "sha": "0"}]}

    def read(self, url):
        self.whole.append(url)
        if url.startswith("https://gameshelf.com.ua/download/"):
            return {"466": self.old_totk, "273": self.ror}[url.split("/")[-2]]
        return self.oot["files/" + url.split("/files/", 1)[1]]

    def zip(self, url):
        data = {"https://gameshelf.com.ua/download/466/": self.old_totk, "https://gameshelf.com.ua/download/273/": self.ror,
                "https://gameshelf.com.ua/download/600/": getattr(self, "bad", b"")}
        return zipfile.ZipFile(io.BytesIO(data.get(url, self.new_totk)))


class FakeRelease:
    def __init__(self):
        self.assets = {}

    def get(self, name, make):
        data = self.assets.setdefault(name, None) or make()
        self.assets[name] = data
        return f"https://github.com/r/releases/download/translations/{name}", len(data), hashlib.sha256(data).hexdigest()


class Index(unittest.TestCase):
    def setUp(self):
        self.net, self.release = FakeNet(), FakeRelease()

    def build(self, prev=None):
        titles, self.notes = bt.build_index(prev, ROWS, self.net, self.release, "https://example.org/index.json")
        index = {"schema": 1, "titles": titles}
        self.assertEqual(bt.problems(index), [])
        return index

    @staticmethod
    def one(index, tid):
        t, = index["titles"][tid]["translations"]
        return t, t["builds"][0]

    def test_gameshelf_page_with_the_newer_file_of_the_repository(self):
        t, b = self.one(self.build(), TOTK)
        self.assertEqual((t["translation_id"], t["source"]["id"], t["same_as"]), ("gs_345", "gameshelf", ["tr_6fc71da8"]))
        self.assertEqual((b["translation_version"], b["game_version"], b["url"]), ("5", "1.5.0", "https://github.com/totk/Switch_1.5.0.zip"))
        self.assertTrue(any("file of version 4" in n for n in self.notes), self.notes)
        self.assertNotIn("https://gameshelf.com.ua/download/466/", self.net.whole)

    def test_gameshelf_file_wins_when_it_is_not_older(self):
        self.net.old_totk = totk_zip("5.0")
        self.net.games["switch", "totk"][1]["files"] = [site_file(466, self.net.old_totk)]
        self.assertEqual(self.one(self.build(), TOTK)[1]["url"], "https://gameshelf.com.ua/download/466/")

    def test_translation_of_another_author(self):
        t, b = self.one(self.build(), ROR)
        self.assertEqual((t["translation_type"], t["same_as"], t["display_name"]), ("ai", ["tr_80ea1775"], "Українізація (byBakAI)"))
        self.assertEqual((b["game_version"], b["version_label"], b["translation_version"]), ("1.0.5", "1.0.5 (v196608)", "1.0"))
        self.assertEqual(b["archive_sha256"], hashlib.sha256(self.net.ror).hexdigest())

    def test_damaged_download_is_not_offered(self):
        self.net.games["switch", "ror"][1]["files"][0]["sha1"] = "0" * 40
        self.assertNotIn(ROR, self.build()["titles"])

    def test_archive_made_from_the_repository(self):
        t, b = self.one(self.build(), OOT)
        self.assertEqual((b["translation_version"], b["game_version"], b["version_label"]), ("9", "", "v131072"))
        (name, data), = self.release.assets.items()
        self.assertTrue(name.startswith("gs_234_9_"))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = f"kaihen/contents/{OOT}/"
            self.assertEqual(sorted(z.namelist()), [root + "romfs/Mals/EUru.zs", root + "romfs/translation.json", root + "translation.json"])
            inside = json.loads(z.read(root + "translation.json"))
        self.assertEqual(inside["update"]["translation_id"], "gs_234")
        self.assertEqual(inside["update"]["content_sha256"], b["content_sha256"])
        self.assertEqual((inside["translation"]["version"], inside["translation"]["game_language"]), ("9", "ru"))
        again = FakeRelease()
        self.release = again
        self.build()
        self.assertEqual(again.assets, {name: data})

    def test_gameshelf_file_for_a_patcher_does_not_hide_the_repository(self):
        patcher = make_zip({"Zelda_UA_v4/files/romfs/Mals/EUru.zs": b"old"})
        self.net.games["switch2", "oot"][1]["files"] = [site_file(600, patcher)]
        self.net.bad = patcher
        self.assertEqual(self.one(self.build(), OOT)[1]["translation_version"], "9")
        self.assertTrue(any("cannot be used" in n for n in self.notes), self.notes)

    def test_record_of_the_repository_is_taken_as_it_is(self):
        t, b = self.one(self.build(), BIO)
        self.assertEqual((t["source"]["id"], t["has_voice"], t["same_as"]), ("emuradar", True, []))
        self.assertEqual((b["content_sha256"], b["archive_sha256"], b["size"]), ("9" * 64, "c" * 64, 931073722))

    def test_second_run_changes_nothing_and_downloads_no_archive(self):
        first = self.build()
        self.net.whole.clear()
        self.assertEqual(self.build(first), first)
        self.assertEqual([u for u in self.net.whole if "gameshelf" in u], [])

    def test_sites_that_do_not_answer_remove_nothing(self):
        first = self.build()
        self.net.down = {GS, bt.SWUK, RAW}
        self.assertEqual(self.build(first), first)
        self.net.down = {bt.SWUK}
        self.assertEqual(self.build(first), first)   # "v196608" is still 1.0.5

    def test_first_run_without_gameshelf_has_the_owners_translations(self):
        self.net.down = {GS}
        index = self.build()
        self.assertEqual(sorted(index["titles"]), sorted([TOTK, OOT, BIO]))
        self.assertEqual(self.one(index, TOTK)[0]["source"]["id"], "emuradar")
        self.assertEqual(self.one(index, TOTK)[0]["translation_id"], "gs_345")

    def test_translation_taken_off_gameshelf_leaves(self):
        first = self.build()
        del self.net.games["switch", "ror"]
        self.assertNotIn(ROR, self.build(first)["titles"])

    def test_id_stays_when_the_translation_comes_to_gameshelf(self):
        link = "https://github.com/rashevskyv/BioShockRemastered-Ukrainian-translation/releases/latest"
        self.net.games["switch", "bio"] = ("BioShock Remastered", record(500, BIO, "1.0.2", "2", "Екзордіум, InKviZ", external_url=link))
        t, _ = self.one(self.build(), BIO)
        self.assertEqual((t["translation_id"], t["source"]["id"]), ("rashevskyv-bioshock-remastered-uk", "gameshelf"))


class Rules(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(bt.number("1.0"), bt.number("v1"))
        self.assertLess(bt.number("9"), bt.number("10"))
        self.assertEqual(bt.number("beta"), ())
        self.assertEqual(bt.game_version("v1.1.0", {}), ("1.1.0", "1.1.0"))
        self.assertEqual(bt.game_version("v131072", {}), ("", "v131072"))

    def test_archive_of_another_game_is_refused(self):
        with self.assertRaises(bt.Problem):
            bt.read_passport(zipfile.ZipFile(io.BytesIO(totk_zip("5"))), ROR)

    def test_new_passport_wins_and_loader_folders_count(self):
        z = make_zip({f"atmosphere/contents/{BIO}/kefir_translation.json": passport("1"), f"atmosphere/contents/{BIO}/translation.json": passport("2"),
                      f"atmosphere/contents/{BIO}/romfs/translation.json": passport("7")})
        self.assertEqual(bt.read_passport(zipfile.ZipFile(io.BytesIO(z)), BIO)["version"], "2")
        z = make_zip({"nx2-flow/0400380020056000/mods/kefir_translation.json": passport("5")})
        self.assertEqual(bt.read_passport(zipfile.ZipFile(io.BytesIO(z)), "0400380020056000")["version"], "5")

    def test_problems_are_found(self):
        good = {"translation_id": "gs_1", "display_name": "x", "source": {"url": "https://a"}, "builds": [
            {"url": "https://a", "size": 1, "updated_at": 1, "translation_version": "1", "game_version": "", "content_sha256": "a" * 64, "archive_sha256": "a" * 64}]}
        index = {"schema": 1, "titles": {TOTK: {"name": "n", "platform": "switch1", "page_url": "https://a", "translations": [good]}}}
        self.assertEqual(bt.problems(index), [])
        for key, value in (("url", "http://a"), ("size", 0), ("translation_version", "1" * 17), ("archive_sha256", "")):
            bad = copy.deepcopy(index)
            bad["titles"][TOTK]["translations"][0]["builds"][0][key] = value
            self.assertTrue(bt.problems(bad), key)


if __name__ == "__main__":
    unittest.main()
