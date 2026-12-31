"""A number that belongs to more parcels: the point says which one, and nothing of the others gets into the answer."""

import json
import sqlite3
from dataclasses import replace

import pytest

from kataster_mcp import oblast, sprava
from kataster_mcp.sources import eskn, layers, susedia
from test_core import _call
from test_osoba import _err
from umely_portal import KU, Parcel, Portal

A = Parcel("E", "975", 0, 558, 1, original="2", inside="2")
B = Parcel("E", "975", 10, 297, 2, original="3", inside="1")
NEXT = Parcel("E", "975", 11, 400, 3, original="4", inside="2")  # shares a side with B
PLAIN = Parcel("E", "975", 30, 124, 4)  # no original k.ú.: its full number is the bare one
OVER = Parcel("C", "975", 0, 700, 5, inside="1")  # lies over A
FAR = Parcel("C", "975", 50, 710, 6)
ONE = Parcel("E", "12/3", 12, 80, 7, original="2")  # the only one with its number, next to NEXT
REF = {"ku": KU, "cislo": "975"}
OUTSIDE = {"lat": 49.3, "lon": 19.5}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _border(p: Parcel) -> dict:
    """The middle of the east side."""
    _, south, east, north = p.shape.bounds
    return {"lat": (south + north) / 2, "lon": east}


def _keys(tmp_path, base: str) -> list[str]:
    with sqlite3.connect(tmp_path / "data" / f"{base}.sqlite") as db:
        return [k for (k,) in db.execute("SELECT kluc FROM cache")]


@pytest.mark.anyio
@pytest.mark.parametrize(("parcels", "says", "silent"), [
    ((A, FAR), ["both registers C and E", "(register)"], ["lat and lon"]),
    ((A, B), ["2 parcels of register E", "lat and lon"], ["both registers", "say the register"]),
    ((A, B, NEXT, PLAIN), ["4 parcels of register E", "lat and lon"], ["both registers", "say the register"]),
    ((FAR, A, B), ["1 parcel of register C and 2 parcels of register E", "say the register", "lat and lon"], ["both registers"]),
])
async def test_the_error_says_what_is_repeated_and_lists_it(tmp_path, parcels, says, silent):
    s = Portal(*parcels).server(tmp_path)
    for tool in ("kataster_parcela", "kataster_vlastnici", "kataster_vrstvy", "kataster_sprava"):
        err = await _err(s, tool, REF)
        assert err["typ"] == "ambiguous", tool
        assert all(t in err["sprava"] for t in says) and not any(t in err["sprava"] for t in silent), err["sprava"]
        assert [(p["register"], p["vymera_m2"], p["referencny_bod"]) for p in err["detail"]] == [
            (p.register, p.area, p.point) for r in "CE" for p in parcels if p.register == r]
        assert not any("kluc" in p or "geometria" in p for p in err["detail"])
    assert s.app_state.quota.used() == 0


@pytest.mark.anyio
async def test_the_register_is_enough_where_it_has_one(tmp_path):
    s = Portal(FAR, A, B).server(tmp_path)
    out = await _call(s, "kataster_parcela", {**REF, "register": "C"})
    assert out["data"]["vymera_m2"] == FAR.area and "pocet_s_rovnakym_cislom" not in out["data"] and not out["varovania"]
    assert "2 parcels of register E" in (await _err(s, "kataster_parcela", {**REF, "register": "E"}))["sprava"]
    by_point = [(await _call(s, "kataster_parcela", {**REF, **p.point}))["data"] for p in (FAR, B)]
    assert [(p["vymera_m2"], p.get("pocet_s_rovnakym_cislom")) for p in by_point] == [(FAR.area, None), (B.area, 2)]


@pytest.mark.anyio
async def test_the_point_says_which_one_without_another_request(tmp_path):
    portal = Portal(A, B, NEXT, PLAIN)
    s = portal.server(tmp_path)
    await _err(s, "kataster_parcela", REF)
    before = list(portal.calls)
    for p in portal.parcels:
        out = await _call(s, "kataster_parcela", {**REF, **p.point})
        assert out["data"]["vymera_m2"] == p.area and out["data"]["pocet_s_rovnakym_cislom"] == 4
        assert "kluc" not in out["data"]
        assert [w for w in out["varovania"] if "belongs to 4 parcels" in w and f"{p.area} m²" in w]
    assert portal.calls == before


