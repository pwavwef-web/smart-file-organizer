"""Google Drive: sign-in, resumable upload, checks, moving files off the PC and bringing them back.

A small fake Google Drive runs on 127.0.0.1 so the real HTTP code is used.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from smart_sorter import cloud, locate, storage
from smart_sorter.config import load_settings
from smart_sorter.organizer import Organizer

CLIENT = "123-abc.apps.googleusercontent.com"


class FakeDrive:
    """Just enough of Google's token, Drive and upload endpoints."""

    def __init__(self) -> None:
        self.files: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.tokens: set[str] = set()
        self.refresh = "refresh-1"
        self.serial = 0
        self.drop_first_chunk = False   # answer the first chunk with "received half of it"
        self.fail_once = False          # one 503 in the middle of an upload
        self.corrupt = False            # report a wrong checksum
        self.limit = 10 * 1024 ** 3
        self.revoked: list[str] = []
        self.expire_tokens = False
        drive = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _send(self, status: int, body: dict | bytes | None = None, headers: dict | None = None) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def _authed(self) -> bool:
                token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                if token not in drive.tokens or drive.expire_tokens:
                    drive.expire_tokens = False
                    drive.tokens.discard(token)
                    self._send(401, {"error": {"message": "Invalid Credentials"}})
                    return False
                return True

            def do_POST(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/token":
                    form = urllib.parse.parse_qs(self._body().decode())
                    grant = form["grant_type"][0]
                    if grant == "authorization_code" and form["code"][0] == "good-code" and form.get("code_verifier"):
                        token = f"access-{len(drive.tokens)}"
                        drive.tokens.add(token)
                        self._send(200, {"access_token": token, "expires_in": 3600, "refresh_token": drive.refresh})
                    elif grant == "refresh_token" and form["refresh_token"][0] == drive.refresh:
                        token = f"access-{len(drive.tokens) + 100}"
                        drive.tokens.add(token)
                        self._send(200, {"access_token": token, "expires_in": 3600})
                    else:
                        self._send(400, {"error": "invalid_grant"})
                    return
                if url.path == "/revoke":
                    drive.revoked.append(urllib.parse.parse_qs(self._body().decode())["token"][0])
                    self._send(200, {})
                    return
                if not self._authed():
                    return
                if url.path == "/drive/v3/files":
                    meta = json.loads(self._body())
                    drive.serial += 1
                    file_id = f"id{drive.serial}"
                    drive.files[file_id] = {**meta, "id": file_id, "data": b"", "trashed": False}
                    self._send(200, {"id": file_id})
                    return
                if url.path == "/upload/drive/v3/files" and query.get("uploadType") == ["resumable"]:
                    meta = json.loads(self._body())
                    drive.serial += 1
                    session = f"s{drive.serial}"
                    drive.sessions[session] = {"meta": meta, "data": b"",
                                               "size": int(self.headers["X-Upload-Content-Length"])}
                    host = self.headers["Host"]
                    self._send(200, {}, {"Location": f"http://{host}/session/{session}"})
                    return
                self._send(404, {"error": {"message": "no such endpoint"}})

            def do_PUT(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                session = drive.sessions.get(url.path.rsplit("/", 1)[-1])
                if session is None:
                    self._send(404, {"error": {"message": "gone"}})
                    return
                body = self._body()
                span = self.headers.get("Content-Range", "")
                if span.startswith("bytes */"):
                    received = len(session["data"])
                    headers = {"Range": f"bytes=0-{received - 1}"} if received else {}
                    self._send(308, b"", headers)
                    return
                start = int(span.split(" ")[1].split("-")[0])
                if start != len(session["data"]):
                    self._send(400, {"error": {"message": "bad offset"}})
                    return
                if drive.fail_once and start > 0:
                    drive.fail_once = False
                    self._send(503, {"error": {"message": "backend error"}})
                    return
                if drive.drop_first_chunk and start == 0 and len(body) > 1:
                    drive.drop_first_chunk = False
                    body = body[: len(body) // 2]
                session["data"] += body
                if len(session["data"]) < session["size"]:
                    self._send(308, b"", {"Range": f"bytes=0-{len(session['data']) - 1}"})
                    return
                drive.serial += 1
                file_id = f"id{drive.serial}"
                data = session["data"]
                md5 = hashlib.md5(data).hexdigest()
                drive.files[file_id] = {**session["meta"], "id": file_id, "data": data, "trashed": False,
                                        "md5Checksum": "0" * 32 if drive.corrupt else md5}
                self._send(200, {"id": file_id, "name": session["meta"]["name"], "size": str(len(data)),
                                 "md5Checksum": drive.files[file_id]["md5Checksum"],
                                 "webViewLink": f"https://drive.google.com/file/d/{file_id}/view"})

            def do_GET(self) -> None:  # noqa: N802
                if not self._authed():
                    return
                url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/drive/v3/about":
                    usage = sum(len(item["data"]) for item in drive.files.values())
                    self._send(200, {"user": {"emailAddress": "me@example.com", "displayName": "Me"},
                                     "storageQuota": {"limit": str(drive.limit), "usage": str(usage)}})
                    return
                if url.path == "/drive/v3/files":
                    q = query["q"][0]
                    name = q.split("name = '", 1)[1].split("' and", 1)[0].replace("\\'", "'")
                    parent = q.split("and '", 1)[1].split("' in parents", 1)[0]
                    found = [{"id": item["id"]} for item in drive.files.values()
                             if item.get("name") == name and parent in item.get("parents", [])
                             and not item["trashed"] and item.get("mimeType") == cloud.FOLDER_MIME]
                    self._send(200, {"files": found})
                    return
                if url.path.startswith("/drive/v3/files/"):
                    item = drive.files.get(url.path.rsplit("/", 1)[-1])
                    if item is None:
                        self._send(404, {"error": {"message": "File not found"}})
                        return
                    if query.get("alt") == ["media"]:
                        self._send(200, item["data"], {"Content-Type": "application/octet-stream"})
                        return
                    self._send(200, {"id": item["id"], "trashed": item["trashed"], "size": str(len(item["data"])),
                                     "md5Checksum": item.get("md5Checksum", "")})
                    return
                self._send(404, {"error": {"message": "no such endpoint"}})

            def do_DELETE(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                if url.path.startswith("/session/"):
                    drive.sessions.pop(url.path.rsplit("/", 1)[-1], None)
                    self._send(204, b"")
                    return
                if not self._authed():
                    return
                drive.files.pop(url.path.rsplit("/", 1)[-1], None)
                self._send(204, b"")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def browser(self, url: str) -> None:
        """Pretend the person approved access in their browser."""
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert query["code_challenge_method"] == ["S256"] and query["scope"] == [cloud.SCOPE]
        target = f"{query['redirect_uri'][0]}/?code=good-code&state={query['state'][0]}"
        threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=10).read(), daemon=True).start()


class _CloudCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.fake = FakeDrive()
        self.store = cloud.TokenStore(self.base / "google-drive.bin")
        self.bin = self.base / "_bin"
        self.bin.mkdir()
        self.home = self.base / "home"
        (self.home / "Videos").mkdir(parents=True)
        config = self.base / "config.json"
        config.write_text(json.dumps({"inbox_folders": [str(self.home / "Downloads")],
                                      "library_root": str(self.home / "Sorted"), "log_file": "history.jsonl",
                                      "gemini": {"enabled": False}}), encoding="utf-8")
        self.settings = load_settings(config)
        self.organizer = Organizer(self.settings)

    def tearDown(self) -> None:
        self.fake.close()
        self.temp.cleanup()

    def drive(self) -> cloud.GoogleDrive:
        base = self.fake.base
        return cloud.GoogleDrive(self.store, auth_url=f"{base}/auth", token_url=f"{base}/token",
                                 api_url=f"{base}/drive/v3", upload_url=f"{base}/upload/drive/v3",
                                 revoke_url=f"{base}/revoke", sleep=lambda seconds: None)

    def connected(self) -> cloud.GoogleDrive:
        drive = self.drive()
        drive.authorize(CLIENT, "secret", open_url=self.fake.browser, timeout=10)
        return drive

    def file(self, name: str, size: int, *, days_old: float = 400) -> storage.FileInfo:
        path = self.home / "Videos" / name
        path.write_bytes(os.urandom(size))
        moment = time.time() - days_old * 86400
        os.utime(path, (moment, moment))
        stat = path.stat()
        return storage.FileInfo(str(path), stat.st_size, stat.st_size, stat.st_mtime_ns, 0.0,
                                getattr(stat, "st_file_attributes", 0), 0)

    def recycler(self, path: str) -> None:
        os.replace(path, self.bin / Path(path).name)


class SignInTests(_CloudCase):
    def test_connect_stores_an_encrypted_sign_in(self) -> None:
        drive = self.connected()
        self.assertEqual(drive.account, "me@example.com")
        raw = (self.base / "google-drive.bin").read_bytes()
        self.assertNotIn(b"refresh-1", raw)  # encrypted with DPAPI, not plain text
        again = self.drive()
        self.assertTrue(again.connected)
        self.assertEqual(again.data["refresh_token"], "refresh-1")
        self.assertEqual(again.room(), 10 * 1024 ** 3)

    def test_a_wrong_client_id_is_refused_before_the_browser_opens(self) -> None:
        opened = []
        with self.assertRaises(cloud.DriveError):
            self.drive().authorize("not-a-client-id", open_url=opened.append, timeout=1)
        self.assertEqual(opened, [])

    def test_denied_access_and_timeouts_say_so(self) -> None:
        def deny(url: str) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            target = f"{query['redirect_uri'][0]}/?error=access_denied&state={query['state'][0]}"
            threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=10).read(), daemon=True).start()

        with self.assertRaisesRegex(cloud.DriveError, "denied"):
            self.drive().authorize(CLIENT, open_url=deny, timeout=10)
        with self.assertRaisesRegex(cloud.DriveError, "in time"):
            self.drive().authorize(CLIENT, open_url=lambda url: None, timeout=0.5)
        self.assertFalse(self.drive().connected)

    def test_a_forged_answer_is_ignored(self) -> None:
        def forged(url: str) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            target = f"{query['redirect_uri'][0]}/?code=good-code&state=wrong"
            threading.Thread(target=lambda: _quiet(target), daemon=True).start()

        with self.assertRaises(cloud.DriveError):
            self.drive().authorize(CLIENT, open_url=forged, timeout=1.0)

    def test_expired_access_is_refreshed_and_a_revoked_one_asks_to_reconnect(self) -> None:
        drive = self.connected()
        self.fake.expire_tokens = True
        self.assertEqual(drive.about(refresh=True)["email"], "me@example.com")  # 401 → refreshed → worked
        self.fake.refresh = "something-else"  # the sign-in was removed on Google's side
        drive.data["expires_at"] = 0
        with self.assertRaises(cloud.NotConnected):
            drive.about(refresh=True)

    def test_disconnect_revokes_and_forgets(self) -> None:
        drive = self.connected()
        drive.disconnect()
        self.assertEqual(self.fake.revoked, ["refresh-1"])
        self.assertFalse((self.base / "google-drive.bin").exists())
        self.assertFalse(self.drive().connected)


