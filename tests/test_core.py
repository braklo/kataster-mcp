import json
import re
import stat
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kataster_mcp import http as http_mod
from kataster_mcp import ku
from kataster_mcp.cache import POSIX, Cache, Quota
from kataster_mcp.envelope import KatasterError
from kataster_mcp.http import Http, check_response
from kataster_mcp.normalize import fold, parcel_number
from kataster_mcp.policy import PUBLIC_POLICY, Policy
from kataster_mcp.server import create_server

FIX = Path(__file__).parent / "fixtures"


# --- normalisation -------------------------------------------------------

@pytest.mark.parametrize("text,reg,expected", [
    ("503", "auto", ("auto", "503")),
    ("503 / 1", "auto", ("auto", "503/1")),
    ("E 503", "auto", ("E", "503")),
    ("C-KN 660/66", "auto", ("C", "660/66")),
    ("parc. č. E 599/3", "auto", ("E", "599/3")),
    ("660/66", "C", ("C", "660/66")),
])
def test_parcel_number(text, reg, expected):
    assert parcel_number(text, reg) == expected


@pytest.mark.parametrize("text,reg", [("abc", "auto"), ("E 503", "C"), ("503-1", "auto")])
def test_parcel_number_invalid(text, reg):
    with pytest.raises(KatasterError) as e:
        parcel_number(text, reg)
    assert e.value.kind == "invalid_input"


def test_fold():
    assert fold("Vyšný  Kubín") == "vysny kubin"


# --- k.ú. table ----------------------------------------------------------

def test_ku_table_complete():
    t = ku.table()
    assert t["pocet"] == len(t["ku"]) > 3500


def test_ku_search_diacritics_and_code():
    assert [r["kod"] for r in ku.search("vysny kubin")] == ["871541"]
    assert ku.search("871541")[0]["nazov"] == "Vyšný Kubín"


def test_ku_rows_have_municipality_and_district():
    r = ku.search("871541")[0]
    assert (r["obec"], r["obec_kod"], r["okres"]) == ("Vyšný Kubín", "510181", "Dolný Kubín")
    assert all(x["okres"] for x in ku.table()["_rows"])


def test_ku_resolve_ambiguous():
    with pytest.raises(KatasterError) as e:
        ku.resolve("Kubín")
    assert e.value.kind == "ambiguous"
    assert {r["kod"] for r in e.value.details} >= {"812315", "871541"}


# --- pacing ----------------------------------------------------------------