@pytest.mark.anyio
async def test_a_point_that_does_not_say_one_parcel_is_an_error(tmp_path):
    s = Portal(A, B, NEXT).server(tmp_path)
    for tool in ("kataster_parcela", "kataster_vlastnici", "kataster_vrstvy", "kataster_sprava"):
        err = await _err(s, tool, {**REF, **OUTSIDE})
        assert err["typ"] == "not_found" and "any of the 3 parcels" in err["sprava"] and len(err["detail"]) == 3
    err = await _err(s, "kataster_parcela", {**REF, **_border(B)})
    assert err["typ"] == "ambiguous" and "common boundary" in err["sprava"]
    assert [p["vymera_m2"] for p in err["detail"]] == [B.area, NEXT.area]
    assert (await _call(s, "kataster_parcela", {**REF, **_border(NEXT)}))["data"]["vymera_m2"] == NEXT.area
    for half in ({"lat": 49.18}, {"lon": 19.31}):
        assert (await _err(s, "kataster_parcela", {**REF, **half}))["typ"] == "invalid_input"
        assert (await _err(s, "kataster_vlastnici", {**REF, **half}))["typ"] == "invalid_input"
    swapped = {"lat": A.point["lon"], "lon": A.point["lat"]}
    assert "swapped" in (await _err(s, "kataster_parcela", {**REF, **swapped}))["sprava"]
    assert s.app_state.quota.used() == 0


@pytest.mark.anyio
async def test_a_point_in_both_registers_asks_for_the_register(tmp_path):
    s = Portal(OVER, A, B).server(tmp_path)
    err = await _err(s, "kataster_parcela", {**REF, **A.point})
    assert err["typ"] == "ambiguous" and "both registers C and E at this point" in err["sprava"]
    assert [p["vymera_m2"] for p in err["detail"]] == [OVER.area, A.area]
    for reg, p in (("C", OVER), ("E", A)):
        assert (await _call(s, "kataster_parcela", {**REF, **A.point, "register": reg}))["data"]["vymera_m2"] == p.area
    assert (await _call(s, "kataster_parcela", {**REF, **B.point}))["data"]["vymera_m2"] == B.area


@pytest.mark.anyio
async def test_a_number_of_one_parcel_works_as_before(tmp_path):
    portal = Portal(ONE, A)
    s = portal.server(tmp_path)
    one = {"ku": KU, "cislo": "12/3"}
    for tool, args in (("kataster_parcela", {}), ("kataster_vlastnici", {}), ("kataster_vrstvy", {"vrstvy": ["zastavane_uzemie"]})):
        plain, pointed = [(await _call(s, tool, {**one, **args, **pt}))["data"] for pt in ({}, ONE.point)]
        assert plain == pointed and "pocet_s_rovnakym_cislom" not in plain
    err = await _err(s, "kataster_parcela", {**one, **A.point})
    assert err["typ"] == "not_found" and "parcel E 12/3" in err["sprava"] and len(err["detail"]) == 1
    assert f"{KU}_12/3.E" in _keys(tmp_path, "osoby") and f"zastavane_uzemie|{KU}_12/3.E" in _keys(tmp_path, "cache")
    assert not any("@" in k for k in _keys(tmp_path, "osoby") + _keys(tmp_path, "cache"))
    assert (await _call(s, "kataster_parcela", ONE.point))["data"][0]["cislo"] == "12/3"  # a point alone, as before


