"""Usual rent per cadastral unit (layer obvykle_najomne): synthetic CSV only, no real table."""

import json
from pathlib import Path

import httpx
import pytest

from kataster_mcp.cache import Cache
from kataster_mcp.envelope import KatasterError
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import layers as L
from kataster_mcp.sources import ovn

from test_core import FakeTime, _call, _mock_http

FIX = Path(__file__).parent / "fixtures"
HEAD = "cadastral_area_id;kataster;okres;eur/ha;poznámka"
FILL = [f"{100000 + i};Obec {i};Okres;{10 + i % 90},{i % 100:02d};" for i in range(ovn.MIN_ROWS)]


def _csv(*rows, head=HEAD, fill=FILL) -> bytes:
    return "\r\n".join([head, *fill, *rows, ""]).encode("cp1250")


def _http(raw, asked=None):
    def handler(request: httpx.Request):
        if asked is not None:
            asked.append(str(request.url))
        return httpx.Response(200, content=raw, headers={"content-type": "text/csv"})
    return _mock_http(PUBLIC_POLICY, handler, FakeTime())


def _target(ku="871541", area=1286.0):
    return L.Target(lat=0, lon=0, ku_kod=ku, vymera_m2=area)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_values_marks_and_decimal_comma():
    t = ovn.parse_csv(_csv("871541;Vyšný Kubín;Dolný Kubín;41,69;", "800074;Abrahámovce;Kežmarok;22,6;*", "800001;A;B;150;"))
    assert t["871541"] == [41.69, False] and t["800074"] == [22.6, True] and t["800001"] == [150.0, False]
    assert len(t) == ovn.MIN_ROWS + 3


@pytest.mark.parametrize("row", [
    "871541;A;B;41.69;", "871541;A;B;4 169;", "871541;A;B;1.041,69;", "871541;A;B;41,695;", "871541;A;B;;",
    "871541;A;B;0;", "871541;A;B;0,00;", "871541;A;B;-5,00;", "871541;A;B;n/a;", "871541;A;B;41,69;?", "871541;A;B;41,69;1",
    "871541;A;B;41,69", "871541;A;B;41,69;;", "871541;A;B"])
def test_unreadable_row_is_unknown_not_zero(row):
    assert ovn.parse_csv(_csv(row))["871541"] is None


def test_two_rows_of_one_unit():
    same, other = "871541;A;B;41,69;", "871541;A;B;41,70;"
    assert ovn.parse_csv(_csv(same, same))["871541"] == [41.69, False]
    for rows in ((same, other), (other, same), (same, other, same), (same, same + "*"), (same, "871541;A;B;x;")):
        assert ovn.parse_csv(_csv(*rows))["871541"] is None, rows


@pytest.mark.parametrize("head", [
    "okres;kataster;catastral_area_id;eur/ha;poznamka",  # the header of the 2023 and 2024 files
    "cadastral_area_id;okres;kataster;eur/ha;poznámka", "cadastral_area_id;kataster;okres;poznámka;eur/ha",
    "cadastral_area_id;kataster;okres;eur/ha", "cadastral_area_id;kataster;okres;eur/ha;poznámka;rok",
    "cadastral_area_id;kataster;okres;eur/ár;poznámka", "cadastral_area_id,kataster,okres,eur/ha,poznámka"])
def test_other_header_is_refused(head):
    with pytest.raises(ValueError, match="columns are not"):
        ovn.parse_csv(_csv("871541;A;B;41,69;", head=head))


def test_cut_or_empty_file_is_refused():
    with pytest.raises(ValueError, match="readable rows"):
        ovn.parse_csv(_csv(fill=FILL[:-1]))
    with pytest.raises(ValueError, match="readable rows"):  # a decimal point in the whole file
        ovn.parse_csv(_csv(fill=[r.replace(",", ".") for r in FILL]))
    with pytest.raises(ValueError, match="empty file"):
        ovn.parse_csv(b"")
    with pytest.raises(ValueError, match="columns are not"):
        ovn.parse_csv(b"<html><body>error</body></html>")


@pytest.mark.anyio
async def test_reported_rent():
    out = await ovn.obvykle_najomne(_http(_csv("871541;A;B;41,69;")), _target())
    assert {k: v for k, v in out.items() if k != "poznamka"} == {
        "ku_kod": "871541", "rok": ovn.YEAR, "eur_ha": 41.69, "vypocitane": False, "prepocet_na_parcelu_eur_rok": 5.36}
    for part in ("whole cadastral unit", "farmland leased for farming by a business", "without the land tax", "§ 1 ods. 3",
                 "504/2003", "172/2018", "Not the rent of this parcel or of its kind of land", "not a market offer",
                 "prepocet_na_parcelu_eur_rok only multiplies"):
        assert part in out["poznamka"], part
    assert "calculation" not in out["poznamka"]