def _quiet(url: str) -> None:
    try:
        urllib.request.urlopen(url, timeout=5).read()
    except urllib.error.HTTPError as error:
        error.close()
    except Exception:
        pass


class UploadTests(_CloudCase):
    def test_resumable_upload_in_chunks_with_a_retry(self) -> None:
        drive = self.connected()
        old_chunk = cloud.CHUNK
        cloud.CHUNK = 256 * 1024
        try:
            self.fake.drop_first_chunk = True
            self.fake.fail_once = True
            info = self.file("trip.mp4", 900_000)
            sent = []
            placed = drive.put(info.path, ["Videos"], "trip.mp4", on_bytes=sent.append)
        finally:
            cloud.CHUNK = old_chunk
        stored = self.fake.files[placed.remote_id]
        self.assertEqual(stored["data"], Path(info.path).read_bytes())
        self.assertEqual(placed.md5, hashlib.md5(stored["data"]).hexdigest())
        self.assertIn("Smart File Organizer › Videos › trip.mp4", placed.destination)
        folders = [item for item in self.fake.files.values() if item.get("mimeType") == cloud.FOLDER_MIME]
        self.assertEqual(sorted(item["name"] for item in folders), ["Smart File Organizer", "Videos"])
        self.assertEqual(sum(sent), 900_000)
        # a second upload reuses the folders
        drive.put(self.file("b.mp4", 1000).path, ["Videos"], "b.mp4")
        self.assertEqual(len([item for item in self.fake.files.values()
                              if item.get("mimeType") == cloud.FOLDER_MIME]), 2)

    def test_a_checksum_mismatch_removes_the_upload_and_raises(self) -> None:
        drive = self.connected()
        self.fake.corrupt = True
        info = self.file("x.mkv", 5000)
        with self.assertRaisesRegex(cloud.DriveError, "didn't match"):
            drive.put(info.path, ["Videos"], "x.mkv")
        self.assertFalse([item for item in self.fake.files.values() if item.get("data")])

    def test_folders_deleted_in_drive_are_made_again(self) -> None:
        drive = self.connected()
        drive.folder_id(["Smart File Organizer", "Videos"])
        self.fake.files.clear()
        fresh = self.drive()  # a new session checks the remembered ids
        folder = fresh.folder_id(["Smart File Organizer", "Videos"])
        self.assertIn(folder, self.fake.files)