@pytest.mark.anyio
async def test_stored_owners_and_layers_of_the_parcels_do_not_mix(tmp_path):
    portal = Portal(A, B, PLAIN)
    for run in range(2):  # the second server starts over the same directory
        s = portal.server(tmp_path)
        for p in portal.parcels:
            out = (await _call(s, "kataster_vlastnici", {**REF, **p.point}))["data"]
            assert (out["parcela"]["vymera_m2"], out["lv"]) == (p.area, str(9000 + p.id))
            assert out["vlastnici"][0]["meno"].endswith(p.owner)
            zu = (await _call(s, "kataster_vrstvy", {**REF, **p.point, "vrstvy": ["zastavane_uzemie"]}))["data"]["vrstvy"]
            assert str(p.inside) in json.dumps(zu["zastavane_uzemie"]), (p, zu)
            target = layers.Target(**p.point, register="E", cislo="975", ku_kod=KU, vymera_m2=p.area,
                                   kluc=f"{KU}_975@{p.point['lat']:.7f},{p.point['lon']:.7f}.E")
            assert layers._built_up_cached(target, s.app_state.cache).items() <= zu["zastavane_uzemie"].items()
            assert layers._built_up_cached(replace(target, kluc=None), s.app_state.cache) is None
        assert portal.count("detail") == 3 and s.app_state.quota.used() == 3, run
        assert portal.count("identify") == 6, run  # owners and the layer, each once for a parcel
    keys = [k for k in _keys(tmp_path, "osoby") if "@" in k]
    assert sorted(keys) == sorted(f"{KU}_975@{p.point['lat']:.7f},{p.point['lon']:.7f}.E" for p in portal.parcels)
    assert all(k.split("_", 1)[0] == KU and k.rsplit(".", 1)[-1] == "E" for k in keys)


@pytest.mark.anyio
async def test_no_owners_when_the_portal_shows_another_parcel(tmp_path):
    class Moved(Portal):
        """The portal has another parcel 975 at the point than the WFS."""

        def __call__(self, req):
            keep = self.parcels
            if req.url.path.endswith("/identify"):
                self.parcels = tuple(replace(PLAIN, place=p.place + 0.4) if p is A else p for p in keep)
            try:
                return super().__call__(req)
            finally:
                self.parcels = keep

    portal = Moved(A, B)
    err = await _err(portal.server(tmp_path), "kataster_vlastnici", {**REF, **A.point})
    assert err["typ"] == "not_found" and "neither its area nor its extent" in err["sprava"] and portal.count("detail") == 0
    assert f"{A.area} m²" in " ".join(err["navod"]) and "Vyšný Kubín" in " ".join(err["navod"])
    out = await _call(portal.server(tmp_path), "kataster_vrstvy", {**REF, **A.point, "vrstvy": ["zastavane_uzemie"]})
    assert out["data"]["vrstvy"]["zastavane_uzemie"]["chyba"]["typ"] == "not_found"


def test_identify_is_strict_only_for_a_repeated_number():
    raw = {"results": [PLAIN.identify(), PLAIN.identify()]}
    assert eskn.parse_identify(raw, "E", "975", 1, None)["id"] == "4"  # as before: the full number is enough
    assert eskn.parse_identify(raw, "E", "975", 1, None, strict=True) == {"id": None, "uzemie": {}, "nesuhlasi": "975"}
    assert eskn.parse_identify(raw, "E", "975", PLAIN.area, None, strict=True)["id"] == "4"
    twice = {"results": [PLAIN.identify(), replace(PLAIN, id=9).identify()]}
    out = eskn.parse_identify(twice, "E", "975", PLAIN.area, None, strict=True)
    assert out["id"] is None and "2 parcels E 975" in eskn.not_shown("E", "975", out).message


@pytest.mark.anyio
async def test_group_tells_the_parcels_apart(tmp_path):
    s = Portal(A, B, NEXT, ONE).server(tmp_path)
    args = {"parcely": [{**REF, **B.point}, {**REF, **NEXT.point}, {"ku": KU, "cislo": "12/3"}, {**REF, **B.point}],
            "referencne": [{**REF, **A.point}], "susedia": True}
    out = (await _call(s, "kataster_skupina", args))["data"]
    b, n = (f"{KU} E 975 ({p.point['lat']:.7f}, {p.point['lon']:.7f})" for p in (B, NEXT))
    assert [r["parcela"] for r in out["parcely"]] == [b, n, f"{KU} E 12/3"]
    assert out["spolu_vymera_m2"] == B.area + NEXT.area + ONE.area and out["pocet_suvislych_celkov"] == 1
    assert out["parcely"][0]["opakovania"] == [{"poradie": 4}] or out["parcely"][0]["opakovania"][0]["poradie"] == 4
    assert [h["parcela"] for h in out["parcely"][0]["hranici_s"]] == [n]
    assert [h["parcela"] for h in out["parcely"][1]["hranici_s"]] == [b, f"{KU} E 12/3"]
    assert [x["vymera_m2"] for x in out["parcely"][0]["susedia"]] == [NEXT.area]  # a neighbour with the same number
    assert sorted(x["vymera_m2"] for x in out["parcely"][1]["susedia"]) == [ONE.area, B.area]
    of_one = out["parcely"][2]["susedia"]
    assert [(x["parcela"], x["vymera_m2"]) for x in of_one] == [(f"{KU} E 975", NEXT.area)]
    assert {r["najblizsia_referencna"]["parcela"] for r in out["parcely"]} == {f"{KU} E 975 ({A.point['lat']:.7f}, {A.point['lon']:.7f})"}


