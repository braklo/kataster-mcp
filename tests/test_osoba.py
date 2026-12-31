"""Search by person done by the user: guides, folder import, overview from imports; portal block and guides
on kataster_vlastnici (offline, fake people from the anonymized fixtures)."""

import copy
import json
import shutil

import httpx
import pytest

from kataster_mcp import navod
from kataster_mcp.lv import IMPORT, LV_VER, parse_page
from kataster_mcp.parsers.nahlad import parse_nahlad
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server

from test_core import FIX, FakeTime, _call, _mock_http, unread_building

OTHER = "VYMYSLENÁ"  # the co-owner on LV 1926: never listed by name in an overview of someone else


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _offline(tmp_path):
    def handler(req):
        raise AssertionError(f"no network expected: {req.url}")
    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity", http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


async def _err(s, name, args):
    with pytest.raises(Exception) as e:
        await _call(s, name, args)
    text = str(e.value)
    return json.loads(text[text.index("{"):])["chyba"]


@pytest.mark.anyio
async def test_navod_natural_and_legal_person(tmp_path):
    s = _offline(tmp_path)
    fo = (await _call(s, "kataster_osoba_navod", {"ku": "Vyšný Kubín", "priezvisko": "Vlastník", "meno": "Fiktívny"}))["data"]
    text = " ".join(fo["navod"])
    assert navod.SEARCH_URL in text and "Fyzické osoby" in text and "871541" in text and "Fiktívny" in text
    assert "kataster_lv_import" in text and "Webová stránka, kompletná" in text
    po = (await _call(s, "kataster_osoba_navod", {"ku": "871541", "typ": "pravnicka", "ico": "12345678"}))["data"]
    assert "Právnické osoby" in " ".join(po["navod"]) and "IČO 12345678" in " ".join(po["navod"])


@pytest.mark.anyio
async def test_import_folder_merges_and_reports(tmp_path):
    d = tmp_path / "lv"
    d.mkdir()
    shutil.copy(FIX / "lv_nahlad_anon.html", d / "nahlad.html")
    shutil.copy(FIX / "lv_vypis_anon.html", d / "vypis.html")
    (d / "ine.html").write_text("<html><body>nič</body></html>", encoding="utf-8")
    (d / "nahlad_files").mkdir()  # what 'web page, complete' adds: not descended into
    (d / "nahlad_files" / "x.html").write_text("<html></html>", encoding="utf-8")
    s = _offline(tmp_path)
    out = await _call(s, "kataster_lv_import", {"path": str(d)})
    data = out["data"]
    assert data["pocet_lv"] == 1 and data["pocet_suborov"] == 3
    lv = data["lv"][0]
    assert lv["ku_kod"] == "871541" and lv["lv"] == "1926" and len(lv["subory"]) == 2
    assert lv["zdroj_typ"] == "vypis_lv_html"  # the same data date: the extract wins over the preview
    assert any("ine.html" in w for w in out["varovania"])
    rows = s.app_state.osoby.db.execute("SELECT kluc FROM cache WHERE zdroj=?", (IMPORT,)).fetchall()
    assert rows == [("871541|1926",)]  # the preview header has only the name; it is keyed by code too
    err = await _err(s, "kataster_lv_import", {"paths": [str(d / "ine.html"), str(d / "nahlad_files" / "x.html")]})
    assert err["typ"] == "invalid_input"


