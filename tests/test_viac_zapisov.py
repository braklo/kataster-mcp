"""The same owner, parcel number or building without a house number more than once on one LV: a copy that lacks one of them
is a truncated one and must not replace the full copy unnoticed. Synthetic, no network."""

import copy
from itertools import permutations, product

import pytest

from kataster_mcp import lv
from kataster_mcp.parsers.lv import parse_lv
from test_osoba import _offline
from test_plomba import DATE, HTML, NEWER, _at, _call, _import

BASE = parse_lv(HTML)
ROW = next(r for r in BASE["cast_a"] if r["cislo"] == "507")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _person(name: str, share: str, flat: str | None = None) -> dict:
    return {"poradie": "1", "meno": name, "datum_narodenia": "01.01.1900", "ico": None, "podiel": share,
            **({"jednotka": {"druh": "byt", "vchod": "1", "cislo": flat}} if flat else {})}


def _parcel(number: str, area: int) -> dict:
    return {**ROW, "cislo": number, "vymera_m2": area}


def _building(number: str, kind: str) -> dict:
    return {"supisne_cislo": number, "parcela": "503", "druh_stavby": kind}


A, A2, B = _person("FIKTÍVNY Prvý", "1/4"), _person("FIKTÍVNY Prvý", "1/2"), _person("FIKTÍVNY Druhý", "1/4")
FLATS = _person("FIKTÍVNY Prvý", "1/1", "1"), _person("FIKTÍVNY Prvý", "1/1", "2")
PARCELS = _parcel("507", 100), _parcel("507", 200), _parcel("508", 300)
BUILDINGS = _building("", "Garáž"), _building("", "Sklad"), _building("12", "Rodinný dom")
FULL = [("vlastnici", (A, A2, B)), ("vlastnici", (A, A, B)), ("vlastnici", (*FLATS, B)), ("parcely", PARCELS),
        ("stavby", BUILDINGS)]
IDS = ["shares", "same share twice", "two flats", "parcels", "buildings"]


def _doc(part: str, rows, date: str = DATE) -> dict:
    d = copy.deepcopy(BASE)
    rows = copy.deepcopy(list(rows))
    if part == "vlastnici":
        d["cast_b"]["vlastnici"] = rows
    else:
        d[{"parcely": "cast_a", "stavby": "stavby"}[part]] = rows
    d["hlavicka"]["Údaje platné k"] = date
    return d


@pytest.mark.parametrize("part, rows", FULL, ids=IDS)
def test_one_of_the_same_entries_missing_is_a_loss(part, rows):
    full = _doc(part, rows)
    for gone in (0, 1):  # whichever of the two is missing
        short = [r for n, r in enumerate(rows) if n != gone]
        assert lv.replace_decision(_doc(part, short), full) == (False, {part: 1})
        assert lv.replace_decision(_doc(part, short, NEWER), full) == (True, {part: 1})  # newer data win, the loss is told
        assert lv.replace_decision(full, _doc(part, short)) == (True, {})  # the full copy replaces the truncated one
    assert lv.lost(_doc(part, rows[2:]), full) == {part: 2}
    assert lv.lost(_doc(part, rows[:2]), full) == {part: 1}


@pytest.mark.parametrize("part, rows", FULL, ids=IDS)
def test_order_of_rows_is_not_a_loss(part, rows):
    for order in permutations(rows):
        assert lv.replace_decision(_doc(part, order), _doc(part, rows)) == (True, {})


@pytest.mark.parametrize("part, old, new, gone", [
    ("vlastnici", (A, B), (A2, B), 0),                                                  # only the share differs
    ("vlastnici", (A, {**A, "datum_narodenia": "02.02.1902"}), (A, A2), 1),             # a namesake is another person
    ("vlastnici", ({**A, "ico": "00000001"}, B), ({**A, "ico": "00000002"}, B), 1),
    ("parcely", PARCELS[:2], (PARCELS[0], PARCELS[0]), 0),                              # the area is not compared here
    ("parcely", PARCELS[:2], (PARCELS[0], {**PARCELS[1], "register": "C"}), 1),
    ("stavby", BUILDINGS, (*BUILDINGS[:2], _building("", "Garáž")), 1),                 # the one with a house number
    ("stavby", BUILDINGS[:2], (BUILDINGS[0], {**BUILDINGS[1], "parcela": "504"}), 1),
], ids=["share", "namesake", "company", "area", "register", "house number", "parcel of a building"])
def test_what_makes_an_entry_the_same(part, old, new, gone):
    assert lv.lost(_doc(part, new), _doc(part, old)) == ({part: gone} if gone else {})


