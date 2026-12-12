"""Google Drive: move big files you rarely use off this PC, and bring them back.

Two ways to reach Google Drive:

* **Google Drive for desktop** (if it's installed): its "My Drive" folder is
  a target like any other folder. Files are copied there, checked byte for
  byte, and Drive uploads them. In *Stream* mode that frees the space here;
  a *Mirror* folder on the same disk wouldn't, so it isn't offered.
* **Directly**, with your own Google account: the app signs in through your
  browser (OAuth with PKCE, only the ``drive.file`` permission — it can see
  just the files it puts there), uploads with Google's resumable upload, and
  checks Google's MD5 checksum against the file before going on.

Either way the copy on this PC only goes to the **Recycle Bin** after the
copy in Drive is confirmed, and every move is written to the history log so
Find and the Storage page know where the file is. Sign-in details are kept
encrypted for your Windows account (DPAPI), never in the settings file.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import mimetypes
import os
import secrets
import shutil
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol, Sequence

from . import storage
from .organizer import Organizer, ScanCancelled, _utc_now

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/drive.file"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API_URL = "https://www.googleapis.com/drive/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3"
CONSOLE_URL = "https://console.cloud.google.com/apis/credentials"
FOLDER_MIME = "application/vnd.google-apps.folder"
CHUNK = 8 * 1024 * 1024   # a multiple of 256 KiB, as resumable uploads require
RETRIES = 5
TOKEN_FILE = "google-drive.bin"
TIMEOUT = 60
KIND_API = "google-drive"
KIND_DESKTOP = "drive-desktop"


class DriveError(Exception):
    """Something Google Drive (or the connection to it) refused; nothing local was touched."""


class NotConnected(DriveError):
    """Google Drive isn't connected, or its sign-in expired."""


# --------------------------------------------------------------------------- secrets at rest
def protect(data: bytes) -> bytes:
    """Encrypt for this Windows account only (DPAPI)."""
    if os.name != "nt":
        return b"plain:" + base64.b64encode(data)
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(BLOB), wintypes.LPCWSTR, ctypes.POINTER(BLOB), ctypes.c_void_p,
                                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(BLOB)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source = BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(source), "Smart File Organizer", None, None, None, 0x1,
                                    ctypes.byref(target)):
        raise OSError(ctypes.get_last_error(), "Windows couldn't encrypt the sign-in details")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def unprotect(blob: bytes) -> bytes:
    if blob.startswith(b"plain:"):
        return base64.b64decode(blob[6:])
    if os.name != "nt":
        raise OSError("This file was encrypted on Windows")
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(BLOB), ctypes.c_void_p, ctypes.POINTER(BLOB),
                                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(BLOB)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(blob, len(blob))
    source = BLOB(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(target)):
        raise OSError(ctypes.get_last_error(), "Windows couldn't read the sign-in details")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


