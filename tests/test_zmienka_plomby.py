"""The word plomba (seal) anywhere on an LV preview or a parcel detail page, and "Iné údaje" on a preview: the server
does not evaluate them, it only says that they are there. Synthetic additions to the anonymized samples."""

import json

import pytest

import test_sprava
from kataster_mcp import lv, owners, sprava
from kataster_mcp.cache import parser_version
from kataster_mcp.parsers.lv import page_mentions_seal, shown_text
from kataster_mcp.parsers.nahlad import parse_nahlad
from kataster_mcp.sources import eskn, eskn_building
from test_core import _call
from test_owners import DETAIL, server
from test_plomba import DATE, E503, FIX, HTML, OLDER, PREVIEW, SEAL, _at, _import, _offline, _sealed, _stored
from test_poradie_importu import NEWER, _part, _tools
from test_starsi_vypis import _called

SECRET = "Plomba vyznačená na základe V-77/2000 FIKTOVÁ"
PREVIEWS = sorted(FIX.glob("lv_nahlad*.html"))
DETAILS = sorted(FIX.glob("eskn_detail_[ce]*.html"))
PLACES = {  # where the word can stand on a page: marker in the sample -> marker with the addition
    "above everything": ("<main>", f"<main><div>{SECRET}</div>"),
    "below everything": ("</body>", f"<p>{SECRET}</p></body>"),
    "tip of an icon": ("<main>", f'<main><i class="x" title="{SECRET}"></i>'),
    "alt of a picture": ("<main>", f"<main><img src='a.png' alt='{SECRET}'>"),
    "capitals": ("<main>", f"<main><b>{SECRET.upper()}</b>"),
    "another form": ("<main>", "<main><b>Na parcele sú vyznačené plomby</b>"),
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _with(page: str, place: str) -> str:
    old, new = PLACES[place]
    assert page.count(old) == 1
    return page.replace(old, new)


def _renamed(page: str, name: str) -> str:
    """The first owner of the sample gets another name."""
    owners = parse_nahlad(page)["cast_b"]["vlastnici"] if page is PREVIEW else eskn.parse_detail(page)["vlastnici"]
    assert owners[0]["meno"] in page
    return page.replace(owners[0]["meno"], name)


# --- positive control: the samples do not have it

@pytest.mark.parametrize("path", PREVIEWS, ids=lambda p: p.stem)
def test_samples_of_the_preview_stay_unknown(path):
    data = parse_nahlad(path.read_text(encoding="utf-8"))
    assert data["plomby_stav"] == "unknown" and data["plomby"] is None and "ine_udaje_neprecitane" not in data
    assert "Titul nadobudnutia" in shown_text(path.read_text(encoding="utf-8"))  # the text of the page is really searched


@pytest.mark.parametrize("path", DETAILS, ids=lambda p: p.stem)
def test_samples_of_the_detail_say_nothing(path):
    page = path.read_text(encoding="utf-8")
    assert "plomby_stav" not in eskn.parse_detail(page) and "Informácie o parcele" in shown_text(page)


# --- the word on the page

@pytest.mark.parametrize("place", PLACES)
def test_word_anywhere_on_the_page(place):
    data, plain = parse_nahlad(_with(PREVIEW, place)), parse_nahlad(PREVIEW)
    assert (data.pop("plomby_stav"), plain.pop("plomby_stav")) == ("mentioned", "unknown")
    assert "was not evaluated" in data.pop("plomby_poznamka") and plain.pop("plomby_poznamka")
    assert data == plain  # nothing else changes and the text is nowhere
    detail, plain = eskn.parse_detail(_with(DETAIL, place)), eskn.parse_detail(DETAIL)
    assert detail == plain | {"plomby_stav": "mentioned"}


@pytest.mark.parametrize("extra", [
    "<script>var a = 'Plomba';</script>", "<style>.a:after{content:'Plomba'}</style>", "<!-- Plomba -->",
    '<div class="plomba"></div>', "<b>Neoplombované</b>"])
def test_what_the_reader_of_the_page_does_not_see(extra):
    page = PREVIEW.replace("<main>", "<main>" + extra)
    assert parse_nahlad(page)["plomby_stav"] == "unknown"
    assert "plomby_stav" not in eskn.parse_detail(DETAIL.replace("<main>", "<main>" + extra))


def test_description_of_the_service_is_the_same_for_every_parcel():
    about = "<h3>Popis služby</h3><p>Plomba je označenie prebiehajúceho konania.</p>"
    assert "plomby_stav" not in eskn.parse_detail(DETAIL.replace("</body>", about + "</body>"))
    page = DETAIL.replace("</body>", f"<h3>Iné</h3><p>{SECRET}</p>{about}</body>")
    assert eskn.parse_detail(page)["plomby_stav"] == "mentioned"


# --- a person whose name has the word

@pytest.mark.parametrize("name, said", [
    ("Plomba Fiktívny", False), ("FIKTÍVNA PLOMBOVÁ r. Vymyslená", False), ("Fiktívny r. Plomba", False),
    ("Plomba", True),                           # cannot be told from a seal: rather a false alarm than silence
    ("Plomba na liste vlastníctva", True), ("Plomba vyznačená", True), ("Plomba V-1/2000", True)])
def test_name_of_an_owner(name, said):
    data = parse_nahlad(_renamed(PREVIEW, name))
    assert any(o["meno"] == name for o in data["cast_b"]["vlastnici"])
    assert (data["plomby_stav"] == "mentioned") == said
    assert ("plomby_stav" in eskn.parse_detail(_renamed(DETAIL, name))) == said


def test_name_does_not_hide_a_seal_beside_it():
    page = _with(_renamed(PREVIEW, "Plomba Fiktívny"), "below everything")
    assert parse_nahlad(page)["plomby_stav"] == "mentioned"
    assert eskn.parse_detail(_with(_renamed(DETAIL, "Plomba Fiktívny"), "above everything"))["plomby_stav"] == "mentioned"


def test_name_split_by_the_page_and_a_street():
    owner = [{"meno": "Plomba  Fiktívny"}]
    assert not page_mentions_seal("<p>Plomba&nbsp;Fiktívny</p>\n<p>Plomba\nFiktívny</p>", owner)
    assert page_mentions_seal("<p>Plomba Fiktívny, Plombová 5</p>", owner)  # known limit: a street is a false alarm
    assert page_mentions_seal("<p>Plomba</p>", [{"meno": None}, {}])


# --- "Iné údaje"

@pytest.mark.parametrize("text, said", [
    ("Iné údaje: FIKTOVÝ TEXT", True), ("INÉ ÚDAJE", True), ("Iné&nbsp;údaje", True), ("Jediné údaje", False),
    ("Iné", False)])
@pytest.mark.anyio
async def test_other_data_on_the_preview(tmp_path, text, said):
    s = _offline(tmp_path)
    out = await _import(s, PREVIEW.replace("</body>", f"<p>{text}</p></body>"))
    warned = [w for w in out["varovania"] if "'Iné údaje'" in w]
    assert out["data"].get("ine_udaje_neprecitane", False) == said == bool(warned)
    assert out["data"]["plomby_stav"] == "unknown"
    if said:
        assert warned == ["LV 1926: the page of the LV preview has 'Iné údaje' (other data), which the server does not read "
                          "from a preview; check the page itself or import the extract (výpis z LV)."]
    assert "FIKTOVÝ TEXT" not in json.dumps([out, _stored(s)], ensure_ascii=False)


@pytest.mark.anyio
async def test_extract_is_not_warned_about(tmp_path):
    """The extract is read for both, so the warnings of the preview do not belong to it."""
    out = await _import(_offline(tmp_path), _sealed(SEAL, "Iné údaje: Bez zápisu."))
    assert out["data"]["plomby_stav"] == "found" and "ine_udaje_neprecitane" not in out["data"]
    assert not [w for w in out["varovania"] if "did not evaluate" in w or "from a preview" in w]


# --- the tools that read the state of the seals

MENTION = "the page of the LV preview mentions a seal (plomba), which the server did not evaluate; check the page itself or import"
MARKED = _with(PREVIEW, "above everything")


def _items(s, detail: dict | None = None, lv_no: str | None = None) -> list[dict]:
    parcel = {**E503, "cislo": "507"}
    return sprava.seals(parcel, sprava._imports_of(s.app_state, parcel), lv_no, detail)


@pytest.mark.anyio
async def test_mention_on_the_preview_in_all_tools(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, MARKED)
    assert out["data"]["plomby_stav"] == "mentioned" and _stored(s)["plomby_stav"] == "mentioned"
    overview = await _call(s, "kataster_osoba_prehlad", {"priezvisko": "Vlastník", "meno": "Fiktívny"})
    annex = await _call(s, "kataster_kontrola_prilohy", {"ku": "871541", "lv": "1926", "riadky": [
        {"cislo": "507", "register": "E", "vymera_m2": 4720}]})
    for name, result in (("LV 1926", out), ("LV 1926 (k.ú. 871541)", overview), ("LV 1926", annex)):
        [said] = [w for w in result["varovania"] if "did not evaluate" in w]
        assert said.startswith(f"{name}: {MENTION}")
    assert "LV 1926: whether a proceeding is pending (seal, plomba) could not be verified." in annex["varovania"]
    [item] = _items(s)
    assert (item["stav"], item["stav_kod"]) == ("nezistené", "mentioned") and item["navod"]
    assert item["text"] == ("Importovaný náhľad LV 1926 spomína plombu, server ju nevyhodnotil. Pozri ju tam alebo importuj "
                            "nový výpis LV.") and item["zdroj"].startswith("náhľad LV 1926, import ")
    assert "V-77" not in json.dumps([out, overview, annex, item, _stored(s)], ensure_ascii=False)
    assert "FIKTOVÁ" not in json.dumps([out, overview, annex, item, _stored(s)], ensure_ascii=False)


@pytest.mark.anyio
async def test_mention_beside_the_notes_about_other_extracts(tmp_path):
    s = _offline(tmp_path)
    await _import(s, _sealed(SEAL), _at(MARKED, NEWER))
    assert _stored(s)[OLDER]["plomby"]
    [item] = _items(s)
    assert item["stav_kod"] == "mentioned" and " Starší výpis k 6.10.2026 mal plombu: V-1/2000 (táto parcela)." in item["text"]
    s = _offline(tmp_path / "late")
    await _import(s, MARKED, _part(_sealed(SEAL)))
    assert [i["stav_kod"] for i in _items(s)] == ["found"]  # the seal of the partial extract was read, that says more
    (overview, annex), _ = await _tools(s)
    assert len(overview) == len(annex) == 1


@pytest.mark.anyio
async def test_extract_replaces_the_mention(tmp_path):
    s = _offline(tmp_path)
    await _import(s, MARKED, HTML)
    assert _stored(s)["plomby_stav"] == "not_found" and [i["stav_kod"] for i in _items(s)] == ["not_found"]


@pytest.mark.anyio
@pytest.mark.parametrize("pages, codes", [
    ([], ["mentioned"]), ([HTML], ["mentioned"]), ([PREVIEW], ["mentioned"]), ([MARKED], ["mentioned", "mentioned"]),
    ([_sealed(SEAL)], ["mentioned", "found"]), ([_sealed(SEAL), _at(PREVIEW, NEWER)], ["mentioned", "unknown"])],
    ids=["nothing", "extract without a seal", "preview", "preview with a mention", "extract with a seal", "older extract"])
async def test_mention_on_the_detail_in_the_report(tmp_path, pages, codes):
    """Never 'nenájdená' beside a page that has the word, and what the import knows is not lost."""
    s = _offline(tmp_path)
    if pages:
        await _import(s, *pages)
    items = _items(s, {"lv": "1926", "plomby_stav": "mentioned"}, "1926")
    assert [i["stav_kod"] for i in items] == codes
    assert items[0]["text"] == ("Detail parcely na portáli spomína plombu, server ju nevyhodnotil. Pozri ju tam alebo "
                                "importuj nový výpis LV.")
    assert (items[0]["stav"], items[0]["zdroj"]) == ("nezistené", "ESKN, detail parcely") and items[0]["navod"]
    assert not any("nenájdená" in i["stav"] for i in items)
    assert _items(s, {"lv": "1926"}, "1926") == _items(s, None, "1926")


@pytest.mark.anyio
@pytest.mark.parametrize("said", [True, False])
async def test_whole_report_with_owners(tmp_path, monkeypatch, said):
    monkeypatch.setattr(test_sprava, "OWNERS", test_sprava.OWNERS | ({"plomby_stav": "mentioned"} if said else {}))
    s, real = test_sprava._server(tmp_path, [])
    out = await test_sprava._report(s, real, {"ku": "871541", "cislo": "E 503", "format": "markdown", "vlastnici": True})
    [item] = [i for i in out["data"]["zistene_obmedzenia"] if i["tema"] == "Plomba"]
    assert item["stav_kod"] == ("mentioned" if said else "unknown")
    assert ("Detail parcely na portáli spomína plombu" in out["data"]["text"]) == said


# --- the parcel detail in the answer and in the cache

@pytest.mark.anyio
async def test_owners_warn_also_from_the_cache(tmp_path):
    calls: list = []
    s = server(tmp_path, calls, detail=_with(DETAIL, "tip of an icon"))
    for _ in range(2):
        out = await _call(s, "kataster_vlastnici", {"ku": "871541", "cislo": "E 503"})
        assert out["data"]["plomby_stav"] == "mentioned" and out["varovania"].count(owners.WARN_SEAL) == 1
        assert "V-77" not in json.dumps(out, ensure_ascii=False)
    assert sum("detail_p" in c for c in calls) == 1  # the second answer came from the cache
    out = await _call(server(tmp_path / "b", []), "kataster_vlastnici", {"ku": "871541", "cislo": "E 503"})
    assert "plomby_stav" not in out["data"] and owners.WARN_SEAL not in out["varovania"]


def test_versions_of_the_caches_follow_the_search():
    """A page stored before must be read again after a change of what counts as a mention."""
    search = {page_mentions_seal, *(_called(page_mentions_seal))}
    assert {f.__name__ for f in search} == {"page_mentions_seal", "shown_text", "mentions_seal"}
    assert search <= set(lv.LV_FUNCS) and search <= set(eskn.PARSERS_DETAIL) and search <= set(eskn_building.PARSERS)
    assert lv.LV_VER == parser_version(*lv.LV_FUNCS)