def test_loss_is_the_number_of_missing_entries():
    for old, new in product(product(range(3), repeat=2), repeat=2):
        a, b = ([PARCELS[0]] * n + [PARCELS[2]] * m for n, m in (old, new))
        missing = max(old[0] - new[0], 0) + max(old[1] - new[1], 0)
        assert lv.lost(_doc("parcely", b), _doc("parcely", a)) == ({"parcely": missing} if missing else {})


@pytest.mark.parametrize("part, rows", FULL, ids=IDS)
def test_stored_copy_is_the_full_one_in_any_order(tmp_path, part, rows):
    for n, order in enumerate(((rows, rows[1:]), (rows[1:], rows))):
        (tmp_path / str(n)).mkdir()
        cache = _offline(tmp_path / str(n)).app_state.osoby
        for r in order:
            lv.store_import(cache, _doc(part, r), ["x.html"], [])
        stored = cache.get(lv.IMPORT, lv.LV_VER, "871541|1926", None)[0]["lv"]
        assert lv.lost(_doc(part, rows), stored) == lv.lost(stored, _doc(part, rows)) == {}


def _twice(page: str = HTML) -> str:
    """The page with another parcel E 507 of another area."""
    a = page.rindex("<tr", 0, page.index(">507<"))
    row = page[a:page.index("</tr>", a) + len("</tr>")]
    assert ">4720<" in row
    return page.replace(row, row + row.replace(">4720<", ">111<"))


@pytest.mark.anyio
async def test_import_keeps_the_full_copy_and_tells_the_loss(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, _twice(), HTML)
    assert out["data"]["ulozenie"] == {"stav": "preserved_existing"}
    assert any(w.startswith("LV 1926: not stored;") and "same date with less content: 1 parcely)" in w for w in out["varovania"])
    out = await _import(s, _twice())  # nothing is missing: stored again
    assert out["data"]["ulozenie"] == {"stav": "stored"} and not any("parcely" in w for w in out["varovania"])
    out = await _import(s, _at(HTML, NEWER))
    assert out["data"]["ulozenie"] == {"stav": "stored"}
    assert any("no longer listed: 1 parcely" in w for w in out["varovania"])


ENTRIES = "number of entries, an owner entered more than once may still be listed; "


@pytest.mark.anyio
@pytest.mark.parametrize("partial, said, why", [
    (False, "newer data replaced the stored copy; no longer listed: ", "a change of ownership, or check"),
    (True, "a document that is not marked as partial replaced the stored partial one; only the partial one listed: ",
     "a change between their dates, or check")], ids=["newer", "partial one replaced"])
async def test_loss_of_an_entry_does_not_say_that_the_owner_is_gone(tmp_path, partial, said, why):
    """Two entries of a person become one: the owner is still there. For parcels the words stay as they were."""
    def stored(part: str, rows) -> dict:
        d = _doc(part, rows)
        d["uplnost"]["rozsah"] = "partial" if partial else "unverified"
        return d

    owners = BASE["cast_b"]["vlastnici"]
    for part, rows, note in (("vlastnici", [owners[0], *owners], ENTRIES), ("parcely", [ROW, *BASE["cast_a"]], "")):
        (tmp_path / part).mkdir()
        s = _offline(tmp_path / part)
        lv.store_import(s.app_state.osoby, stored(part, rows), ["x.html"], [])
        out = await _import(s, _at(HTML, NEWER))
        [told] = [w for w in out["varovania"] if "replaced the stored" in w]
        assert told == f"LV 1926: {said}1 {part} ({note}{why} the document is complete)."


@pytest.mark.anyio
@pytest.mark.parametrize("pages", [(_twice(), HTML), (HTML, _twice())], ids=["full first", "truncated first"])
async def test_folder_with_both_copies_stores_the_full_one(tmp_path, pages):
    s, folder = _offline(tmp_path), tmp_path / "lv"
    folder.mkdir()
    for n, page in enumerate(pages):
        (folder / f"{n}.html").write_text(page, encoding="utf-8")
    out = await _call(s, "kataster_lv_import", {"path": str(folder)})
    assert [x["ulozenie"] for x in out["data"]["lv"]] == [{"stav": "stored"}]
    stored = s.app_state.osoby.get(lv.IMPORT, lv.LV_VER, "871541|1926", None)[0]["lv"]
    assert sorted(r["vymera_m2"] for r in stored["cast_a"] if r["cislo"] == "507") == [111, 4720]