class TokenStore:
    """The Google sign-in (client, refresh token, folder ids), encrypted on disk."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any] | None:
        try:
            data = json.loads(unprotect(self.path.read_bytes()).decode("utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("Google Drive sign-in file can't be read: %s", exc)
            return None
        return data if isinstance(data, dict) else None

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_bytes(protect(json.dumps(data).encode("utf-8")))
        os.replace(temp, self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# --------------------------------------------------------------------------- HTTP
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Resumable uploads answer 308 "resume incomplete": that's a status, not a redirect."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout, OSError)


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict[str, Any]:
        try:
            value = json.loads(self.body.decode("utf-8") or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def error_text(self) -> str:
        data = self.json()
        error = data.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("status") or self.status)
        if isinstance(error, str):
            return str(data.get("error_description") or error)
        return f"HTTP {self.status}"


def http(method: str, url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None,
         timeout: float = TIMEOUT) -> Response:
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _OPENER.open(request, timeout=timeout) as reply:
            return Response(reply.status, {key.lower(): value for key, value in reply.headers.items()}, reply.read())
    except urllib.error.HTTPError as error:
        try:
            body = error.read() if error.fp is not None else b""
        finally:
            error.close()
        return Response(error.code, {key.lower(): value for key, value in (error.headers or {}).items()}, body)


# --------------------------------------------------------------------------- targets
@dataclass
class Placed:
    """Where a file landed in the cloud."""
    destination: str          # what the person sees: "Google Drive › Smart File Organizer › Videos › trip.mp4"
    remote_id: str = ""       # Google Drive file id (direct connection)
    link: str = ""            # web link to open it
    remote_path: str = ""     # path inside a Drive for desktop folder
    md5: str = ""


class CloudTarget(Protocol):
    kind: str
    title: str

    def ready(self) -> str | None: ...                    # None when usable, else why not
    def room(self) -> int | None: ...                     # bytes left in Drive, None if unknown
    def frees_space_for(self, path: str) -> bool: ...
    def put(self, path: str, folders: Sequence[str], name: str, *, on_bytes: Callable[[int], None],
            should_cancel: Callable[[], bool]) -> Placed: ...
    def take_back(self, record: dict[str, Any], destination: str, *, on_bytes: Callable[[int], None],
                  should_cancel: Callable[[], bool]) -> None: ...
    def discard(self, placed: Placed) -> None: ...


def _md5(path: str, should_cancel: Callable[[], bool] = lambda: False) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with open(storage._long(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            if should_cancel():
                raise ScanCancelled()
            digest.update(chunk)
    return digest.hexdigest()


def _rfc3339(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class GoogleDrive:
    """Google Drive through its REST API (v3), signed in as you."""

    kind = KIND_API
    title = "Google Drive"

    def __init__(self, store: TokenStore, *, auth_url: str = AUTH_URL, token_url: str = TOKEN_URL,
                 api_url: str = API_URL, upload_url: str = UPLOAD_URL, revoke_url: str = REVOKE_URL,
                 root_folder: str = "Smart File Organizer", sleep: Callable[[float], None] = time.sleep,
                 transport: Callable[..., Response] = http) -> None:
        self.store = store
        self.auth_url, self.token_url, self.api_url = auth_url, token_url, api_url
        self.upload_url, self.revoke_url = upload_url, revoke_url
        self.root_folder = root_folder
        self.sleep = sleep
        self.transport = transport
        self._data: dict[str, Any] | None = None
        self._checked_folders: set[str] = set()
        self._about: dict[str, Any] | None = None

    # -------------------------------------------------------------- state
    @property
    def data(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self.store.load() or {}
        return self._data

    @property
    def connected(self) -> bool:
        return bool(self.data.get("refresh_token"))

    @property
    def account(self) -> str:
        return str(self.data.get("email") or "")

    def ready(self) -> str | None:
        return None if self.connected else "Google Drive isn't connected"

    def frees_space_for(self, path: str) -> bool:
        return True

    def _save(self) -> None:
        self.store.save(self.data)

    # --------------------------------------------------------------- auth
    def authorize(self, client_id: str, client_secret: str = "", *,
                  open_url: Callable[[str], object] | None = None, should_cancel: Callable[[], bool] = lambda: False,
                  timeout: float = 300) -> str:
        """Sign in through the browser; returns the account's e-mail address."""
        client_id = client_id.strip()
        client_secret = client_secret.strip()
        if not client_id.endswith(".apps.googleusercontent.com"):
            raise DriveError("That doesn't look like a Google OAuth client ID (it ends in .apps.googleusercontent.com)")
        if open_url is None:
            import webbrowser

            open_url = webbrowser.open
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        answer: dict[str, str] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if params.get("state", [""])[0] != state:
                    self._reply(400, "This sign-in link isn't the one Smart File Organizer opened.")
                    return
                if "error" in params:
                    answer["error"] = params["error"][0]
                    self._reply(200, "Google Drive wasn't connected. You can close this tab.")
                    return
                answer["code"] = params.get("code", [""])[0]
                self._reply(200, "Google Drive is connected to Smart File Organizer. You can close this tab.")

            def _reply(self, status: int, text: str) -> None:
                page = (f"<!doctype html><meta charset='utf-8'><title>Smart File Organizer</title>"
                        f"<body style='font:16px Segoe UI,sans-serif;margin:3em'><p>{text}</p></body>").encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.timeout = 0.25
        redirect = f"http://127.0.0.1:{server.server_port}"
        query = urllib.parse.urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
            "access_type": "offline", "prompt": "consent"})
        deadline = time.monotonic() + timeout
        try:
            open_url(f"{self.auth_url}?{query}")
            while not answer and time.monotonic() < deadline:
                if should_cancel():
                    raise DriveError("Connecting was cancelled")
                server.handle_request()
        finally:
            server.server_close()
        if answer.get("error"):
            raise DriveError("Google Drive wasn't connected: access was " +
                             ("denied" if answer["error"] == "access_denied" else f"refused ({answer['error']})"))
        if not answer.get("code"):
            raise DriveError("Nothing came back from the browser in time. Try connecting again.")
        form = {"code": answer["code"], "client_id": client_id, "redirect_uri": redirect,
                "grant_type": "authorization_code", "code_verifier": verifier}
        if client_secret:
            form["client_secret"] = client_secret
        tokens = self._token_call(form)
        if not tokens.get("refresh_token"):
            raise DriveError("Google didn't hand out a lasting sign-in. Remove the app's access at "
                             "myaccount.google.com/permissions and connect again.")
        self._data = {"client_id": client_id, "client_secret": client_secret,
                      "refresh_token": tokens["refresh_token"], "access_token": tokens.get("access_token", ""),
                      "expires_at": time.time() + float(tokens.get("expires_in", 3000)), "folders": {}}
        about = self.about(refresh=True)
        self.data["email"] = about.get("email", "")
        self._save()
        return self.account

    def _token_call(self, form: dict[str, str]) -> dict[str, Any]:
        body = urllib.parse.urlencode(form).encode()
        try:
            reply = self.transport("POST", self.token_url, data=body,
                                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        except NETWORK_ERRORS as exc:
            raise DriveError(f"Couldn't reach Google: {exc}") from exc
        data = reply.json()
        if reply.status != 200:
            if data.get("error") in ("invalid_grant", "unauthorized_client", "invalid_client"):
                raise NotConnected("Google Drive's sign-in has expired or was removed — connect it again.")
            raise DriveError(f"Google refused the sign-in: {reply.error_text()}")
        return data

    def _access_token(self, *, force: bool = False) -> str:
        data = self.data
        if not data.get("refresh_token"):
            raise NotConnected("Google Drive isn't connected")
        if not force and data.get("access_token") and float(data.get("expires_at", 0)) - 60 > time.time():
            return str(data["access_token"])
        form = {"client_id": str(data.get("client_id", "")), "refresh_token": str(data["refresh_token"]),
                "grant_type": "refresh_token"}
        if data.get("client_secret"):
            form["client_secret"] = str(data["client_secret"])
        tokens = self._token_call(form)
        data["access_token"] = tokens.get("access_token", "")
        data["expires_at"] = time.time() + float(tokens.get("expires_in", 3000))
        if tokens.get("refresh_token"):
            data["refresh_token"] = tokens["refresh_token"]
        self._save()
        return str(data["access_token"])

    def disconnect(self) -> None:
        """Forget the sign-in here and ask Google to revoke it (best effort)."""
        token = self.data.get("refresh_token")
        if token:
            try:
                self.transport("POST", self.revoke_url, data=urllib.parse.urlencode({"token": token}).encode(),
                               headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
            except NETWORK_ERRORS:
                pass
        self.store.clear()
        self._data = {}
        self._about = None
        self._checked_folders.clear()

    # ------------------------------------------------------------ API calls
    def _call(self, method: str, url: str, *, params: dict[str, str] | None = None, body: Any = None,
              data: bytes | None = None, headers: dict[str, str] | None = None, ok: tuple[int, ...] = (200,),
              timeout: float = TIMEOUT) -> Response:
        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
        payload = data
        extra = dict(headers or {})
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            extra["Content-Type"] = "application/json; charset=UTF-8"
        refreshed = False
        for attempt in range(RETRIES):
            extra["Authorization"] = f"Bearer {self._access_token(force=refreshed)}"
            try:
                reply = self.transport(method, url, headers=extra, data=payload, timeout=timeout)
            except NETWORK_ERRORS as exc:
                if attempt == RETRIES - 1:
                    raise DriveError(f"Couldn't reach Google Drive: {exc}") from exc
                self.sleep(min(30, 2 ** attempt))
                continue
            if reply.status in ok:
                return reply
            if reply.status == 401 and not refreshed:
                refreshed = True
                continue
            if reply.status in (429, 500, 502, 503, 504) or (
                    reply.status == 403 and "rate" in reply.error_text().casefold()):
                self.sleep(min(30, 2 ** attempt))
                continue
            if reply.status == 403 and "storagequota" in reply.body.decode("utf-8", "replace").casefold():
                raise DriveError("Your Google Drive is full")
            raise DriveError(f"Google Drive said: {reply.error_text()}")
        raise DriveError("Google Drive is busy right now — try again in a few minutes")

    def about(self, *, refresh: bool = False) -> dict[str, Any]:
        """The account and how much room is left: {"email", "name", "limit", "usage"}."""
        if self._about is not None and not refresh:
            return self._about
        reply = self._call("GET", f"{self.api_url}/about",
                           params={"fields": "user(emailAddress,displayName),storageQuota(limit,usage)"})
        data = reply.json()
        user = data.get("user") or {}
        quota = data.get("storageQuota") or {}

        def number(value: Any) -> int | None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        self._about = {"email": user.get("emailAddress", ""), "name": user.get("displayName", ""),
                       "limit": number(quota.get("limit")), "usage": number(quota.get("usage")) or 0}
        return self._about

    def room(self) -> int | None:
        about = self.about(refresh=True)  # asked fresh at the start of every batch
        if about.get("limit") is None:
            return None  # unlimited plans don't report a limit
        return max(0, int(about["limit"]) - int(about.get("usage") or 0))

    @staticmethod
    def _quote(name: str) -> str:
        return name.replace("\\", "\\\\").replace("'", "\\'")

    def folder_id(self, names: Sequence[str]) -> str:
        """The id of ``names`` (a path of folder names) below My Drive, made if needed."""
        folders = self.data.setdefault("folders", {})
        parent = "root"
        walked: list[str] = []
        for name in names:
            walked.append(name)
            key = "/".join(walked)
            known = folders.get(key)
            if known and key not in self._checked_folders:
                reply = self._call("GET", f"{self.api_url}/files/{known}", params={"fields": "id,trashed"},
                                   ok=(200, 404))
                if reply.status == 404 or reply.json().get("trashed"):
                    known = None
                else:
                    self._checked_folders.add(key)
            if not known:
                query = (f"name = '{self._quote(name)}' and mimeType = '{FOLDER_MIME}' and "
                         f"'{parent}' in parents and trashed = false")
                found = self._call("GET", f"{self.api_url}/files",
                                   params={"q": query, "fields": "files(id)", "spaces": "drive", "pageSize": "5"})
                items = found.json().get("files") or []
                if items:
                    known = str(items[0]["id"])
                else:
                    made = self._call("POST", f"{self.api_url}/files", params={"fields": "id"},
                                      body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]})
                    known = str(made.json()["id"])
                folders[key] = known
                self._checked_folders.add(key)
                self._save()
            parent = known
        return parent

    def put(self, path: str, folders: Sequence[str], name: str, *, on_bytes: Callable[[int], None] = lambda n: None,
            should_cancel: Callable[[], bool] = lambda: False) -> Placed:
        """Upload one file (resumably) and check Google's checksum matches it."""
        parent = self.folder_id([self.root_folder, *folders])
        size = os.path.getsize(storage._long(path))
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        metadata = {"name": name, "parents": [parent], "modifiedTime": _rfc3339(os.path.getmtime(storage._long(path))),
                    "description": f"Moved here by Smart File Organizer from {os.path.dirname(path)}"}
        start = self._call("POST", f"{self.upload_url}/files",
                           params={"uploadType": "resumable", "fields": "id,name,size,md5Checksum,webViewLink"},
                           body=metadata, headers={"X-Upload-Content-Type": mime,
                                                   "X-Upload-Content-Length": str(size)})
        session = start.headers.get("location")
        if not session:
            raise DriveError("Google Drive didn't start the upload")
        digest = hashlib.md5(usedforsecurity=False)
        offset = 0
        hashed_to = 0
        result: dict[str, Any] | None = None
        failures = 0
        with open(storage._long(path), "rb") as handle:
            while result is None:
                if should_cancel():
                    self._cancel_upload(session)
                    raise ScanCancelled()
                handle.seek(offset)
                chunk = handle.read(CHUNK)
                if offset == hashed_to:
                    digest.update(chunk)
                    hashed_to += len(chunk)
                end = offset + len(chunk) - 1
                headers = {"Content-Length": str(len(chunk)),
                           "Content-Range": f"bytes {offset}-{end}/{size}" if chunk else f"bytes */{size}"}
                try:
                    reply = self.transport("PUT", session, headers=headers, data=chunk, timeout=TIMEOUT * 2)
                except NETWORK_ERRORS as exc:
                    failures += 1
                    if failures >= RETRIES:
                        raise DriveError(f"The upload kept failing: {exc}") from exc
                    self.sleep(min(30, 2 ** failures))
                    offset = self._resume_point(session, size)
                    continue
                if reply.status in (200, 201):
                    result = reply.json()
                    on_bytes(len(chunk))
                elif reply.status == 308:
                    received = reply.headers.get("range", "")
                    following = int(received.rsplit("-", 1)[1]) + 1 if "-" in received else 0
                    on_bytes(max(0, following - offset))
                    offset = following
                    failures = 0
                elif reply.status in (500, 502, 503, 504, 429):
                    failures += 1
                    if failures >= RETRIES:
                        raise DriveError("Google Drive kept failing during the upload")
                    self.sleep(min(30, 2 ** failures))
                    offset = self._resume_point(session, size)
                elif reply.status == 404:
                    raise DriveError("The upload expired before it finished — try again")
                else:
                    raise DriveError(f"Google Drive refused the upload: {reply.error_text()}")
        local_md5 = digest.hexdigest() if hashed_to == size else _md5(path, should_cancel)
        placed = Placed(destination=" › ".join(["Google Drive", self.root_folder, *folders, name]),
                        remote_id=str(result.get("id", "")), link=str(result.get("webViewLink", "")),
                        md5=str(result.get("md5Checksum", "")))
        if not placed.remote_id or placed.md5 != local_md5 or int(result.get("size", -1)) != size:
            self.discard(placed)
            raise DriveError("The copy in Google Drive didn't match the file, so the file was kept here")
        if not placed.link:
            placed.link = f"https://drive.google.com/file/d/{placed.remote_id}/view"
        return placed

    def _resume_point(self, session: str, size: int) -> int:
        try:
            reply = self.transport("PUT", session, headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"},
                                   data=b"", timeout=TIMEOUT)
        except NETWORK_ERRORS:
            return 0
        received = reply.headers.get("range", "")
        return int(received.rsplit("-", 1)[1]) + 1 if reply.status == 308 and "-" in received else 0

    def _cancel_upload(self, session: str) -> None:
        try:
            self.transport("DELETE", session, headers={}, data=None, timeout=15)
        except NETWORK_ERRORS:
            pass

    def discard(self, placed: Placed) -> None:
        if placed.remote_id:
            try:
                self._call("DELETE", f"{self.api_url}/files/{placed.remote_id}", ok=(200, 204, 404))
            except DriveError as exc:
                log.warning("Couldn't remove a mismatched upload %s: %s", placed.remote_id, exc)

    def take_back(self, record: dict[str, Any], destination: str, *, on_bytes: Callable[[int], None] = lambda n: None,
                  should_cancel: Callable[[], bool] = lambda: False) -> None:
        """Download a moved file to ``destination`` (written beside it first, checked, then put in place)."""
        file_id = str(record.get("remote_id") or "")
        if not file_id:
            raise DriveError("This file has no Google Drive id in the history")
        info = self._call("GET", f"{self.api_url}/files/{file_id}", params={"fields": "id,size,md5Checksum,trashed"},
                          ok=(200, 404))
        if info.status == 404:
            raise DriveError("It isn't in Google Drive any more")
        meta = info.json()
        if meta.get("trashed"):
            raise DriveError("It's in Google Drive's trash — restore it there first")
        partial = destination + ".sfo-partial"
        digest = hashlib.md5(usedforsecurity=False)
        url = f"{self.api_url}/files/{file_id}?alt=media"
        refreshed = False
        for attempt in range(RETRIES + 1):
            digest = hashlib.md5(usedforsecurity=False)
            request = urllib.request.Request(
                url, headers={"Authorization": f"Bearer {self._access_token(force=refreshed)}"})
            try:
                with _OPENER.open(request, timeout=TIMEOUT) as stream, open(storage._long(partial), "wb") as handle:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        if should_cancel():
                            raise ScanCancelled()
                        handle.write(chunk)
                        digest.update(chunk)
                        on_bytes(len(chunk))
                break
            except urllib.error.HTTPError as error:
                error.close()
                if error.code == 401 and not refreshed:
                    refreshed = True
                    continue
                if error.code in (429, 500, 502, 503, 504) and attempt < RETRIES:
                    self.sleep(min(30, 2 ** attempt))
                    continue
                _drop(partial)
                raise DriveError(f"Google Drive refused the download (HTTP {error.code})") from error
            except NETWORK_ERRORS as exc:
                if attempt >= RETRIES - 1:
                    _drop(partial)
                    raise DriveError(f"The download kept failing: {exc}") from exc
                self.sleep(min(30, 2 ** attempt))
            except BaseException:
                _drop(partial)
                raise
        expected = str(meta.get("md5Checksum") or record.get("md5") or "")
        if expected and digest.hexdigest() != expected:
            _drop(partial)
            raise DriveError("The downloaded copy didn't match Google Drive's checksum")
        os.replace(storage._long(partial), storage._long(destination))
        mtime = record.get("mtime")
        if isinstance(mtime, (int, float)):
            try:
                os.utime(storage._long(destination), (time.time(), float(mtime)))
            except OSError:
                pass