class OffloadTests(_CloudCase):
    def test_moves_checks_recycles_and_logs(self) -> None:
        drive = self.connected()
        movie = self.file("movie.mp4", 40_000)
        record_names = []
        result = cloud.offload([cloud.OffloadItem(movie)], drive, organizer=self.organizer, recycler=self.recycler,
                               in_use=lambda path: False, home=str(self.home),
                               on_progress=lambda done, total, label: record_names.append(label))
        self.assertEqual([item.info.name for item in result.moved], ["movie.mp4"])
        self.assertFalse(Path(movie.path).exists())
        self.assertTrue((self.bin / "movie.mp4").exists())
        record = self.organizer.records()[-1]
        self.assertEqual((record["event"], record["cloud"], record["local"]), ("offload", "google-drive", "recycled"))
        self.assertTrue(record["link"].startswith("https://drive.google.com/"))
        batches = self.organizer.history(kinds=("offload",))
        self.assertEqual(batches[0]["bytes"], 40_000)
        trail = locate.build_index(self.organizer.records())[0]
        self.assertEqual((trail.state, trail.link), (locate.STATE_CLOUD, record["link"]))
        files = cloud.cloud_files(self.organizer.records())
        self.assertEqual([item.name for item in files], ["movie.mp4"])
        # bring it back
        path = cloud.bring_back(files[0], drive, organizer=self.organizer)
        self.assertEqual(Path(path), Path(movie.path))
        self.assertEqual(Path(path).read_bytes(), (self.bin / "movie.mp4").read_bytes())
        self.assertEqual(cloud.cloud_files(self.organizer.records()), [])
        trail = locate.build_index(self.organizer.records())[0]
        self.assertEqual((trail.state, Path(trail.path)), (locate.STATE_PUT_BACK, Path(path)))

    def test_bringing_back_next_to_a_new_file_keeps_both(self) -> None:
        drive = self.connected()
        movie = self.file("movie.mp4", 4000)
        cloud.offload([cloud.OffloadItem(movie)], drive, organizer=self.organizer, recycler=self.recycler,
                      in_use=lambda path: False, home=str(self.home))
        Path(movie.path).write_bytes(b"a new file took the name")
        path = cloud.bring_back(cloud.cloud_files(self.organizer.records())[0], drive, organizer=self.organizer)
        self.assertEqual(Path(path).name, "movie (2).mp4")
        self.assertEqual(Path(movie.path).read_bytes(), b"a new file took the name")

    def test_files_that_changed_are_open_or_too_big_stay(self) -> None:
        drive = self.connected()
        changed = self.file("changed.mp4", 3000)
        Path(changed.path).write_bytes(os.urandom(3100))
        busy = self.file("busy.mp4", 3000)
        huge = self.file("huge.mp4", 6000)
        self.fake.limit = 5000
        result = cloud.offload([cloud.OffloadItem(changed), cloud.OffloadItem(busy), cloud.OffloadItem(huge)], drive,
                               organizer=self.organizer, recycler=self.recycler,
                               in_use=lambda path: path.endswith("busy.mp4"), home=str(self.home))
        reasons = {item.info.name: why for item, why in result.kept}
        self.assertEqual(result.moved, [])
        self.assertIn("changed", reasons["changed.mp4"])
        self.assertIn("open in another program", reasons["busy.mp4"])
        self.assertIn("enough room", reasons["huge.mp4"])
        self.assertTrue(all(Path(info.path).exists() for info in (changed, busy, huge)))
        self.assertEqual(self.fake.sessions, {})

    def test_if_the_copy_here_cant_be_recycled_both_stay_and_it_is_said(self) -> None:
        drive = self.connected()
        movie = self.file("movie.mp4", 4000)

        def refuse(path: str) -> None:
            raise OSError("Not recycled: access was denied")

        result = cloud.offload([cloud.OffloadItem(movie)], drive, organizer=self.organizer, recycler=refuse,
                               in_use=lambda path: False, home=str(self.home))
        self.assertEqual(result.moved, [])
        self.assertEqual(len(result.local_kept), 1)
        self.assertTrue(Path(movie.path).exists())
        self.assertEqual(self.organizer.records()[-1]["local"], "kept")

    def test_not_connected_stops_without_touching_anything(self) -> None:
        movie = self.file("movie.mp4", 4000)
        result = cloud.offload([cloud.OffloadItem(movie)], self.drive(), organizer=self.organizer,
                               recycler=self.recycler, in_use=lambda path: False)
        self.assertEqual(result.stopped, "Google Drive isn't connected")
        self.assertTrue(Path(movie.path).exists())

    def test_locked_files_never_leave(self) -> None:
        drive = self.connected()
        movie = self.file("movie.mp4", 4000)
        synced = storage.FileInfo(movie.path, movie.size, movie.length, movie.mtime_ns, 0.0, movie.attrs,
                                  storage.F_SYNCED)
        result = cloud.offload([cloud.OffloadItem(synced)], drive, organizer=self.organizer, recycler=self.recycler,
                               in_use=lambda path: False)
        self.assertEqual(result.kept[0][1], "synced to the cloud")

    def test_cloud_folders_mirror_where_the_file_was(self) -> None:
        home = str(self.home)
        self.assertEqual(cloud.cloud_folders(str(self.home / "Videos" / "Trips" / "a.mp4"), home=home),
                         ["Videos", "Trips"])
        self.assertEqual(cloud.cloud_folders(str(self.home / "a.mp4"), home=home), ["Home"])
        self.assertEqual(cloud.cloud_folders("D:\\Backups\\disk.img", home=home), ["D", "Backups"])