@pytest.mark.anyio
async def test_neighbours_with_the_same_number_are_told_apart(tmp_path):
    middle = Parcel("E", "7", 10, 100, 8)
    west, east = replace(A, place=9), replace(B, place=11)
    out = (await _call(Portal(west, middle, east).server(tmp_path), "kataster_skupina",
                       {"parcely": [{"ku": KU, "cislo": "7"}], "susedia": True}))["data"]
    names = {x["parcela"]: x["vymera_m2"] for x in out["parcely"][0]["susedia"]}
    assert names == {f"{KU} E 975 ({p.point['lat']:.7f}, {p.point['lon']:.7f})": p.area for p in (west, east)}


@pytest.mark.anyio
async def test_map_draws_the_chosen_parcel_and_its_namesake_as_a_neighbour(tmp_path):
    s = Portal(A, B, NEXT).server(tmp_path)
    out = (await _call(s, "kataster_mapa", {"parcely": [{**REF, **B.point}], "format": ["geojson", "dxf"], "dxf_susedia": True,
                                            "out_dir": str(tmp_path / "m")}))["data"]["subory"]
    with open(out["geojson"], encoding="utf-8") as f:
        assert [x["properties"]["vymera_m2"] for x in json.load(f)["features"]] == [B.area]
    with open(out["dxf"], encoding="ascii") as f:
        rows = f.read().split("\n")
    layers_of = [rows[i + 2:i + 8] for i, r in enumerate(rows) if r.strip() == "TEXT"]
    named = [("SUSEDIA_E" if any("SUSEDIA_E" in x for x in r) else "PARCELY") for r in layers_of]
    assert named == ["PARCELY", "SUSEDIA_E"]


@pytest.mark.anyio
async def test_road_neighbours_of_a_repeated_number(tmp_path):
    portal = Portal(B, NEXT, A)
    http = portal.server(tmp_path).app_state.http
    t = layers.Target(**B.point, geom=B.shape, vymera_m2=B.area, register="E", cislo="975", ku_kod=KU, kluc="x@1,2.E")
    out = await susedia.susedia(http, t)
    assert out["pocet_susedov"] == 1 and out["susedia_registra_e"] == 1  # NEXT, not the parcel itself
    assert out["poloha_zu_kod"] is None  # B and NEXT differ and the answer does not say which is which
    assert (await susedia.susedia(http, replace(t, kluc=None)))["pocet_susedov"] == 0  # the number alone decides, as before
    apart = Portal(B, A).server(tmp_path / "2").app_state.http
    assert (await susedia.susedia(apart, t))["pocet_susedov"] == 0  # the parcel is not its own neighbour


def test_envelope_rows_with_one_number():
    def rows(*use):
        out = [r for r in Portal_admin()]
        for i, (u, z) in enumerate(use):
            r = replace(FAR, id=i + 1, inside=z).identify()
            r["attributes"]["PLOT_UTILISATION_ID"] = u
            out.append(r)
        return susedia.parse_envelope({"results": out})

    ref = f"{KU}_975.C"
    assert rows(("22", "2"), ("22", "2")) == {ref: {"vyuzivanie": "22", "poloha_zu": "2"}}
    assert rows(("22", "2"), ("22", "1"), ("22", "1")) == {ref: {"vyuzivanie": "22", "poloha_zu": None}}
    assert rows(("22", "2"), ("-1", "2")) == {}  # a road may be among them: missing, not "no road"