def _drop(path: str) -> None:
    try:
        os.remove(storage._long(path))
    except OSError:
        pass


@dataclass
class DesktopDrive:
    """A Google Drive for desktop folder ("My Drive")."""
    root: Path
    streamed: bool
    kind: str = KIND_DESKTOP
    root_folder: str = "Smart File Organizer"

    @property
    def title(self) -> str:
        return f"Google Drive for desktop ({self.root})"

    def ready(self) -> str | None:
        return None if self.root.is_dir() else f"{self.root} isn't there — is Google Drive for desktop running?"

    def room(self) -> int | None:
        return None

    def frees_space_for(self, path: str) -> bool:
        if self.streamed:
            return True
        try:
            return os.stat(self.root).st_dev != os.stat(storage._long(path)).st_dev
        except OSError:
            return False

    def put(self, path: str, folders: Sequence[str], name: str, *, on_bytes: Callable[[int], None] = lambda n: None,
            should_cancel: Callable[[], bool] = lambda: False) -> Placed:
        folder = self.root.joinpath(self.root_folder, *folders)
        folder.mkdir(parents=True, exist_ok=True)
        target = _unique(folder / name)
        partial = target.with_name(target.name + ".sfo-partial")
        mine = hashlib.sha256()
        theirs = hashlib.sha256()
        try:
            with open(storage._long(path), "rb") as source, open(partial, "wb") as copy:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    if should_cancel():
                        raise ScanCancelled()
                    copy.write(chunk)
                    mine.update(chunk)
                    on_bytes(len(chunk))
            shutil.copystat(storage._long(path), partial)
            with open(partial, "rb") as check:
                for chunk in iter(lambda: check.read(1024 * 1024), b""):
                    theirs.update(chunk)
            if mine.digest() != theirs.digest():
                raise DriveError("The copy in the Google Drive folder didn't match the file")
            os.replace(partial, target)
        except BaseException:
            _drop(str(partial))
            raise
        return Placed(destination=str(target), remote_path=str(target), md5=mine.hexdigest())

    def take_back(self, record: dict[str, Any], destination: str, *, on_bytes: Callable[[int], None] = lambda n: None,
                  should_cancel: Callable[[], bool] = lambda: False) -> None:
        source = str(record.get("remote_path") or "")
        if not source or not os.path.isfile(source):
            raise DriveError("It isn't in the Google Drive folder any more")
        partial = destination + ".sfo-partial"
        try:
            shutil.copy2(source, storage._long(partial))
            os.replace(storage._long(partial), storage._long(destination))
        except BaseException:
            _drop(partial)
            raise
        on_bytes(os.path.getsize(storage._long(destination)))

    def discard(self, placed: Placed) -> None:
        if placed.remote_path:
            _drop(placed.remote_path)


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for number in range(2, 10_000):
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise DriveError(f"Too many files called {path.name}")