@pytest.mark.anyio
async def test_single_file_import_unchanged(tmp_path):
    s = _offline(tmp_path)
    out = (await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_nahlad_anon.html")}))["data"]
    assert out["zdroj_typ"] == "nahlad_lv" and len(out["cast_a"]) == 26


def _put_lv(s, ku_lv, data):
    s.app_state.osoby.put(IMPORT, LV_VER, ku_lv, {"zdroj": "test", "subory": ["test"], "lv": data})


@pytest.mark.anyio
async def test_overview_shares_namesakes_and_privacy(tmp_path):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_vypis_anon.html")})
    out = await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "vlastník"})
    data = out["data"]
    assert len(data["osoby"]) == 1
    p = data["osoby"][0]
    e = p["lv"][0]
    assert p["datum_narodenia"] == "01.01.1900" and e["lv"] == "1926" and e["podiel"] == "1/2"
    assert len(e["parcely"]) == 26 and e["ostatni_spoluvlastnici"] == 1
    assert e["vymera_podielom_m2"] == pytest.approx(e["vymera_lv_m2"] / 2, abs=0.1)
    assert OTHER not in json.dumps(data, ensure_ascii=False)
    assert any("súpis" in w for w in out["varovania"]) and data["importy"]["platne_do"]

    # a namesake on another LV (fake), then one without a date of birth
    base = s.app_state.osoby.get(IMPORT, LV_VER, "871541|1926", None)[0]["lv"]
    twin = copy.deepcopy(base)
    twin["lv"] = "2000"
    twin["cast_b"]["vlastnici"] = [{**base["cast_b"]["vlastnici"][0], "datum_narodenia": "05.05.1950", "podiel": "1/1"}]
    _put_lv(s, "871541|2000", twin)
    nodate = copy.deepcopy(twin)
    nodate["lv"] = "2001"
    nodate["cast_b"]["vlastnici"][0]["datum_narodenia"] = None
    _put_lv(s, "871541|2001", nodate)

    out = await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "Vlastník"})
    assert len(out["data"]["osoby"]) == 3 and any("namesakes" in w for w in out["varovania"])
    out = (await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "Vlastník",
                                                     "datum_narodenia": "5.5.1950"}))["data"]
    assert [x["lv"] for x in out["osoby"][0]["lv"]] == ["2000"] and len(out["osoby"]) == 1
    assert [x["lv"] for x in out["nejednoznacne"]] == ["2001"]
    other_ku = (await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "Vlastník", "ku": "812315"}))["data"]
    assert other_ku["osoby"] == [] and other_ku["importy"]["pocet_lv"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("old, new", [(">507<", ">507a<"), ("Počet parciel: 26", "Počet parciel: 27")],
                         ids=["unread row", "stated number"])
async def test_overview_warns_about_lvs_with_incomplete_parcels(tmp_path, old, new):
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    assert page.count("1926") and page.count("FIKTÍVNY Vlastník") == 1
    s = _offline(tmp_path)
    args = {"priezvisko": "Vlastník", "meno": "Fiktívny"}

    def about(out: dict) -> list[str]:
        return [w for w in out["varovania"] if "may not be complete" in w]

    await _call(s, "kataster_lv_import", {"html": page})
    assert about(await _call(s, "kataster_osoba_prehlad", args)) == []
    # an incomplete LV of somebody else says nothing about this person
    other = page.replace("1926", "1927").replace(old, new, 1)
    await _call(s, "kataster_lv_import", {"html": other.replace("FIKTÍVNY Vlastník", "SKÚŠOBNÝ Iný")})
    assert about(await _call(s, "kataster_osoba_prehlad", args)) == []
    await _call(s, "kataster_lv_import", {"html": other.replace("1927", "1928")})
    out = await _call(s, "kataster_osoba_prehlad", args)
    assert out["data"]["osoby"][0]["pocet_lv"] == 2
    [warning] = about(out)
    assert warning.startswith("LV 1928 (k.ú. 871541): ")


@pytest.mark.anyio
async def test_overview_legal_person_by_ico(tmp_path):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_vypis_anon.html")})
    base = s.app_state.osoby.get(IMPORT, LV_VER, "871541|1926", None)[0]["lv"]
    firm = copy.deepcopy(base)
    firm["lv"] = "3000"
    firm["cast_b"]["vlastnici"] = [{"poradie": 1, "meno": "Skúšobná firma s.r.o.", "ico": "12 345 678",
                                    "datum_narodenia": None, "adresa": "Nikde", "podiel": "1/1"}]
    _put_lv(s, "871541|3000", firm)
    out = (await _call(s, "kataster_osoba_prehlad", {"ico": "12345678"}))["data"]
    assert len(out["osoby"]) == 1 and out["osoby"][0]["lv"][0]["lv"] == "3000"


@pytest.mark.anyio
@pytest.mark.parametrize("ico", ["abc", "123", "12345678x", "１２３４５６７８"])
async def test_invalid_ico_is_rejected(tmp_path, ico):
    # "abc" used to lose all its characters to \D and match every owner without an IČO
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_vypis_anon.html")})
    for tool, args in (("kataster_osoba_prehlad", {"ico": ico, "nazov": "Test"}),
                       ("kataster_osoba_navod", {"ku": "871541", "typ": "pravnicka", "ico": ico})):
        assert (await _err(s, tool, args))["typ"] == "invalid_input"


@pytest.mark.anyio
@pytest.mark.parametrize("ico", ["", "   "])
async def test_blank_ico_means_no_ico(tmp_path, ico):
    s = _offline(tmp_path)
    assert (await _err(s, "kataster_osoba_prehlad", {"ico": ico, "priezvisko": "Vlastník"}))["typ"] == "invalid_input"
    out = await _call(s, "kataster_osoba_prehlad", {"ico": ico, "nazov": "Test"})
    assert out["data"] is not None


@pytest.mark.anyio
async def test_overview_needs_a_name(tmp_path):
    s = _offline(tmp_path)
    assert (await _err(s, "kataster_osoba_prehlad", {"priezvisko": "Vlastník"}))["typ"] == "invalid_input"


@pytest.mark.anyio
async def test_lv_has_guide(tmp_path):
    s = _offline(tmp_path)
    out = (await _call(s, "kataster_lv", {"ku": "871541", "lv": "1926"}))["data"]
    text = " ".join(out["navod"])
    assert out["url"] in text and "slovensko.sk" in text and "Náhľad LV" in text and "Nie som robot" in text


def _portal(tmp_path, detail_page, calls):
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
    ident = json.loads((FIX / "eskn_identify_e503.json").read_text(encoding="utf-8"))

    def handler(req):
        calls.append(str(req.url.path))
        if req.url.host == "inspirews.skgeodesy.sk":
            ok = "cp_uo" in req.url.path and "_503.E" in req.url.params.get("CQL_FILTER", "")
            return httpx.Response(200, json=e503 if ok else {"type": "FeatureCollection", "features": []})
        if req.url.path.endswith("/identify"):
            return httpx.Response(200, json=ident)
        return httpx.Response(200, text=detail_page, headers={"content-type": "text/html"})

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity", http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


@pytest.mark.anyio
async def test_block_gives_guide_and_24h_pause(tmp_path):
    calls = []
    s = _portal(tmp_path, "<html>Request Rejected</html>", calls)
    err = await _err(s, "kataster_vlastnici", {"ku": "871541", "cislo": "E 503"})
    assert err["typ"] == "blocked" and navod.SEARCH_URL in " ".join(err["navod"]) and "registra E" in " ".join(err["navod"])
    n, used = len(calls), s.app_state.quota.used()
    err = await _err(s, "kataster_vlastnici", {"ku": "871541", "cislo": "E 503"})
    assert err["typ"] == "blocked" and "skusi_znova" in err["detail"] and err["navod"]
    assert all("skgeodesy.sk/eskn" not in c for c in calls[n:]) and s.app_state.quota.used() == used
    # the block survives a restart (kept in cache.sqlite), other hosts are not blocked
    s2 = _portal(tmp_path, "<html>ok</html>", calls)
    assert s2.app_state.http.blocked_until() is not None
    assert s2.app_state.http.blocked_until("inspirews.skgeodesy.sk") is None


@pytest.mark.anyio
async def test_quota_gives_guide_and_reset_time(tmp_path):
    calls = []
    s = _portal(tmp_path, (FIX / "eskn_detail_e_anon.html").read_text(encoding="utf-8"), calls)
    for i in range(PUBLIC_POLICY.owners_daily_hard):
        s.app_state.quota.record(f"x{i}")
    err = await _err(s, "kataster_vlastnici", {"ku": "871541", "cislo": "E 503"})
    assert err["typ"] == "limit_reached" and err["navod"] and "T00:00:00" in err["detail"]["kvota_obnovena"]


@pytest.mark.anyio
async def test_buildings_from_preview_import_and_overview(tmp_path):
    d = tmp_path / "lv"
    d.mkdir()
    shutil.copy(FIX / "lv_nahlad_anon.html", d / "parcely.html")
    shutil.copy(FIX / "lv_nahlad_stavba_anon.html", d / "dom.html")
    s = _offline(tmp_path)
    one = (await _call(s, "kataster_lv_import", {"path": str(d / "dom.html")}))["data"]
    assert one["cast_a"] == [] and len(one["stavby"]) == 1
    b = one["stavby"][0]
    assert b["supisne_cislo"].isdigit() and b["druh_stavby"] == "Rodinný dom"  # code 10 translated by the legend
    assert b["umiestnenie_stavby"].startswith("Stavba postavená") and b["lv_pozemku"].isdigit()
    assert b["parcela"] in b["pravny_vztah_k_pozemku"]
    summary = (await _call(s, "kataster_lv_import", {"path": str(d)}))["data"]["lv"]
    assert sorted((x["parcely"], x["stavby"]) for x in summary) == [(0, 1), (26, 0)]
    p = (await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "Vlastník"}))["data"]["osoby"][0]
    assert p["pocet_lv"] == 2 and p["pocet_stavieb"] == 1 and p["pocet_parciel"] == 26
    house = next(e for e in p["lv"] if e["stavby"])
    assert house["parcely"] == [] and house["vymera_lv_m2"] is None and house["vymera_podielom_m2"] is None
    assert house["stavby"][0]["lv_pozemku"] == b["lv_pozemku"]
    assert house["bsm"] and house["podiel"] == "1/1" and house["ostatni_spoluvlastnici"] == 1  # spouses, both listed
    assert OTHER not in json.dumps(p, ensure_ascii=False)


