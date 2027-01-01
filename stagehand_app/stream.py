"""A camera on the network that sends its picture as MJPEG over HTTP: read here and handed on to our page in OBS
(web/stream.html). The page can't do it alone: a browser does not say when such a picture stopped, and refuses an address with
a name and password in it. An address may hold a password: it is never logged, in no message and not in /state."""
from __future__ import annotations

import asyncio
from typing import AsyncIterator
from urllib.parse import urlsplit

import httpx

from smart_tracker.streamcam import MjpegParser, _boundary

AGAIN_S = 1.0
QUIET_S = 5.0               # no picture for this long: connect again
FIRST_S = 8.0               # Connect waits this long for the first one


class NoStream(Exception):
    """Why there is no picture, for the panel."""


def wrong(url: str) -> str:
    """What is wrong with this address as it is written; "" if nothing."""
    if not url.lower().startswith(("http://", "https://")):
        return "Start with http:// or https://"
    try:
        good = bool(urlsplit(url).hostname) and urlsplit(url).port != 0 and url.isprintable() and " " not in url and bool(httpx.URL(url).host)
    except (ValueError, httpx.InvalidURL):
        good = False
    return "" if good else "This address is not right. Check it for typing errors."


def name(url: str) -> str:
    u = urlsplit(url)
    return f"Stream {u.hostname}" + (f":{u.port}" if u.port else "")


async def _once(url: str) -> AsyncIterator[bytes]:
    async with httpx.AsyncClient(timeout=QUIET_S, follow_redirects=True) as http, http.stream("GET", url) as r:
        if r.status_code != 200:
            raise NoStream(f"This address answers with an error (HTTP {r.status_code}). Is it right?")
        kind = r.headers.get("content-type") or ""
        if not kind.lower().startswith("multipart/"):
            raise NoStream("This address answers, but it does not send MJPEG.")
        parts = MjpegParser(_boundary(kind))
        async for data in r.aiter_raw():
            for jpeg in parts.feed(data)[-1:]:
                yield jpeg


async def check(url: str) -> str:
    """Does a picture come from there? -> why not, or "". """
    async def first() -> str:
        async for _ in _once(url):
            return ""
        return "This address answers, but it sends no picture."
    try:
        return await asyncio.wait_for(first(), FIRST_S)
    except NoStream as e:
        return str(e)
    except (httpx.HTTPError, httpx.InvalidURL, asyncio.TimeoutError):
        return "Can't reach the stream: no picture came from this address. Is the camera or its relay running, and is the address right?"


async def pictures(url: str) -> AsyncIterator[bytes]:
    """Without end, as web/stream.html reads them; connected again after every break."""
    while True:
        try:
            async for jpeg in _once(url):
                yield len(jpeg).to_bytes(4, "big") + jpeg
        except (httpx.HTTPError, httpx.InvalidURL, NoStream):
            pass
        await asyncio.sleep(AGAIN_S)