def find_drive_desktop(env: dict[str, str] | None = None) -> list[DesktopDrive]:
    """Google Drive for desktop folders on this PC: Stream (a "Google Drive" drive) first."""
    env = os.environ if env is None else env
    found: list[DesktopDrive] = []
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        mask = kernel32.GetLogicalDrives()
        for index in range(26):
            if not mask & (1 << index):
                continue
            root = f"{chr(65 + index)}:\\"
            label = ctypes.create_unicode_buffer(261)
            if not kernel32.GetVolumeInformationW(root, label, 261, None, None, None, None, 0):
                continue
            if label.value.casefold() == "google drive":
                for name in ("My Drive", "Mi unidad", "Mon Drive", "Meine Ablage"):
                    if os.path.isdir(os.path.join(root, name)):
                        found.append(DesktopDrive(Path(root) / name, streamed=True))
                        break
    home = Path(env.get("USERPROFILE") or Path.home())
    for name in ("My Drive", "Google Drive"):
        folder = home / name
        if folder.is_dir():
            found.append(DesktopDrive(folder, streamed=False))
    return found


def is_drive_desktop_volume(root: str, label: str) -> bool:
    """True for Google Drive for desktop's own virtual drive (never scanned: reading it downloads files)."""
    if label.casefold() == "google drive":
        return True
    return os.path.isdir(os.path.join(root, ".shortcut-targets-by-id"))