@pytest.mark.anyio
async def test_calculated_value_says_so():
    out = await ovn.obvykle_najomne(_http(_csv("871541;A;B;23,22;*")), _target())
    assert out["vypocitane"] is True and out["eur_ha"] == 23.22 and out["prepocet_na_parcelu_eur_rok"] == 2.99
    for part in ("NOT a rent reported from leases", "§ 5 ods. 4 vyhlášky č. 172/2018 Z. z.", "2 % of the value of arable land",
                 "582/2004", "less than a third", "highest one of the neighbouring units", "not for this parcel",
                 "not a market offer"):
        assert part in out["poznamka"], part
    assert "average agreed rent" not in out["poznamka"]


@pytest.mark.anyio
@pytest.mark.parametrize("area", [None, 0])
async def test_without_area_no_amount_for_the_parcel(area):
    for row in ("871541;A;B;41,69;", "871541;A;B;41,69;*"):
        out = await ovn.obvykle_najomne(_http(_csv(row)), _target(area=area))
        assert out["eur_ha"] == 41.69 and "prepocet" not in json.dumps(out)


@pytest.mark.anyio
async def test_unknown_unit_and_unreadable_row():
    http = _http(_csv("871541;A;B;x;"))
    for ku, why in (("999999", ovn.MISSING), ("871541", ovn.UNREADABLE)):
        assert await ovn.obvykle_najomne(http, _target(ku)) == {
            "ku_kod": ku, "rok": ovn.YEAR, "stav": "nezistene", "dovod": why}
    with pytest.raises(KatasterError):
        await ovn.obvykle_najomne(http, L.Target(lat=49.18, lon=19.32))


@pytest.mark.anyio
async def test_changed_file_is_reported_and_not_cached(tmp_path):
    store = Cache(tmp_path / "cache.sqlite", private=False)
    with pytest.raises(KatasterError) as e:
        await ovn.obvykle_najomne(_http(_csv(head="a;b;c;d;e")), _target(), store=store)
    assert e.value.kind == "parser_drift"
    out = await ovn.obvykle_najomne(_http(_csv("871541;A;B;41,69;")), _target(), store=store)
    assert out["eur_ha"] == 41.69  # the bad file left nothing behind


@pytest.mark.anyio
async def test_table_is_downloaded_once_for_all_units(tmp_path):
    store, asked = Cache(tmp_path / "cache.sqlite", private=False), []
    http = _http(_csv("871541;A;B;41,69;", "800074;C;D;22,62;*", "800001;E;F;x;"), asked)
    a, b, c = [await ovn.obvykle_najomne(http, _target(ku), store=store) for ku in ("871541", "800074", "800001")]
    assert (a["eur_ha"], a["vypocitane"], b["eur_ha"], b["vypocitane"]) == (41.69, False, 22.62, True)
    assert c["stav"] == "nezistene"  # an unreadable row survives the cache as unknown
    assert len(asked) == 1 and asked[0].endswith(ovn.DIST_ID)
    assert L.LAYERS["obvykle_najomne"].needs_store


@pytest.mark.anyio
async def test_layer_in_the_tool(tmp_path):
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
    downloads = []

    def handler(request: httpx.Request):
        if request.url.host == "inspirews.skgeodesy.sk":
            ok = "cp_uo" in request.url.path and "_503.E" in request.url.params.get("CQL_FILTER", "")
            return httpx.Response(200, json=e503 if ok else {"type": "FeatureCollection", "features": []})
        if request.url.host == "data.slovensko.sk":
            downloads.append(request.url.params["id"])
            return httpx.Response(200, content=_csv("871541;A;B;41,69;"), headers={"content-type": "text/csv"})
        return httpx.Response(503)

    s = create_server(PUBLIC_POLICY, data_dir=tmp_path, limits_dir=tmp_path / "limity",
                      http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))
    args = {"ku": "871541", "cislo": "E 503", "vrstvy": ["obvykle_najomne"]}
    out = await _call(s, "kataster_vrstvy", args)
    d = out["data"]["vrstvy"]["obvykle_najomne"]
    assert (d["eur_ha"], d["rok"], d["vypocitane"], d["prepocet_na_parcelu_eur_rok"]) == (41.69, ovn.YEAR, False, 5.36)
    src = {z["id"]: z for z in out["zdroje"]}["mprv_ovn"]
    assert src["licencia"] == "CC BY 4.0" and src["oficialny"] is True and src["cas"]
    await _call(s, "kataster_vrstvy", args)
    assert downloads == [ovn.DIST_ID]