def Portal_admin() -> list[dict]:
    from umely_portal import _IDENT

    return [r for r in _IDENT["results"] if "PARCELS" not in r["layerName"]]


def _lv(*rows, plomby=None) -> dict:
    return {"lv": "9001", "hlavicka": {"Katastrálne územie": f"{KU} Vyšný Kubín", "Údaje platné k": "01.12.2026"},
            "cast_a": [{"register": r, "cislo": c, "vymera_m2": m} for r, c, m in rows], "plomby": plomby or []}


@pytest.mark.parametrize(("rows", "repeated", "taken"), [
    ([("E", "975", 558)], True, 558),
    ([("E", "975", 297), ("E", "975", 558)], True, 558),
    ([("E", "975", 297)], True, None),  # the LV of another parcel with the number
    ([("E", "975", 558), ("E", "975", 558)], True, None),
    ([("C", "975", 558)], True, None),
    ([("E", "975", 297)], False, 297),  # one parcel has the number: the area may differ, as before
])
def test_report_takes_the_row_of_the_chosen_parcel(monkeypatch, rows, repeated, taken):
    monkeypatch.setattr(sprava.osoba, "imported", lambda app: [({"lv": _lv(*rows)}, 1.0)])
    parcel = {"ku_kod": KU, "register": "E", "cislo": "975", "vymera_m2": 558} | ({"pocet_s_rovnakym_cislom": 2} if repeated else {})
    assert [row["vymera_m2"] for _, row, _ in sprava._imports_of(None, parcel)] == ([taken] if taken else [])


def test_report_does_not_ascribe_a_seal_to_the_chosen_parcel():
    seal = {"stav": "read", "konanie": "V-1/2026", "tyka_sa": {"druh": "parcela", "register": "E", "cislo": "975"}}
    parcel = {"ku_kod": KU, "register": "E", "cislo": "975", "vymera_m2": 558}
    lv = _lv(("E", "975", 558), plomby=[seal])
    text = sprava.seals(parcel, [(lv, lv["cast_a"][0], 1.0)], None)[0]["text"]
    assert "(táto parcela)" in text
    text = sprava.seals({**parcel, "pocet_s_rovnakym_cislom": 2}, [(lv, lv["cast_a"][0], 1.0)], None)[0]["text"]
    assert "(parcela s týmto číslom, môže byť iná)" in text and "táto parcela" not in text
    assert "nedá odlíšiť" in sprava.seals({**parcel, "pocet_s_rovnakym_cislom": 2}, [], None)[0]["text"]
    assert "nedá odlíšiť" not in sprava.seals(parcel, [], None)[0]["text"]


@pytest.mark.anyio
async def test_report_is_about_the_chosen_parcel(tmp_path):
    portal = Portal(A, B, others=503)
    out = (await _call(portal.server(tmp_path), "kataster_sprava", {**REF, **B.point, "vlastnici": True, "format": "markdown"}))["data"]
    assert "297" in out["text"] and "558" not in out["text"]
    assert "Fiktívny Vlastník C" in out["text"] and "Fiktívny Vlastník B" not in out["text"]


@pytest.mark.anyio
async def test_csv_list_names_the_reason(tmp_path):
    (tmp_path / "z.csv").write_text(f"{KU};975;E\n{KU};12/3;E\n", encoding="utf-8")
    out = await _call(Portal(A, B, ONE).server(tmp_path), "kataster_oblast", {"csv_subor": str(tmp_path / "z.csv")})
    assert [w for w in out["varovania"] if "2 parcels of register E" in w and "kataster_parcela" in w]
    assert oblast.read_csv_list(tmp_path / "z.csv") == [(KU, "975", "E"), (KU, "12/3", "E")]


@pytest.mark.anyio
async def test_every_tool_that_takes_one_parcel_takes_the_point(tmp_path):
    tools = {t.name: json.dumps(t.input_schema) for t in await Portal().server(tmp_path).list_tools()}
    for name in ("kataster_parcela", "kataster_vlastnici", "kataster_vrstvy", "kataster_sprava", "kataster_mapa", "kataster_skupina"):
        assert '"lat"' in tools[name] and '"lon"' in tools[name], name