@pytest.mark.anyio
async def test_unread_building_is_reported_by_import_and_overview(tmp_path):
    s = _offline(tmp_path)
    page = (FIX / "lv_nahlad_stavba_anon.html").read_text(encoding="utf-8")
    b = (await _call(s, "kataster_lv_import", {"html": page}))["data"]["stavby"][0]
    args = {"priezvisko": "Fiktívny", "meno": "Vlastník"}
    assert not any("buildings" in w for w in (await _call(s, "kataster_osoba_prehlad", args))["varovania"])
    s = _offline(tmp_path / "2")
    out = await _call(s, "kataster_lv_import", {"html": unread_building(page, b["parcela"])})
    assert out["data"]["uplnost"]["stavby_neprecitane_riadky"] == 1 and len(out["data"]["stavby"]) == 1
    assert any("1 row(s) of the buildings table were not read" in w for w in out["varovania"])
    seen = await _call(s, "kataster_osoba_prehlad", args)
    [warning] = [w for w in seen["varovania"] if "buildings" in w]
    assert warning.startswith(f"LV {out['data']['lv']} (k.ú. ") and "parcels" not in warning


@pytest.mark.anyio
async def test_overview_warns_when_the_whole_buildings_table_was_not_read(tmp_path):
    page = (FIX / "lv_vypis_byty_anon.html").read_text(encoding="utf-8")
    at = page.index(">1183</td>")  # the only building; without one cell the row no longer fits the header
    cell = '<td style=" text-align: right;" class="black10Bold"></td>'
    broken = page[:at] + page[at:].replace(cell, "", 1)
    assert broken != page
    for n, (html, warned) in enumerate(((page, False), (broken, True))):
        s = _offline(tmp_path / str(n))
        data = (await _call(s, "kataster_lv_import", {"html": html}))["data"]
        assert bool(data.get("stavby_neprecitane")) is warned and data["uplnost"]["stavby_neprecitane_riadky"] == 0
        out = await _call(s, "kataster_osoba_prehlad", {"nazov": data["cast_b"]["vlastnici"][0]["meno"]})
        assert out["data"]["osoby"]
        found = [w for w in out["varovania"] if "buildings were not read" in w]
        assert [w.startswith("LV 4127 (k.ú. 812331): ") for w in found] == ([True] if warned else [])


