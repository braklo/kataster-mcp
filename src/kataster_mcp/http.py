"""Sequential HTTP client with per-host pacing.

All requests of a process go through one lock, so the server never sends two requests at once.
Pacing per host comes from Policy (ESKN portal: >= 3 s + jitter). With a Pacer (the server always sets one)
the pause also holds across processes, with one lock per host.
"""

import asyncio
import contextlib
import random
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import httpx

from . import __version__
from .cache import ts_iso
from .envelope import KatasterError
from .policy import ESKN_HOST, Policy

USER_AGENT = f"kataster-mcp/{__version__} (+local MCP server; human-paced)"

# Markers of the F5 WAF / bot challenge and of reCAPTCHA pages.
_BLOCK_MARKERS = ("Request Rejected", "The requested URL was rejected")
_CHALLENGE_MARKERS = ("TSPD", "bobcmn")
_CAPTCHA_MARKERS = ("g-recaptcha", "recaptcha/api.js")
BLOCK_PAUSE_S = 24 * 3600  # after a WAF block, bot challenge or CAPTCHA the portal is left alone this long
BLOCK_SOURCE = "portal_blokacia"
EXCEPTION_TEXT_MAX = 2000  # an OGC ExceptionText (e.g. a Java stack trace) is kept up to this length

# Human name of each source by host and path prefix, for the error a user reads; the first match wins.
_SOURCES = (
    ("inspirews.skgeodesy.sk", "/geoserver/cp", "ÚGKK INSPIRE WFS (parcels)"),
    ("inspirews.skgeodesy.sk", "/geoserver/el", "ÚGKK INSPIRE WCS (elevation)"),
    ("inspirews.skgeodesy.sk", "", "ÚGKK INSPIRE services"),
    ("kataster.skgeodesy.sk", "/eskn/services", "ÚGKK cadastral map (KN WMS)"),
    ("kataster.skgeodesy.sk", "", "ÚGKK ESKN portal"),
    ("zbgis.skgeodesy.sk", "", "ÚGKK ZBGIS"),
    ("zbgisws.skgeodesy.sk", "", "ÚGKK ZBGIS"),
    ("gis.nlcsk.org", "", "NLC forest data"),
    ("mpt.svp.sk", "", "SVP flood maps"),
    ("portal.vupop.sk", "", "VÚPOP soil data"),
    ("www.sopsr.sk", "", "ŠOP SR nature protection"),
    ("gis.geocloud.gov.sk", "/geoserver/pusr", "Geocloud MŽP SR (monument areas of PÚ SR)"),
    ("tile.openstreetmap.org", "", "OpenStreetMap tiles"),
    ("rageo.minv.sk", "", "Register adries MV SR (geocoder)"),
)
_PARCEL_PATHS = ("/geoserver/cp/", "/geoserver/cp_uo/")


def source_name(url: httpx.URL | str) -> str:
    u = httpx.URL(str(url))
    for host, prefix, name in _SOURCES:
        if u.host == host and u.path.startswith(prefix):
            return name
    return u.host


def provider_error(url: httpx.URL | str, problem: str, details: dict, *, unreachable: bool = False,
                   neutral: bool = False) -> KatasterError:
    """`unavailable` with a sentence for the user; the technical text stays in details. `neutral`: a 4xx that does
    not show a fault inside the server (it may be our request), so the blame is not put on the provider."""
    u = httpx.URL(str(url))
    if neutral:
        msg = (f"{source_name(u)} ({u.host}) {problem}; the request may be invalid or the provider may have a "
               f"problem. If it persists, please report it as a bug.")
    elif unreachable:  # no connection at all: the fault may also be the user's own network
        msg = (f"{source_name(u)} ({u.host}) {problem}. Check your internet connection; if it works, the outage "
               f"is on the provider's side and most likely temporary; try again later.")
    else:
        msg = (f"{source_name(u)} ({u.host}) {problem}. The error is on the provider's side and is most likely "
               f"temporary; try again later.")
    if u.host == "inspirews.skgeodesy.sk" and u.path.startswith(_PARCEL_PATHS):
        msg += " Parcels already in the local cache still work."
    return KatasterError("unavailable", msg, details=details)


_SERVER_FAULT = re.compile(r"java\.|Exception\b|PSQL|SQLException|SQLSTATE|\bat org\.", re.IGNORECASE)


def server_fault(exc: dict | None) -> bool:
    """An OGC exception that shows an error inside the server (NoApplicableCode, a Java or SQL exception)."""
    return bool(exc) and any(v.get("kod") == "NoApplicableCode" or _SERVER_FAULT.search(v.get("text") or "")
                             for v in exc["vynimky"])


def ows_exception(text: str) -> dict | None:
    """exceptionCode and the whole ExceptionText (capped) of an OGC ows:ExceptionReport, else None."""
    if "ExceptionReport" not in text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if not root.tag.endswith("ExceptionReport"):
        return None
    out = []
    for exc in root:
        if not exc.tag.endswith("Exception"):
            continue
        texts = [t.text.strip() for t in exc if t.tag.endswith("ExceptionText") and t.text and t.text.strip()]
        out.append({"kod": exc.get("exceptionCode"), "lokator": exc.get("locator"),
                    "text": "\n".join(texts)[:EXCEPTION_TEXT_MAX]})
    return {"vynimky": out} if out else None