# --------------------------------------------------------------------------- moving files
@dataclass(frozen=True)
class OffloadItem:
    info: storage.FileInfo
    category: str = "Big file"
    reason: str = "Moved to Google Drive to free space"


@dataclass
class OffloadResult:
    batch_id: str
    moved: list[OffloadItem] = field(default_factory=list)
    kept: list[tuple[OffloadItem, str]] = field(default_factory=list)
    local_kept: list[tuple[OffloadItem, str]] = field(default_factory=list)  # uploaded, but the copy here stayed
    cancelled: bool = False
    log_error: str | None = None
    stopped: str | None = None   # the whole batch stopped (sign-in expired, Drive full)

    @property
    def bytes(self) -> int:
        return sum(item.info.size for item in self.moved)


def cloud_folders(path: str, *, home: str | None = None) -> list[str]:
    """Folders a file goes into in Drive, mirroring where it was: Downloads, Videos/Trips, D/Backups…"""
    home_path = os.path.normcase(os.path.abspath(home or str(Path.home())))
    folder = os.path.dirname(os.path.abspath(path))
    norm = os.path.normcase(folder)
    if norm == home_path or norm.startswith(home_path + os.sep):
        relative = folder[len(home_path):].strip("\\/")
        parts = [part for part in relative.replace("/", "\\").split("\\") if part]
        return parts or ["Home"]
    drive, rest = os.path.splitdrive(folder)
    parts = [part for part in rest.replace("/", "\\").split("\\") if part]
    return [drive.rstrip(":") or "Other", *parts]