HEAD = ">Súpisné číslo</td>"


def _emptied(page: str) -> str:
    """The buildings table of a preview with its column headings only."""
    start = page.index("<tbody>", page.index('id="table_stavby"')) + len("<tbody>")
    return page[:start] + page[page.index("</tbody>", start):]


@pytest.mark.anyio
@pytest.mark.parametrize("change, unread, rows", [
    (lambda page: page, False, 0),
    (_emptied, False, 0),  # headings without a building: nothing was left unread
    (lambda page: page.replace(HEAD, ">Číslo stavby</td>", 1), True, 0),  # headings this parser does not know
    (lambda page: page.replace(HEAD, HEAD + "<td>Nový stĺpec</td>", 1), True, 0),  # rows do not fit the headings
    (lambda page: page.replace(parse_nahlad(page)["stavby"][0]["parcela"], "1/1, 1/2"), True, 1),  # an odd parcel
], ids=["whole", "empty", "headings", "columns", "odd parcel"])
async def test_preview_says_when_no_building_was_read(tmp_path, change, unread, rows):
    page = (FIX / "lv_nahlad_stavba_anon.html").read_text(encoding="utf-8")
    s = _offline(tmp_path)
    out = await _call(s, "kataster_lv_import", {"html": change(page)})
    data = out["data"]
    assert bool(data.get("stavby_neprecitane")) is unread and data["uplnost"]["stavby_neprecitane_riadky"] == rows
    assert len(data["stavby"]) == (change(page) == page)
    said = [w for w in out["varovania"] if "lists buildings" in w]
    assert [("the preview lists" in w, "Náhľad LV" in w) for w in said] == ([(True, False)] if unread else [])
    seen = await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Fiktívny", "meno": "Vlastník"})
    assert seen["data"]["osoby"]
    assert sum("buildings were not read" in w for w in seen["varovania"]) == unread


