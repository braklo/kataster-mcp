"""Labels and notes of parcels in kataster_skupina: returned as given, summed by label, stored nowhere; and a parcel
given more than once counts once. Offline; the parcels are shifted copies of one fixture, every label and note is invented."""

import json
import logging
import unicodedata

import httpx
import pytest
from mcp import Client

from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.skupina import MAX_LABEL, MAX_NOTE, GroupParcel, ParcelRef, label_sums
from test_core import FakeTime, _call, _mock_http
from test_mapa import _shifted

AREA = {"503": 1286, "998": 700, "999": 14}
LABEL, NOTE = "znacka-qx7", "poznamka-qx7 volny text"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _server(tmp_path, calls):
    def handler(req: httpx.Request):
        calls.append(req)
        cql = req.url.params.get("CQL_FILTER", "")
        number = next((n for n in AREA if f"871541_{n}.E" in cql), None)
        if number is None:
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})
        fc = _shifted(number)
        fc["features"][0]["properties"]["areaValue"]["value"] = AREA[number]
        return httpx.Response(200, json=fc)

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


def _parcel(number: str, **words) -> dict:
    return {"ku": "871541", "cislo": f"E {number}", **words}


def _sums(*labels: str | None) -> list[tuple]:
    refs = [str(i) for i in range(len(labels))]
    rows = label_sums([GroupParcel(ku="1", cislo="1", stitok=t) for t in labels], refs, {r: 10 ** int(r) for r in refs})
    return [(r["stitok"], r["pocet_parciel"], r["vymera_m2"]) for r in rows]


# --- sums by label

@pytest.mark.parametrize("labels, sums", [
    (("a", "b", "a"), [("a", 2, 101), ("b", 1, 10)]),
    ((None, "b", None, "a"), [("b", 1, 10), ("a", 1, 1000), (None, 2, 101)]),
    (("Kúpené", " kúpené ", "KÚPENÉ"), [("Kúpené", 3, 111)]),
    (("v  jednaní", "v jednaní"), [("v jednaní", 2, 11)]),
    (("kúpené", unicodedata.normalize("NFD", "kúpené")), [("kúpené", 2, 11)]),
    (("kúpa", "kupa"), [("kúpa", 1, 1), ("kupa", 1, 10)]),
    (("a", "", "   "), [("a", 1, 1), (None, 2, 110)]),
], ids=["by label", "without a label last", "letter case and spaces around", "spaces inside", "composed accents",
        "diacritics differ", "blank is no label"])
def test_sums_by_label(labels, sums):
    assert _sums(*labels) == sums


@pytest.mark.anyio
async def test_words_come_back_unchanged_and_sums_match_the_total(tmp_path):
    parcels = [_parcel("503", stitok=" Kúpené ", poznamka="  prvý riadok\ndruhý  "), _parcel("998", poznamka="bez štítku"),
               _parcel("999", stitok="kúpené")]
    data = (await _call(_server(tmp_path, []), "kataster_skupina", {"parcely": parcels}))["data"]
    assert [(r["parcela"], r.get("stitok"), r.get("poznamka")) for r in data["parcely"]] == [
        ("871541 E 503", " Kúpené ", "  prvý riadok\ndruhý  "), ("871541 E 998", None, "bez štítku"), ("871541 E 999", "kúpené", None)]
    assert "stitok" not in data["parcely"][1] and "poznamka" not in data["parcely"][2]
    assert data["podla_stitkov"] == [{"stitok": "Kúpené", "pocet_parciel": 2, "vymera_m2": 1300},
                                     {"stitok": None, "pocet_parciel": 1, "vymera_m2": 700}]
    assert data["spolu_vymera_m2"] == sum(r["vymera_m2"] for r in data["podla_stitkov"]) == 2000