class FakeTime:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def clock(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(s)
        self.t += s


def _mock_http(policy, handler, ft):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Http(policy, client=client, sleep=ft.sleep, clock=ft.clock)


@pytest.mark.anyio
async def test_eskn_pause_at_least_3s():
    ft = FakeTime()
    http = _mock_http(PUBLIC_POLICY, lambda r: httpx.Response(200, json={}), ft)
    for _ in range(3):
        await http.get("https://kataster.skgeodesy.sk/x")
    assert len(ft.slept) == 2
    assert all(3.0 <= s <= 4.0 for s in ft.slept)


@pytest.mark.anyio
async def test_other_host_pause():
    ft = FakeTime()
    http = _mock_http(PUBLIC_POLICY, lambda r: httpx.Response(200, json={}), ft)
    await http.get("https://inspirews.skgeodesy.sk/a")
    await http.get("https://inspirews.skgeodesy.sk/b")
    assert ft.slept == [1.0]


def test_public_policy_values():
    assert PUBLIC_POLICY.eskn_pause_s >= 3.0
    assert PUBLIC_POLICY.owners_daily_hard == 50
    assert PUBLIC_POLICY.owners_daily_soft is None


@pytest.mark.parametrize("body,status,kind", [
    ("<html>Request Rejected</html>", 200, "blocked"),
    ('<div class="g-recaptcha"></div>', 200, "captcha_required"),
    ("x", 403, "blocked"),
    ("x", 503, "unavailable"),
])
def test_check_response(body, status, kind):
    resp = httpx.Response(status, text=body, headers={"content-type": "text/html"},
                          request=httpx.Request("GET", "https://kataster.skgeodesy.sk/"))
    with pytest.raises(KatasterError) as e:
        check_response(resp)
    assert e.value.kind == kind


# --- cache and quota -------------------------------------------------------

def test_private_cache_permissions(tmp_path):
    c = Cache(tmp_path / "d" / "osoby.sqlite", private=True)
    assert not POSIX or stat.S_IMODE((tmp_path / "d" / "osoby.sqlite").stat().st_mode) == 0o600
    assert not POSIX or stat.S_IMODE((tmp_path / "d").stat().st_mode) == 0o700
    c.put("s", "v", "k", {"a": 1})
    assert c.get("s", "v", "k", None)[0] == {"a": 1}
    assert c.get("s", "other-version", "k", None) is None


def test_quota_counts_parcel_once(tmp_path):
    q = Quota(Cache(tmp_path / "o.sqlite", private=True).db)
    q.record("871541|E|503", "2026-10-07")
    q.record("871541|E|503", "2026-10-07")
    q.record("871541|E|599/3", "2026-10-07")
    assert q.used("2026-10-07") == 2
    assert q.used("2026-10-08") == 0


# --- tools -----------------------------------------------------------------

def _server(tmp_path, handler):
    ft = FakeTime()
    return create_server(PUBLIC_POLICY, data_dir=tmp_path, limits_dir=tmp_path / "limity", http=_mock_http(PUBLIC_POLICY, handler, ft))


def _wfs_handler(calls):
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
    empty = {"type": "FeatureCollection", "features": []}

    def handler(request: httpx.Request):
        calls.append(request)
        cql = request.url.params.get("CQL_FILTER", "")
        if "cp_uo" in request.url.path and "871541_503.E" in cql:
            return httpx.Response(200, json=e503)
        return httpx.Response(200, json=empty)
    return handler


def unread_building(page: str, parcel: str, instead: str = "1/1, 1/2") -> str:
    """LV page with one more building: its parcel is not in the form 123 or 123/4 and its 'Právny vzťah' row
    names LV 9999."""
    note = page.index("Právny vzťah k pozemku")
    start = page.rfind("<tr", 0, page.rfind("<tr", 0, note))
    end = page.index("</tr>", note) + len("</tr>")
    assert page[start:end].count(parcel) == 2
    extra = re.sub(r"vlastníctva č\.\s*\d[\d ]*", "vlastníctva č. 9999", page[start:end].replace(parcel, instead))
    assert "9999" in extra
    return page[:end] + extra + page[end:]


async def _call(server, name, args):
    res = await server.call_tool(name, args)
    return res.structured_content or json.loads(res.content[0].text)


@pytest.mark.anyio
async def test_parcela_auto_finds_e_and_caches(tmp_path):
    calls = []
    s = _server(tmp_path, _wfs_handler(calls))
    out = await _call(s, "kataster_parcela", {"ku": "Vyšný Kubín", "cislo": "503"})
    d = out["data"]
    assert (d["register"], d["cislo"], d["ku_kod"], d["vymera_m2"]) == ("E", "503", "871541", 1286)
    assert d["ku_nazov"] == "Vyšný Kubín" and "geometria" not in d
    assert 49 < d["referencny_bod"]["lat"] < 50 and 19 < d["referencny_bod"]["lon"] < 20
    assert len(calls) == 2  # C and E
    out2 = await _call(s, "kataster_parcela", {"ku": "871541", "cislo": "E 503", "geometria": True})
    assert len(calls) == 2  # served from cache
    assert out2["zdroje"][0]["z_cache"] is True and out2["data"]["geometria"]["type"] == "Polygon"


@pytest.mark.anyio
async def test_parcela_not_found_has_coverage(tmp_path):
    s = _server(tmp_path, _wfs_handler([]))
    with pytest.raises(ToolError) as e:
        await s.call_tool("kataster_parcela", {"ku": "871541", "cislo": "99999"})
    body = json.loads(str(e.value).split(": ", 1)[-1]) if not str(e.value).startswith("{") else json.loads(str(e.value))
    assert body["chyba"]["typ"] == "not_found" and "coverage" in body["chyba"]


@pytest.mark.anyio
async def test_parcela_rejects_swapped_point(tmp_path):
    s = _server(tmp_path, _wfs_handler([]))
    with pytest.raises(ToolError, match="outside Slovakia"):
        await s.call_tool("kataster_parcela", {"lat": 19.3, "lon": 49.17})


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_parcela_auto_ambiguous_when_in_c_and_e(tmp_path):
    # Real case: 871541 has both C 503 (28 m²) and E 503 (1 286 m²).
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
    c503 = json.loads(json.dumps(e503))
    p = c503["features"][0]["properties"]
    p["nationalCadastralReference"] = "871541_503.C"
    p["areaValue"]["value"] = 28

    def handler(request):
        return httpx.Response(200, json=e503 if "cp_uo" in request.url.path else c503)

    s = _server(tmp_path, handler)
    with pytest.raises(ToolError, match='"ambiguous"'):
        await s.call_tool("kataster_parcela", {"ku": "871541", "cislo": "503"})
    out = await _call(s, "kataster_parcela", {"ku": "871541", "cislo": "503", "register": "C"})
    assert out["data"]["vymera_m2"] == 28


# --- provider errors (unavailable) ---------------------------------------------

def _wfs_400(body: str) -> httpx.Response:
    return httpx.Response(400, text=body, headers={"content-type": "application/xml"}, request=httpx.Request(
        "GET", "https://inspirews.skgeodesy.sk/geoserver/cp/ows?service=WFS&request=GetFeature"))


def test_ows_exception_report_kept_whole_with_a_plain_message():
    body = (Path(__file__).parent / "fixtures" / "wfs_exception_report_jit.xml").read_text(encoding="utf8")
    with pytest.raises(KatasterError) as e:
        check_response(_wfs_400(body))
    err = e.value
    assert err.kind == "unavailable"
    assert "ÚGKK INSPIRE WFS" in err.message and "provider" in err.message and "try again later" in err.message
    assert "local cache" in err.message  # parcels: the cached ones still work
    assert "PSQLException" not in err.message  # technical text only in details
    assert err.details["http"] == 400
    (exc,) = err.details["vynimky"]
    assert exc["kod"] == "NoApplicableCode"
    assert "Invalid summary version 10" in exc["text"] and exc["text"].endswith("END-OF-EXCEPTION-TEXT")
    assert len(exc["text"]) > 300  # more than the old 300-character snippet


def test_ows_exception_text_is_capped():
    body = ('<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1"><ows:Exception exceptionCode="X">'
            f'<ows:ExceptionText>{"a" * 5000}</ows:ExceptionText></ows:Exception></ows:ExceptionReport>')
    with pytest.raises(KatasterError) as e:
        check_response(_wfs_400(body))
    assert len(e.value.details["vynimky"][0]["text"]) == http_mod.EXCEPTION_TEXT_MAX


def test_other_errors_keep_a_snippet_and_name_the_source():
    resp = httpx.Response(404, text="not found " * 100, request=httpx.Request("GET", "https://portal.vupop.sk/x"))
    with pytest.raises(KatasterError) as e:
        check_response(resp)
    assert "VÚPOP" in e.value.message and "local cache" not in e.value.message
    assert e.value.details == {"http": 404, "odpoved": resp.text[:300]}
    resp = httpx.Response(503, text="x", request=httpx.Request("GET", "https://example.test/y"))
    with pytest.raises(KatasterError) as e:
        check_response(resp)
    assert e.value.message.startswith("example.test (example.test) returned an error (HTTP 503)")
    assert e.value.details == {"http": 503}


@pytest.mark.anyio
async def test_timeout_is_a_provider_error(tmp_path):
    def boom(request):
        raise httpx.ReadTimeout("timed out", request=request)
    ft = FakeTime()
    http = Http(PUBLIC_POLICY, client=httpx.AsyncClient(transport=httpx.MockTransport(boom)), sleep=ft.sleep, clock=ft.clock)
    with pytest.raises(KatasterError) as e:
        await http.get("https://inspirews.skgeodesy.sk/geoserver/cp_uo/ows")
    assert e.value.kind == "unavailable" and "did not respond" in e.value.message and "local cache" in e.value.message
    assert e.value.details == {"chyba": "ReadTimeout: timed out"}


@pytest.mark.anyio
async def test_no_connection_points_at_the_users_network_too():
    def boom(request):
        raise httpx.ConnectError("name resolution failed", request=request)
    ft = FakeTime()
    http = Http(PUBLIC_POLICY, client=httpx.AsyncClient(transport=httpx.MockTransport(boom)), sleep=ft.sleep, clock=ft.clock)
    with pytest.raises(KatasterError) as e:
        await http.get("https://mpt.svp.sk/x")
    assert "SVP" in e.value.message and "could not be reached" in e.value.message
    assert "internet connection" in e.value.message


INVALID_PARAM = ('<?xml version="1.0" encoding="UTF-8"?><ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" '
                 'version="2.0.0"><ows:Exception exceptionCode="InvalidParameterValue" locator="typeName">'
                 "<ows:ExceptionText>Feature type cp:Nothing unknown</ows:ExceptionText></ows:Exception></ows:ExceptionReport>")


@pytest.mark.parametrize("body,blames_provider", [
    ((Path(__file__).parent / "fixtures" / "wfs_exception_report_jit.xml").read_text(encoding="utf8"), True),
    (INVALID_PARAM, False),
    ("<html>Bad Request</html>", False),
], ids=["fault in the server", "invalid parameter", "not a report"])
def test_4xx_blames_the_provider_only_for_a_fault_inside_the_server(body, blames_provider):
    with pytest.raises(KatasterError) as e:
        check_response(_wfs_400(body))
    m = e.value.message
    assert e.value.kind == "unavailable" and m.startswith("ÚGKK INSPIRE WFS (parcels) (inspirews.skgeodesy.sk)")
    assert ("provider's side" in m) is blames_provider
    assert ("report it as a bug" in m) is (not blames_provider)
    assert e.value.details["http"] == 400


def test_5xx_always_blames_the_provider_and_blocks_stay_blocks():
    resp = httpx.Response(502, text="x", request=httpx.Request("GET", "https://portal.vupop.sk/x"))
    with pytest.raises(KatasterError) as e:
        check_response(resp)
    assert "provider's side" in e.value.message
    for code in (403, 429):
        r = httpx.Response(code, text="x", request=httpx.Request("GET", "https://portal.vupop.sk/x"))
        with pytest.raises(KatasterError) as e:
            check_response(r)
        assert e.value.kind == "blocked"


def test_server_fault_detection():
    assert http_mod.server_fault({"vynimky": [{"kod": "NoApplicableCode", "text": "x"}]})
    assert http_mod.server_fault({"vynimky": [{"kod": None, "text": "org.postgresql.util.PSQLException: FATAL"}]})
    assert not http_mod.server_fault({"vynimky": [{"kod": "MissingParameterValue", "text": "typeName missing"}]})
    assert not http_mod.server_fault(None)