def _no_table(page: str) -> str:
    """A preview whose buildings are no longer a table: only the number in the heading is left of them."""
    start = page.index("<table", page.index("Počet stavieb"))
    return page[:start] + page[page.index("</table>", start) + len("</table>"):]


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["lv_nahlad_stavba_anon.html", "lv_vypis_byty_anon.html"])
@pytest.mark.parametrize("told, odd, imported, seen", [
    ("Počet stavieb: 1", False, [], []),
    ("Počet stavieb: 3", False, ["states"], ["another number"]),
    ("Počet stavieb: 2", True, ["rows"], ["not read"]),  # the unread row explains the difference
    ("Počet stavieb: 5", True, ["rows", "states"], ["not read"]),
    ("Počet stavieb: ?", False, [], []),
    ("", False, [], []),
])
async def test_other_number_of_buildings_asks_for_a_check(tmp_path, name, told, odd, imported, seen):
    page = (FIX / name).read_text(encoding="utf-8")
    first = parse_page(page.encode())
    if odd:
        page = unread_building(page, first["stavby"][0]["parcela"])
    assert page.count("Počet stavieb: 1") == 1
    s = _offline(tmp_path)
    out = await _call(s, "kataster_lv_import", {"html": page.replace("Počet stavieb: 1", told)})
    texts = {"rows": "row(s) of the buildings table were not read", "states": f"states {told[-1:]} building(s), 1 read; compare",
             "table": "that could not be read"}
    assert [k for k, t in texts.items() if any(t in w for w in out["varovania"])] == imported
    who = {"nazov": first["cast_b"]["vlastnici"][0]["meno"]}
    found = (await _call(s, "kataster_osoba_prehlad", who))
    assert found["data"]["osoby"]
    notes = [w for w in found["varovania"] if "buildings" in w]
    assert len(notes) == len(seen) and all(t in w for t, w in zip(seen, notes))


@pytest.mark.anyio
@pytest.mark.parametrize("change, said", [
    (_no_table, "states 1 building(s), 0 read"),  # nothing else tells that the LV has a building
    (lambda page: page.replace(HEAD, ">Číslo stavby</td>", 1), "could not be read"),  # said once, not by number too
])
async def test_no_building_read_is_reported_once(tmp_path, change, said):
    page = change((FIX / "lv_nahlad_stavba_anon.html").read_text(encoding="utf-8"))
    out = await _call(_offline(tmp_path), "kataster_lv_import", {"html": page})
    [warning] = [w for w in out["varovania"] if "building" in w]
    assert said in warning and out["data"]["stavby"] == []


@pytest.mark.parametrize("name, buildings", [
    ("lv_nahlad_anon.html", 0), ("lv_nahlad_byty_anon.html", 1), ("lv_nahlad_stavba_anon.html", 1)])