@pytest.mark.anyio
async def test_answer_and_requests_without_labels_are_as_before(tmp_path):
    plain, labelled = [], []
    parcels = [_parcel("503"), _parcel("998")]
    before = (await _call(_server(tmp_path / "a", plain), "kataster_skupina", {"parcely": parcels}))["data"]
    assert set(before) == {"parcely", "spolu_vymera_m2", "pocet_suvislych_celkov"}
    assert all(set(r) == {"parcela", "vymera_m2", "hranici_s"} for r in before["parcely"])
    after = (await _call(_server(tmp_path / "b", labelled), "kataster_skupina",
                         {"parcely": [{**p, "stitok": LABEL, "poznamka": NOTE} for p in parcels]}))["data"]
    assert [str(r.url) for r in plain] == [str(r.url) for r in labelled] != []
    assert after.pop("podla_stitkov") and [r.pop("stitok") + r.pop("poznamka") for r in after["parcely"]] == [LABEL + NOTE] * 2
    assert after == before


# --- a parcel given more than once

@pytest.mark.anyio
async def test_repeated_parcel_counts_once_and_is_named(tmp_path):
    calls, once = [], []
    again = [_parcel("503"), _parcel("998"), {"ku": "Vyšný Kubín", "cislo": "503", "register": "E"}, _parcel("503")]
    out = await _call(_server(tmp_path / "a", calls), "kataster_skupina", {"parcely": again, "susedia": True})
    plain = await _call(_server(tmp_path / "b", once), "kataster_skupina", {"parcely": again[:2], "susedia": True})
    assert out["varovania"] == ["Parcel 871541 E 503 was given 3 times (items 1, 3, 4 of parcely); it counts once."]
    assert plain["varovania"] == [] and out["data"]["parcely"][0].pop("opakovania") == [{"poradie": 3}, {"poradie": 4}]
    assert out["data"] == plain["data"] and out["data"]["spolu_vymera_m2"] == 1986
    assert [str(r.url) for r in calls] == [str(r.url) for r in once]


@pytest.mark.anyio
async def test_neighbour_in_the_group_is_listed_once(tmp_path, monkeypatch):
    monkeypatch.setattr("kataster_mcp.skupina.shared_boundary_m", lambda a, b, lat0: 5.0)
    out = await _call(_server(tmp_path, []), "kataster_skupina", {"parcely": [_parcel("503"), _parcel("998"), _parcel("998")]})
    assert [[h["parcela"] for h in r["hranici_s"]] for r in out["data"]["parcely"]] == [["871541 E 998"], ["871541 E 503"]]


@pytest.mark.anyio
async def test_repeated_parcel_keeps_every_note_and_counts_under_each_label(tmp_path):
    parcels = [_parcel("503", stitok="b", poznamka="prvá"), _parcel("998", stitok="B"), _parcel("503", stitok="a", poznamka="druhá"),
               _parcel("503", stitok=" A "), _parcel("503", poznamka="štvrtá"), _parcel("999")]
    out = await _call(_server(tmp_path, []), "kataster_skupina", {"parcely": parcels})
    data = out["data"]
    assert [r["parcela"] for r in data["parcely"]] == ["871541 E 503", "871541 E 998", "871541 E 999"]
    first = data["parcely"][0]
    assert (first["stitok"], first["poznamka"]) == ("b", "prvá")
    assert first["opakovania"] == [{"poradie": 3, "stitok": "a", "poznamka": "druhá"}, {"poradie": 4, "stitok": " A "},
                                   {"poradie": 5, "poznamka": "štvrtá"}]
    assert not any("opakovania" in r for r in data["parcely"][1:])
    assert data["podla_stitkov"] == [{"stitok": "b", "pocet_parciel": 2, "vymera_m2": 1986},
                                     {"stitok": "a", "pocet_parciel": 1, "vymera_m2": 1286},
                                     {"stitok": None, "pocet_parciel": 1, "vymera_m2": 14}]
    assert data["spolu_vymera_m2"] == 2000
    assert len(out["varovania"]) == 2 and "items 1, 3, 4, 5" in out["varovania"][0] and "adds up to more" in out["varovania"][1]


