"""build_store.py: asset picking, mini zip layout, repo.json fields, HTTP Range reader. Offline."""
import http.server
import io
import json
import os
import sys
import threading
import unittest
import zipfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
import build_store as bs  # noqa: E402


def make_zip(members):
    """members: {name: bytes}. Returns zip bytes (STORED so Range tests see real sizes)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def asset(name, size=None, url=None):
    return {"name": name, "size": size or 1, "browser_download_url": url or f"https://example.invalid/{name}"}


def fake_open(blobs):
    """open_zip stand-in: asset name -> ZipFile over in-memory bytes."""
    return lambda a: zipfile.ZipFile(io.BytesIO(blobs[a["name"]]))


class Picking(unittest.TestCase):
    def test_bare_nro_asset_wins_over_zip(self):
        assets = [asset("port-switch.zip"), asset("port.nro", 500)]
        a, member, size = bs.pick_source(assets, "o/port", "port", fake_open({}))
        self.assertEqual((a["name"], member, size), ("port.nro", None, 500))

    def test_switch2_builds_are_not_for_switch1(self):
        a, _, _ = bs.pick_source([asset("cemu-nx2.nro", 900), asset("cemu.nro", 800)], "o/Cemu-nx", "cemu-nx", fake_open({}))
        self.assertEqual(a["name"], "cemu.nro")
        with self.assertRaisesRegex(bs.Skip, "only a Switch 2 build"):
            bs.pick_source([asset("dkc2-ounce.nro", 900)], "o/dkc2", "dkc2", fake_open({}))
        blobs = {"g.zip": make_zip({"g-switch2.nro": b"2" * 90, "g.nro": b"1" * 50})}
        self.assertEqual(bs.pick_source([asset("g.zip")], "o/g", "g", fake_open(blobs))[1], "g.nro")
        for name in ("Ounce2NX.nro", "srb2switch22.nro", "bouncemasters_nx.nro", "game-switch.nro"):
            self.assertFalse(bs.is_switch2(name), name)

    def test_small_helper_nro_does_not_hide_the_packed_game(self):
        blobs = {"sotn-switch1.zip": make_zip({"sotn-0.8.nro": b"G" * 2000})}
        a, member, _ = bs.pick_source([asset("sotn-check.nro", 1000), asset("sotn-switch1.zip"), asset("sotn-switch2.zip")],
                                      "o/sotn-decomp", "sotn-decomp", fake_open(blobs))
        self.assertEqual((a["name"], member), ("sotn-switch1.zip", "sotn-0.8.nro"))

    def test_nro_inside_zip(self):
        blobs = {"port.zip": make_zip({"readme.txt": b"hi", "bin/port.nro": b"N" * 40})}
        a, member, size = bs.pick_source([asset("port.zip")], "o/port", "port", fake_open(blobs))
        self.assertEqual((a["name"], member, size), ("port.zip", "bin/port.nro", 40))

    def test_release_build_wins_over_larger_debug_build(self):
        blobs = {"halo-switch-debug.zip": make_zip({"halo.nro": b"D" * 100}),
                 "halo-switch-release.zip": make_zip({"halo.nro": b"R" * 50})}
        assets = [asset(name) for name in blobs]
        selected, member, size = bs.pick_source(assets, "o/halo-ce-universal", "halo-ce-universal", fake_open(blobs))
        self.assertEqual((selected["name"], member, size), ("halo-switch-release.zip", "halo.nro", 50))
        selected, _, _ = bs.pick_source(assets[:1], "o/halo", "halo", fake_open(blobs))
        self.assertEqual(selected["name"], "halo-switch-debug.zip")

    def test_several_nro_best_name_match_then_largest(self):
        blobs = {"all.zip": make_zip({"debug-tool.nro": b"x" * 10, "__MACOSX/port.nro": b"y" * 99,
                                      "dolphin-nx.nro": b"z" * 5, "big.nro": b"w" * 50})}
        a, member, _ = bs.pick_source([asset("all.zip")], "o/dolphin-nx", "dolphin", fake_open(blobs))
        self.assertEqual(member, "dolphin-nx.nro")
        blobs = {"all.zip": make_zip({"aaa.nro": b"x" * 10, "zzz.nro": b"y" * 50})}
        a, member, _ = bs.pick_source([asset("all.zip")], "o/other", "other", fake_open(blobs))
        self.assertEqual(member, "zzz.nro")

    def test_unsupported_archives_are_skipped_with_reason(self):
        with self.assertRaises(bs.Skip) as cm:
            bs.pick_source([asset("port.rar")], "o/p", "p", fake_open({}))
        self.assertIn("not supported", str(cm.exception))

    def test_tar_and_7z_archives_give_their_nro(self):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            info = tarfile.TarInfo("dir/game.nro")
            info.size = 3
            t.addfile(info, io.BytesIO(b"abc"))
        a = asset("game.tar.gz")
        a["browser_download_url"] = "http://x/game.tar.gz"
        bs._ARCHIVE.update(url=a["browser_download_url"], data=buf.getvalue())
        got = bs.pick_source([a], "o/p", "game", fake_open({}))
        self.assertEqual(got[1], "dir/game.nro")
        self.assertEqual(bs.fetch_nro(a, got[1], fake_open({})), b"abc")

    def test_zip_without_nro_reason(self):
        blobs = {"src.zip": make_zip({"main.cpp": b"int main(){}"})}
        with self.assertRaises(bs.Skip) as cm:
            bs.pick_source([asset("src.zip")], "o/p", "p", fake_open(blobs))
        self.assertIn("no .nro", str(cm.exception))

    def test_no_assets_reason(self):
        with self.assertRaises(bs.Skip):
            bs.pick_source([asset("notes.txt")], "o/p", "p", fake_open({}))

    def test_broken_zip_does_not_stop_other_zips(self):
        blobs = {"bad.zip": b"not a zip", "good.zip": make_zip({"p.nro": b"n"})}
        a, member, _ = bs.pick_source([asset("bad.zip"), asset("good.zip")], "o/p", "p", fake_open(blobs))
        self.assertEqual((a["name"], member), ("good.zip", "p.nro"))


class MiniZip(unittest.TestCase):
    def test_layout_manifest_and_info(self):
        data, path = bs.build_zip("dolphin-nx", "Dolphin", "v1.2", "dolphin.nro", b"NRO0")
        self.assertEqual(path, "switch/dolphin-nx/dolphin.nro")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(sorted(z.namelist()), ["info.json", "manifest.install", "switch/dolphin-nx/dolphin.nro"])
            self.assertEqual(z.read("switch/dolphin-nx/dolphin.nro"), b"NRO0")
            self.assertEqual(z.read("manifest.install"), b"U: switch/dolphin-nx/dolphin.nro\n")
            self.assertEqual(json.loads(z.read("info.json")),
                             {"version": "v1.2", "name": "dolphin-nx", "title": "Dolphin"})

    def test_manifest_lines_match_installer_rules(self):
        for line in bs.manifest_text(["switch/a/a.nro"]).splitlines():
            self.assertGreater(len(line), 3)
            self.assertEqual(line[1:3], ": ")
            self.assertNotEqual(line[3], "/")

    def test_zip_bytes_are_reproducible(self):
        a, _ = bs.build_zip("x", "X", "1", "x.nro", b"abc")
        b, _ = bs.build_zip("x", "X", "1", "x.nro", b"abc")
        self.assertEqual(a, b)


class RepoEntry(unittest.TestCase):
    def test_fields(self):
        e = {"name": "dolphin-nx", "title": "Dolphin", "repo": "NaGaa95/dolphin-nx", "section": "Emulators"}
        rel = {"tag_name": "v2.0", "published_at": "2026-10-07T10:00:00Z", "body": "notes"}
        entry = bs.repo_entry(e, rel, 2048 * 3, 1024 * 10, "d41d8cd9", "/switch/dolphin-nx/dolphin.nro",
                              "https://github.com/rashevskyv/emuradar-store/releases/download/store/dolphin-nx.zip")
        self.assertEqual(entry["category"], "port")
        self.assertEqual(entry["updated"], "07/10/2026")
        self.assertEqual((entry["filesize"], entry["extracted"]), (6, 10))
        self.assertEqual(entry["author"], "NaGaa95")
        self.assertEqual(entry["url"], "https://github.com/NaGaa95/dolphin-nx")
        self.assertEqual(entry["description"], "Switch port: Emulators")
        self.assertEqual(entry["binary"], "/switch/dolphin-nx/dolphin.nro")
        self.assertEqual(entry["download"],
                         "https://github.com/rashevskyv/emuradar-store/releases/download/store/dolphin-nx.zip")
        self.assertEqual(entry["version"], "v2.0")
        for key in ("name", "title", "md5", "details", "changelog", "license", "screens", "app_dls"):
            self.assertIn(key, entry)

    def test_manual_description_wins(self):
        e = {"name": "a", "repo": "o/a", "section": "PC", "description": "Mine"}
        entry = bs.repo_entry(e, {}, 1, 1, "x", "/switch/a/a.nro", "u")
        self.assertEqual(entry["description"], "Mine")
        self.assertEqual(entry["updated"], "")

    def test_github_description_keeps_manual_text(self):
        orig = bs.api_get
        bs.api_get = lambda *a, **k: {"description": "From GitHub"}
        try:
            entry = {"description": "Mine", "details": "Mine", "url": "u"}
            bs.apply_description(entry, {"repo": "o/a", "description": "Mine"})
            self.assertEqual(entry["description"], "Mine")
            self.assertTrue(entry["details"].startswith("From GitHub"))
        finally:
            bs.api_get = orig


class ManualOnlyPackage(unittest.TestCase):
    """A repo that only manual.json lists still becomes a port package with its fields."""

    def test_manual_repo_becomes_port_package(self):
        import catalog
        cat = catalog.build_catalog("# SwitchPorts\n", [{"repo": "p/new-port", "section": "PC", "title": "New Port"}])
        e = cat["entries"][0]
        entry = bs.repo_entry(e, {"tag_name": "v1", "published_at": "2026-10-01T00:00:00Z"},
                              10240, 2048, "md5", "/switch/new-port/new-port.nro", "u")
        self.assertEqual((entry["category"], entry["name"], entry["title"], entry["author"]),
                         ("port", "new-port", "New Port", "p"))
        self.assertEqual(entry["description"], "Switch port: PC")

    def test_disabled_manual_row_has_no_package(self):
        import catalog
        cat = catalog.build_catalog("# SwitchPorts\n", [{"repo": "p/new-port", "disabled": True}])
        self.assertEqual(cat["entries"], [])


class RangeReader(unittest.TestCase):
    """A local HTTP server with Range support; counts the bytes it sends."""

    @classmethod
    def setUpClass(cls):
        cls.payload = make_zip({"filler.bin": os.urandom(3 * 1024 * 1024), "switch/p/p.nro": b"NRO" * 1000})
        cls.served = 0
        cls.range_ok = True
        outer = cls

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = outer.payload
                rng = self.headers.get("Range")
                if rng and outer.range_ok:
                    first, last = rng.split("=", 1)[1].split("-")
                    first = int(first)
                    last = min(int(last), len(data) - 1)
                    chunk = data[first:last + 1]
                    code = 206
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
                else:
                    chunk = data
                    code = 200
                    self.send_response(200)
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                if code == 206:  # only ranged reads count; full bodies may be left unread
                    outer.served += len(chunk)
                self.wfile.write(chunk)

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/asset.zip"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        RangeReader.served = 0
        RangeReader.range_ok = True

    def test_reads_only_the_member_not_the_whole_zip(self):
        with zipfile.ZipFile(bs.RangeFile(self.url)) as zf:
            self.assertEqual(zf.read("switch/p/p.nro"), b"NRO" * 1000)
        self.assertLess(RangeReader.served, len(self.payload) // 10)

    def test_seek_tell_and_partial_reads(self):
        f = bs.RangeFile(self.url)
        f.seek(-22, 2)
        self.assertEqual(len(f.read(22)), 22)
        f.seek(5)
        self.assertEqual(f.tell(), 5)
        self.assertEqual(f.read(10), self.payload[5:15])
        self.assertEqual(f.read(-1)[:4], self.payload[15:19])

    def test_server_without_range_raises_unsupported(self):
        RangeReader.range_ok = False
        with self.assertRaises(bs.RangeUnsupported):
            bs.RangeFile(self.url)

    def test_open_remote_zip_falls_back_for_small_assets(self):
        RangeReader.range_ok = False
        small = asset("asset.zip", size=1024, url=self.url)
        with bs.open_remote_zip(small) as zf:
            self.assertIn("switch/p/p.nro", zf.namelist())

    def test_open_remote_zip_refuses_big_full_download(self):
        RangeReader.range_ok = False
        big = asset("asset.zip", size=bs.FULL_DOWNLOAD_LIMIT + 1, url=self.url)
        with self.assertRaises(bs.Skip):
            bs.open_remote_zip(big)


class FilesEntry(unittest.TestCase):
    """A manual.json "files" entry: several assets, each at its own card path; the first is the binary."""

    def test_zip_has_every_file_and_manifest(self):
        e = {"name": "shell", "title": "Shell", "files": [
            {"asset": "sw.nro", "path": "switch/shell/shell.nro"},
            {"asset": "core.nsp", "path": "atmosphere/contents/1/exefs.nsp"},
            {"asset": "core.nsp", "path": "config/shell/core.nsp"}]}
        rel = {"assets": [asset("sw.nro"), asset("core.nsp")]}
        calls = []
        old, bs.download = bs.download, lambda url: calls.append(url) or url.encode()
        try:
            files, (data, binary) = bs.files_zip(e, rel, "v1")
        finally:
            bs.download = old
        self.assertEqual(binary, "switch/shell/shell.nro")
        self.assertEqual(len(calls), 2)  # a repeated asset is fetched once
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.read("config/shell/core.nsp"), z.read("atmosphere/contents/1/exefs.nsp"))
            self.assertEqual(z.read("manifest.install").decode().splitlines(),
                             ["U: switch/shell/shell.nro", "U: atmosphere/contents/1/exefs.nsp", "U: config/shell/core.nsp"])
        self.assertEqual(bs.manual_files(e)[0], "switch/shell/shell.nro")
        self.assertIsNone(bs.manual_files({"name": "x"}))

    def test_missing_asset_skips(self):
        e = {"name": "shell", "files": [{"asset": "gone.nro", "path": "a"}]}
        with self.assertRaises(bs.Skip):
            bs.files_zip(e, {"assets": []}, "v1")


if __name__ == "__main__":
    unittest.main()


def test_switch2_entry_is_a_checked_direct_download():
    def rel(*names, digest="sha256:" + "a" * 64):
        return {"tag_name": "v1", "published_at": "2026-12-01T00:00:00Z",
                "assets": [{**asset(n, 7), "digest": digest} for n in names]}
    e = {"repo": "o/game-nx", "name": "game-nx", "title": "Game", "section": "PC"}
    got = bs.switch2_entry(e, rel("game.nro", "game-switch2.nro"))
    assert (got["asset"], got["sha256"], got["target"], got["updated"]) == ("game-switch2.nro", "a" * 64, "sdmc:/switch/game-nx", "01/12/2026")
    assert bs.switch2_entry(e, rel("game-nx-rus-switch2.nro", "game-nx-switch2.nro"))["asset"] == "game-nx-switch2.nro"
    assert bs.switch2_entry(e, rel("game.nro", "game.zip")) is None      # Switch 1 only
    assert bs.switch2_entry(e, rel("game-switch2.nro", digest=None)) is None     # nothing to check the download with
    assert bs.switch2_entry({**e, "repo": "o/game-nx2"}, rel("game.nro"))["asset"] == "game.nro"


@pytest.mark.parametrize("members, target, prefix", [
    (["switch/Game/", "switch/Game/g.nro", "switch/Game/data/x.bin"], "sdmc:/switch/Game", "switch/Game/"),
    (["g.nro", "LICENSE"], "sdmc:/switch/game-nx", None),
    (["switch/a/g.nro", "atmosphere/x"], None, None),      # files in two places
    (["switch/g.nro"], None, None),                        # would mix with other apps
    (["exefs/main"], None, None),
])
def test_switch2_zip_is_listed_with_its_folder(members, target, prefix):
    rel = {"tag_name": "v1", "published_at": "2026-12-01T00:00:00Z",
           "assets": [{**asset(n, 7), "digest": "sha256:" + "a" * 64} for n in ("game.nro", "game-switch2.zip")]}
    e = {"repo": "o/game-nx", "name": "game-nx", "title": "Game"}
    got = bs.switch2_entry(e, rel, lambda a: zipfile.ZipFile(io.BytesIO(make_zip({m: b"" for m in members}))))
    assert (got and (got["asset"], got["target"], got.get("stripPrefix"))) == (target and ("game-switch2.zip", target, prefix))


def test_switch2_titles_are_unique(tmp_path):
    (tmp_path / "packages" / "a").mkdir(parents=True)
    (tmp_path / "packages" / "a" / "icon.png").write_bytes(b"x")
    got = bs.switch2_list({n: {"name": n, "title": "Blur", "author": n.upper()} for n in ("b", "a")}, str(tmp_path), "o/s")
    assert got[0]["icon"].endswith("/o/s/main/packages/a/icon.png") and "icon" not in got[1]
    assert [e["title"] for e in got] == ["Blur", "Blur (B)"]


def test_old_package_with_a_switch2_binary_is_built_again(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "latest_release", lambda repo: {"tag_name": "1", "assets": [asset("x-nx2.nro", 9), asset("x.nro", 8)]})
    monkeypatch.setattr(bs, "download", lambda url: b"NRO")
    monkeypatch.setattr(bs, "apply_description", lambda entry, e: None)
    old = {"name": "x", "version": "1", "download": "http://x/x.zip", "category": "port", "binary": "/switch/x/x-nx2.nro"}
    switch2 = {"x": {"stale": 1}}
    entry, built = bs.process_entry({"repo": "o/x", "name": "x"}, old, "o/s", str(tmp_path / "zips"), {"x.zip": "store"}, switch2)
    assert built and entry["binary"] == "/switch/x/x.nro" and entry["download"].endswith("/store/x.zip")
    assert switch2 == {}


def test_windows_zip_path_gives_a_plain_binary(monkeypatch, tmp_path):
    zip_asset = asset("x.zip", 9)
    monkeypatch.setattr(bs, "latest_release", lambda repo: {"tag_name": "1", "assets": [zip_asset]})
    monkeypatch.setattr(bs, "pick_source", lambda *a: (zip_asset, "switch\\x\\x.nro", 3))
    monkeypatch.setattr(bs, "fetch_nro", lambda *a: b"NRO")
    monkeypatch.setattr(bs, "apply_description", lambda entry, e: None)
    old = {"name": "x", "version": "1", "download": "http://x/x.zip", "category": "port", "binary": "/switch/x/switch\\x\\x.nro"}
    entry, built = bs.process_entry({"repo": "o/x", "name": "x"}, old, "o/s", str(tmp_path / "zips"), {"x.zip": "store"})
    assert built and entry["binary"] == "/switch/x/x.nro"


def test_repo_named_for_switch2_leaves_the_switch1_list(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "latest_release", lambda repo: {"tag_name": "1", "assets": [{**asset("game.nro", 9), "digest": "sha256:ab"}]})
    old = {"name": "x", "version": "1", "download": "http://x/x.zip", "binary": "/switch/x/game.nro"}
    switch2 = {}
    with pytest.raises(bs.Skip, match="only a Switch 2 build"):
        bs.process_entry({"repo": "o/x-NX2", "name": "x"}, old, "o/s", str(tmp_path / "zips"), {"x.zip": "store"}, switch2)
    assert switch2["x"]["asset"] == "game.nro"


def test_new_zips_go_to_the_next_release_when_one_is_full(monkeypatch):
    monkeypatch.setattr(bs, "TAG_LIMIT", 2)
    have = {"a.zip": "store", "b.zip": "store"}
    assert [bs.store_tag_for(n, have) for n in ("a", "c", "d", "e", "c")] == ["store", "store-2", "store-2", "store-3", "store-2"]
    assert bs.store_tag_for("a", None) == "store"


def test_unchanged_package_takes_a_new_manual_category(monkeypatch, tmp_path):
    import build_store as b
    monkeypatch.setattr(b, "latest_release", lambda repo: {"tag_name": "0.8.2"})
    monkeypatch.setattr(b, "ensure_icon", lambda out, old: None)
    old = {"name": "tico", "version": "0.8.2", "download": "http://x/tico.zip", "category": "port", "description": "d"}
    entry, built = b.process_entry({"repo": "o/tico", "name": "tico", "category": "emu"}, old, "o/s", str(tmp_path), {"tico.zip"})
    assert not built and entry["category"] == "emu"
    assert old["category"] == "port"


def test_nro_icon_reads_aset_block():
    import struct
    import build_store as b
    jpg = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"icon"
    body = bytearray(0x20)
    body[0x10:0x14] = b"NRO0"
    struct.pack_into("<I", body, 0x18, len(body))
    aset = b"ASET" + bytes(4) + struct.pack("<QQ", 0x38, len(jpg)) + bytes(0x20) + jpg
    assert b.nro_icon(bytes(body) + aset) == jpg
    assert b.nro_icon(bytes(body)) is None


def test_7z_archive_gives_its_nro():
    import io
    import pytest
    py7zr = pytest.importorskip("py7zr")
    import build_store as b
    buf = io.BytesIO()
    with py7zr.SevenZipFile(buf, "w") as z:
        z.writestr(b"nro-bytes", "game/game.nro")
    a = {"name": "game.7z", "size": 1, "browser_download_url": "http://x/game.7z"}
    b._ARCHIVE.update(url=a["browser_download_url"], data=buf.getvalue())
    got = b.pick_source([a], "o/g", "game", None)
    assert got[1] == "game/game.nro"
    assert b.fetch_nro(a, got[1], None) == b"nro-bytes"