def test_preview_as_saved_has_no_unread_buildings(name, buildings):
    page = (FIX / name).read_text(encoding="utf-8")
    assert ('id="table_stavby"' in page) is bool(buildings)  # an LV without buildings has no such section
    data = parse_nahlad(page)
    assert len(data["stavby"]) == buildings and "stavby_neprecitane" not in data


def test_buildings_in_extract_rows():
    """The buildings table of an extract (format not seen on a real extract yet): shape as in the preview."""
    from kataster_mcp.parsers.lv import parse_rows

    base = [["VÝPIS Z LISTU VLASTNÍCTVA č. 7"], ["Katastrálne územie", ":", "871541 Vyšný Kubín"], ["ČASŤ A"]]
    rows = base + [
        ["Parcely registra \"C\""], ["Parcelné číslo", "Výmera v m²", "Druh pozemku"], ["12/3", "100", "16"],
        ["Stavby"], ["Súpisné číslo", "Na pozemku parcelné číslo", "Druh stavby", "Popis stavby"],
        ["45", "12/3", "10", "Rodinný dom"],
        ["", "Právny vzťah k pozemku parcelné číslo 12/3 pod stavbou s.č. 45 je evidovaný na liste vlastníctva č. 1 234."],
        ["Legenda"], ["Druh stavby"], ["10", "Rodinný dom"], ["ČASŤ B"], ["ČASŤ C"],
    ]
    out = parse_rows(rows)
    assert [p["cislo"] for p in out["cast_a"]] == ["12/3"]  # the building row is not taken for a parcel
    assert out["stavby"] == [{"supisne_cislo": "45", "parcela": "12/3", "druh_stavby": "Rodinný dom",
                              "popis_stavby": "Rodinný dom", "lv_pozemku": "1234",
                              "pravny_vztah_k_pozemku": rows[-6][1]}]
    odd = parse_rows(base + [["Stavby"], ["Súpisné č.", "na parc. č."], ["45 12/3"], ["ČASŤ B"]])
    assert odd["stavby"] == [] and odd["stavby_neprecitane"]


@pytest.mark.anyio
async def test_person_guide_says_municipality_is_not_ku(tmp_path):
    s = create_server(PUBLIC_POLICY, data_dir=tmp_path, limits_dir=tmp_path / "limity")
    town = (await _call(s, "kataster_osoba_navod", {"ku": "812315", "priezvisko": "Vlastník"}))["data"]  # Dolný Kubín
    others = {o["kod"] for o in town["ine_ku_obce"]}
    assert "812331" in others and "812315" not in others  # Veľký Bysterec is part of the town
    step = next(x for x in town["navod"] if x.startswith("Obec nie je to isté"))
    assert "Veľký Bysterec (812331)" in step and "susednej obce" in step
    village = (await _call(s, "kataster_osoba_navod", {"ku": "871541", "priezvisko": "Vlastník"}))["data"]
    assert village["ine_ku_obce"] == [] and any("susednej obce" in x for x in village["navod"])


def test_building_code_cell_with_tooltip_is_not_glued():
    # the live LV preview carries a tooltip in the code cell ("9", "Druh stavby", "9 Bytový dom"); seen 2026-11
    from kataster_mcp.parsers import nahlad
    from kataster_mcp.parsers.lv import _coded_cell

    page = (FIX / "lv_nahlad_stavba_anon.html").read_text(encoding="utf8")
    cell = '<span id="j_idt307:0:stavby-druhStavby">10</span></strong>'
    assert cell in page
    plain = nahlad.parse_nahlad(page)["stavby"][0]
    tooltip = nahlad.parse_nahlad(page.replace(
        cell, cell + '<div class="ui-tooltip"><strong>Druh stavby</strong><br/>10 Rodinný dom</div>'))["stavby"][0]
    assert plain["druh_stavby"] == tooltip["druh_stavby"] == "Rodinný dom"
    assert plain["umiestnenie_stavby"] == "Stavba postavená na zemskom povrchu"
    assert _coded_cell("9\nDruh stavby\n9 Bytový dom") == "Bytový dom"
    assert _coded_cell("1\nUmiestnenie stavby\n1 Stavba postavená na zemskom povrchu") == \
        "Stavba postavená na zemskom povrchu"
    assert _coded_cell("10") == "10" and _coded_cell("10\nDruh stavby") == "10"