@pytest.mark.anyio
@pytest.mark.parametrize("labels", [("a", "A "), ("a", None), (None, "a")])
async def test_one_label_on_a_repeated_parcel_keeps_the_sums_equal(tmp_path, labels):
    out = await _call(_server(tmp_path, []), "kataster_skupina", {"parcely": [_parcel("503", stitok=t) for t in labels]})
    assert [(r["pocet_parciel"], r["vymera_m2"]) for r in out["data"]["podla_stitkov"]] == [(1, 1286)]
    assert out["data"]["podla_stitkov"][0]["stitok"] == "a" and len(out["varovania"]) == 1


# --- limits

@pytest.mark.anyio
@pytest.mark.parametrize("field, most", [("stitok", MAX_LABEL), ("poznamka", MAX_NOTE)])
async def test_too_long_is_refused_before_any_request(tmp_path, field, most):
    calls = []
    s = _server(tmp_path, calls)
    with pytest.raises(Exception) as err:
        await s.call_tool("kataster_skupina", {"parcely": [_parcel("503"), _parcel("998", **{field: "q" * (most + 1)})]})
    said = str(err.value)
    error = json.loads(said[said.index("{"):])["chyba"]
    assert error["typ"] == "invalid_input" and error["sprava"] == f"parcely, item 2: {field} has {most + 1} characters, at most {most}."
    assert calls == []
    row = (await _call(s, "kataster_skupina", {"parcely": [_parcel("503", **{field: "q" * most})]}))["data"]["parcely"][0]
    assert row[field] == "q" * most


# --- nothing is kept

def _traces(folder, *words: str) -> list[str]:
    files = [f for f in folder.rglob("*") if f.is_file()]
    return [f.name for f in files if any(w.encode() in f.read_bytes() for w in words)]


@pytest.mark.anyio
async def test_words_are_neither_stored_nor_sent_nor_logged(tmp_path, caplog):
    calls = []
    caplog.set_level(logging.DEBUG)
    words = {"stitok": LABEL, "poznamka": NOTE}
    async with Client(_server(tmp_path, calls)) as client:
        good = await client.call_tool("kataster_skupina", {"parcely": [_parcel("503", **words)] * 2, "susedia": True})
        assert not good.is_error and LABEL in good.content[0].text and NOTE in good.content[0].text
        for bad in (_parcel("503", stitok=LABEL * 9, poznamka=NOTE), _parcel("503", stitok=LABEL, poznamka=NOTE * 99),
                    _parcel("111", **words), _parcel("503", stitok=[LABEL], poznamka=NOTE)):
            assert (await client.call_tool("kataster_skupina", {"parcely": [bad]})).is_error
    assert "kataster_skupina" in caplog.text  # the refused calls are logged, so the log was really watched
    assert "qx7" not in caplog.text
    assert calls and not any("qx7" in str(r.url) or b"qx7" in r.content for r in calls)
    assert _traces(tmp_path, "871541") != []  # the parcel itself is in the cache, so the search does find things
    assert _traces(tmp_path, "qx7") == []


@pytest.mark.anyio
async def test_only_the_group_takes_words_and_a_map_drops_them(tmp_path):
    s = _server(tmp_path, [])
    tools = {t.name: t for t in await s.list_tools()}
    group = tools["kataster_skupina"]
    takes = {name for name, t in tools.items() if "poznamka" in json.dumps(t.input_schema) or "stitok" in json.dumps(t.input_schema)}
    assert takes == {"kataster_skupina"} and "stitok" not in ParcelRef.model_fields
    assert "ParcelRef" in json.dumps(group.input_schema["properties"]["referencne"])
    assert GroupParcel(ku="1", cislo="1").register == "auto"  # a subclass without its own field would inherit a method here
    said = " ".join(group.description.split())
    assert "kept by the user or by you" in said and "personal data of third parties" in said
    out = await _call(s, "kataster_mapa", {"parcely": [_parcel("503", stitok=LABEL, poznamka=NOTE)],
                                           "format": ["geojson", "kml", "dxf"], "out_dir": str(tmp_path / "mapy")})
    assert len(list((tmp_path / "mapy").iterdir())) == 3 and "qx7" not in json.dumps(out)
    assert _traces(tmp_path, "qx7") == []