class Http:
    def __init__(self, policy: Policy, *, client: httpx.AsyncClient | None = None,
                 sleep=asyncio.sleep, clock=time.monotonic):
        self.policy = policy
        self._client = client
        self._lock = asyncio.Lock()
        self._last: dict[str, float] = {}
        self._sleep = sleep
        self._clock = clock
        self.blocks = None  # Cache where a portal block is remembered across restarts (set by the server)
        self.pacer = None  # Pacer: the same pause across processes (set by the server)

    def blocked_until(self, host: str = ESKN_HOST) -> float | None:
        """Epoch time until which requests to host are not sent (after a block or CAPTCHA), else None."""
        if host != ESKN_HOST or self.blocks is None:
            return None
        hit = self.blocks.get(BLOCK_SOURCE, "1", host, BLOCK_PAUSE_S)
        return hit[1] + BLOCK_PAUSE_S if hit else None

    def guard(self, host: str = ESKN_HOST) -> None:
        until = self.blocked_until(host)
        if until is not None:
            raise KatasterError("blocked", f"{host} blocked or asked for CAPTCHA earlier; the server does not "
                                f"call it again until {ts_iso(until)}.", details={"skusi_znova": ts_iso(until)})

    def _check(self, resp: httpx.Response, host: str) -> None:
        try:
            check_response(resp)
        except KatasterError as e:
            if e.kind in ("blocked", "captcha_required") and host == ESKN_HOST and self.blocks is not None:
                self.blocks.put(BLOCK_SOURCE, "1", host, {"typ": e.kind})
            raise

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                headers={"User-Agent": USER_AGENT},
                timeout=httpx.Timeout(60.0, connect=15.0),
                follow_redirects=True,
            )
        return self._client

    async def _wait_turn(self, host: str, since_other: float | None) -> None:
        """Wait out the pause after the last request to host: own (monotonic) or another process's (wall time)."""
        pause, jitter = self.policy.pause_for(host)
        last = self._last.get(host)
        elapsed = [self._clock() - last] if last is not None else []
        if since_other is not None:
            elapsed.append(since_other)
        if elapsed:
            wait = pause + random.uniform(0, jitter) - min(elapsed)
            if wait > 0:
                await self._sleep(wait)

    async def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        host = urlsplit(url).hostname or ""
        self.guard(host)
        async with self._lock:
            hold = self.pacer.hold(host) if self.pacer is not None else contextlib.nullcontext()
            async with hold as since_other:
                await self._wait_turn(host, since_other)
                if self.pacer is not None:
                    self.pacer.sending(host)  # the time survives a crash while the request is in flight
                try:
                    resp = await self.client.request(method, url, **kwargs)
                except httpx.HTTPError as e:
                    unreachable = isinstance(e, httpx.ConnectError)
                    raise provider_error(url, "could not be reached" if unreachable else "did not respond",
                                         {"chyba": f"{type(e).__name__}: {e}"}, unreachable=unreachable) from e
                finally:
                    self._last[host] = self._clock()
        self._check(resp, host)
        return resp

    async def get(self, url: str, params: dict | None = None) -> httpx.Response:
        return await self._request("GET", url, params=params)

    async def post(self, url: str, data: dict, headers: dict | None = None) -> httpx.Response:
        """Form POST under the same lock, pacing and block detection as get(); redirects are followed."""
        return await self._request("POST", url, data=data, headers=headers)

    async def post_json(self, url: str, payload: dict):
        """JSON POST under the same lock and pacing; the answer parsed as JSON."""
        resp = await self._request("POST", url, json=payload)
        try:
            return resp.json()
        except ValueError as e:
            raise KatasterError("parser_drift", f"{resp.url.host}: expected JSON", details=resp.text[:300]) from e

    async def get_json(self, url: str, params: dict | None = None):
        resp = await self.get(url, params)
        try:
            return resp.json()
        except ValueError as e:
            snippet = resp.text[:300]
            raise KatasterError("parser_drift", f"{resp.url.host}: expected JSON", details=snippet) from e

    async def aclose(self) -> None:
        if self.pacer is not None:
            self.pacer.close()
        if self._client is not None:
            await self._client.aclose()


def check_response(resp: httpx.Response) -> None:
    host = resp.url.host
    text = resp.text[:20000] if resp.headers.get("content-type", "").startswith(("text/", "application/xhtml")) else ""
    if any(m in text for m in _BLOCK_MARKERS):
        raise KatasterError("blocked", f"{host} rejected the request (WAF).")
    if any(m in text for m in _CAPTCHA_MARKERS):
        raise KatasterError("captcha_required", f"{host} requires CAPTCHA; open it in a browser yourself.")
    if any(m in text for m in _CHALLENGE_MARKERS) and len(text) < 5000:
        raise KatasterError("blocked", f"{host} returned a bot challenge.")
    if resp.status_code in (403, 429):
        raise KatasterError("blocked", f"{host} HTTP {resp.status_code}")
    if resp.status_code >= 400:
        details: dict = {"http": resp.status_code}
        exc = ows_exception(resp.text)
        if exc is not None:
            details.update(exc)
        elif resp.status_code < 500:
            details["odpoved"] = resp.text[:300]
        raise provider_error(resp.url, f"returned an error (HTTP {resp.status_code})", details,
                             neutral=resp.status_code < 500 and not server_fault(exc))