class _NoLock:
    def __enter__(self) -> "_NoLock":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def offload(items: Sequence[OffloadItem], target: CloudTarget, *, organizer: Organizer,
            recycler: Callable[[str], None], lock=None, should_cancel: Callable[[], bool] = lambda: False,
            on_progress: Callable[[int, int, str], None] | None = None,
            in_use: Callable[[str], bool] | None = None, home: str | None = None) -> OffloadResult:
    """Copy each file to the cloud, check it, then send the copy here to the Recycle Bin.

    A file that changed since the scan, is open elsewhere, or doesn't fit is
    left alone. If the copy here can't be recycled, both stay and that's said.
    """
    result = OffloadResult(str(uuid.uuid4()))
    if not organizer.log_writable():
        raise OSError(f"Can't write the history log ({organizer.settings.log_file}), so nothing was moved.")
    problem = target.ready()
    if problem:
        result.stopped = problem
        return result
    if in_use is None:
        from .fileops import in_use as busy

        in_use = lambda path: busy(Path(path))  # noqa: E731
    guarded = lock if lock is not None else _NoLock()
    try:
        room = target.room()
    except DriveError as exc:
        result.stopped = str(exc)
        return result
    for position, item in enumerate(items):
        if should_cancel():
            result.cancelled = True
            break
        info = item.info
        sent = [0, 0.0]

        def uploaded(count: int, item_name: str = info.name, whole: int = max(1, info.length),
                     index: int = position) -> None:
            sent[0] += count
            now = time.monotonic()
            if on_progress is not None and now - sent[1] >= 0.3:
                sent[1] = now
                on_progress(index, len(items), f"Uploading {item_name} · {min(100, sent[0] * 100 // whole)}%")

        if on_progress is not None:
            on_progress(position, len(items), f"Uploading {info.name}")
        if storage.current_signature(info) != info.signature:
            result.kept.append((item, "it changed since the scan"))
            continue
        reason = info.locked(duplicate=True)
        if reason:
            result.kept.append((item, reason))
            continue
        if not target.frees_space_for(info.path):
            result.kept.append((item, "that Google Drive folder is on this same disk, so no space would be freed"))
            continue
        if in_use(info.path):
            result.kept.append((item, "it's open in another program"))
            continue
        if room is not None and info.length > room:
            result.kept.append((item, "there isn't enough room left in Google Drive"))
            continue
        try:
            placed = target.put(info.path, cloud_folders(info.path, home=home), info.name,
                                on_bytes=uploaded, should_cancel=should_cancel)
        except ScanCancelled:
            result.cancelled = True
            break
        except NotConnected as exc:
            result.stopped = str(exc)
            break
        except (DriveError, OSError) as exc:
            if "full" in str(exc).casefold():
                result.stopped = str(exc)
                break
            result.kept.append((item, str(exc)))
            continue
        if room is not None:
            room -= info.length
        with guarded:
            if storage.current_signature(info) != info.signature:
                target.discard(placed)
                result.kept.append((item, "it changed while it was uploading"))
                continue
            local = "recycled"
            try:
                recycler(info.path)
            except OSError as exc:
                local = "kept"
                result.local_kept.append((item, str(exc) or "Windows refused"))
            record = {
                "event": "offload",
                "operation_id": str(uuid.uuid4()),
                "batch_id": result.batch_id,
                "timestamp": _utc_now(),
                "source": info.path,
                "destination": placed.destination,
                "size": info.size,
                "mtime": info.modified,
                "category": item.category,
                "reason": item.reason,
                "cloud": target.kind,
                "remote_id": placed.remote_id,
                "remote_path": placed.remote_path,
                "link": placed.link,
                "md5": placed.md5,
                "local": local,
                "classifier": "storage manager",
            }
            try:
                organizer.append_record(record)
            except OSError as exc:
                result.log_error = str(exc)
                result.cancelled = True
                if local == "recycled":
                    result.moved.append(item)
                break
        if local == "recycled":
            result.moved.append(item)
    return result