class DesktopDriveTests(_CloudCase):
    def test_copy_check_and_take_back(self) -> None:
        my_drive = self.base / "G" / "My Drive"
        my_drive.mkdir(parents=True)
        target = cloud.DesktopDrive(my_drive, streamed=True)
        movie = self.file("movie.mp4", 5000)
        result = cloud.offload([cloud.OffloadItem(movie)], target, organizer=self.organizer, recycler=self.recycler,
                               in_use=lambda path: False, home=str(self.home))
        copy = my_drive / "Smart File Organizer" / "Videos" / "movie.mp4"
        self.assertEqual(copy.read_bytes(), (self.bin / "movie.mp4").read_bytes())
        self.assertEqual(len(result.moved), 1)
        record = self.organizer.records()[-1]
        self.assertEqual((record["cloud"], record["remote_path"]), ("drive-desktop", str(copy)))
        back = cloud.bring_back(cloud.cloud_files(self.organizer.records())[0], target, organizer=self.organizer)
        self.assertEqual(Path(back).read_bytes(), copy.read_bytes())

    def test_a_mirror_folder_on_the_same_disk_frees_nothing(self) -> None:
        mirror = self.home / "My Drive"
        mirror.mkdir()
        target = cloud.DesktopDrive(mirror, streamed=False)
        movie = self.file("movie.mp4", 5000)
        result = cloud.offload([cloud.OffloadItem(movie)], target, organizer=self.organizer, recycler=self.recycler,
                               in_use=lambda path: False)
        self.assertIn("same disk", result.kept[0][1])
        self.assertTrue(Path(movie.path).exists())

    def test_finds_mirror_folders_in_the_profile(self) -> None:
        (self.home / "My Drive").mkdir()
        found = [item for item in cloud.find_drive_desktop({"USERPROFILE": str(self.home)})
                 if not item.streamed]
        self.assertEqual([item.root for item in found], [self.home / "My Drive"])


class SecretTests(unittest.TestCase):
    def test_protect_round_trip(self) -> None:
        blob = cloud.protect(b"top secret")
        self.assertNotIn(b"top secret", blob)
        self.assertEqual(cloud.unprotect(blob), b"top secret")

    def test_a_damaged_sign_in_file_reads_as_not_connected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "google-drive.bin"
            path.write_bytes(b"garbage")
            self.assertIsNone(cloud.TokenStore(path).load())


if __name__ == "__main__":
    unittest.main()
