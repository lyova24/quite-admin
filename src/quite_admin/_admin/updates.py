"""Fetch and cache the latest stable quite-admin distribution for this interpreter."""

import json
import sys
from dataclasses import dataclass
from http.client import HTTPException
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from anyio import Event, fail_after, to_thread
from anyio.lowlevel import EventLoopToken, current_token
from packaging.specifiers import SpecifierSet
from packaging.tags import Tag, sys_tags
from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import Version

_PACKAGE = "quite-admin"
_INDEX_URL = f"https://pypi.org/simple/{_PACKAGE}/"
_INDEX_TYPE = "application/vnd.pypi.simple.v1+json"
_MAX_INDEX_BYTES = 1024 * 1024
_SOCKET_TIMEOUT = 2.0
_REQUEST_TIMEOUT = 3.0
_CACHE_SECONDS = 6 * 60 * 60
_RETRY_SECONDS = 5 * 60


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _file_version(file: object, python_version: str, wheel_tags: set[Tag]) -> Version | None:
    if not isinstance(file, dict) or file.get("yanked", False) is not False:
        return None
    filename = file.get("filename")
    if not isinstance(filename, str):
        return None
    requires_python = file.get("requires-python")
    try:
        if requires_python is not None and (
            not isinstance(requires_python, str)
            or not SpecifierSet(requires_python).contains(python_version, prereleases=True)
        ):
            return None
        if filename.endswith(".whl"):
            name, version, _, tags = parse_wheel_filename(filename)
            if wheel_tags.isdisjoint(tags):
                return None
        else:
            name, version = parse_sdist_filename(filename)
    except ValueError:
        return None
    if name == _PACKAGE and not version.is_prerelease and version.local is None:
        return version
    return None


def _fetch_version() -> Version | None:
    request = Request(
        _INDEX_URL,
        headers={"Accept": _INDEX_TYPE, "User-Agent": "quite-admin-update-check"},
    )
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=_SOCKET_TIMEOUT) as response:
            body = response.read(_MAX_INDEX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise
    if len(body) > _MAX_INDEX_BYTES:
        raise ValueError("The package index response is too large.")
    index = json.loads(body)
    if not isinstance(index, dict) or not isinstance(files := index.get("files"), list):
        raise ValueError("The package index response has no file list.")

    python_version = ".".join(map(str, sys.version_info[:3]))
    wheel_tags = set(sys_tags())
    return max(
        (
            version
            for file in files
            if (version := _file_version(file, python_version, wheel_tags)) is not None
        ),
        default=None,
    )


@dataclass
class _Refresh:
    loop: EventLoopToken
    done: Event
    version: Version | None = None


class UpdateChecker:
    def __init__(self) -> None:
        self._state_lock = Lock()
        self._network_lock = Lock()
        self._refresh: _Refresh | None = None
        self._cached_version: Version | None = None
        self._cached_until = float("-inf")

    async def newer_than(self, installed: str) -> str | None:
        latest = await self._latest()
        return str(latest) if latest is not None and latest > Version(installed) else None

    async def _latest(self) -> Version | None:
        with self._state_lock:
            if monotonic() < self._cached_until:
                return self._cached_version
            inflight = self._refresh
            if inflight is None:
                self._refresh = refresh = _Refresh(current_token(), Event())

        if inflight is not None:
            # An AnyIO event belongs to the event loop that created it.
            if inflight.loop == current_token():
                await inflight.done.wait()
                return inflight.version
            return None

        cache_seconds = _RETRY_SECONDS
        try:
            with fail_after(_REQUEST_TIMEOUT):
                refresh.version = await to_thread.run_sync(self._fetch, abandon_on_cancel=True)
            cache_seconds = _CACHE_SECONDS
        except (HTTPException, OSError, RecursionError, ValueError):
            pass
        finally:
            with self._state_lock:
                self._cached_version = refresh.version
                self._cached_until = monotonic() + cache_seconds
                self._refresh = None
            refresh.done.set()
        return refresh.version

    def _fetch(self) -> Version | None:
        # A timed-out worker may still be inside a socket operation.
        if not self._network_lock.acquire(blocking=False):
            raise OSError("A package index request is still in progress.")
        try:
            return _fetch_version()
        finally:
            self._network_lock.release()


checker = UpdateChecker()