@dataclass(frozen=True)
class CloudFile:
    """A file that lives in Google Drive now (from the history log)."""
    operation_id: str
    name: str
    source: str
    destination: str
    size: int
    timestamp: str
    cloud: str
    link: str
    record: dict

    @property
    def folder(self) -> str:
        return os.path.dirname(self.source)


def cloud_files(records: Iterable[dict[str, Any]]) -> list[CloudFile]:
    """Files moved to the cloud and not brought back yet, newest first."""
    moved: dict[str, dict[str, Any]] = {}
    for record in records:
        event = record.get("event")
        if event == "offload" and record.get("operation_id"):
            moved[str(record["operation_id"])] = record
        elif event == "cloud-restore":
            moved.pop(str(record.get("offload_id", "")), None)
    files = [CloudFile(str(record["operation_id"]), Path(str(record.get("source", ""))).name,
                       str(record.get("source", "")), str(record.get("destination", "")),
                       int(record.get("size", 0) or 0), str(record.get("timestamp", "")),
                       str(record.get("cloud", "")), str(record.get("link", "")), record)
             for record in moved.values()]
    files.sort(key=lambda item: item.timestamp, reverse=True)
    return files


def bring_back(cloud_file: CloudFile, target: CloudTarget, *, organizer: Organizer, lock=None,
               should_cancel: Callable[[], bool] = lambda: False) -> str:
    """Download a moved file back to where it was (a new name if that's taken). Returns its path.

    The copy in Google Drive stays; delete it there when you no longer need it.
    """
    if not organizer.log_writable():
        raise OSError(f"Can't write the history log ({organizer.settings.log_file}), so nothing was brought back.")
    wanted = Path(cloud_file.source)
    wanted.parent.mkdir(parents=True, exist_ok=True)
    guarded = lock if lock is not None else _NoLock()
    destination = str(_unique(wanted))
    target.take_back(cloud_file.record, destination, on_bytes=lambda count: None, should_cancel=should_cancel)
    with guarded:
        organizer.append_record({
            "event": "cloud-restore",
            "operation_id": str(uuid.uuid4()),
            "offload_id": cloud_file.operation_id,
            "batch_id": str(uuid.uuid4()),
            "timestamp": _utc_now(),
            "source": cloud_file.destination,
            "restored_to": destination,
            "size": cloud_file.size,
            "category": str(cloud_file.record.get("category", "")),
            "classifier": "storage manager",
        })
    return destination
