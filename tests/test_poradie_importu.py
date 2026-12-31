"""The stored copy of an LV must not depend on the order of the imports, and a document that is not marked as partial goes
before a partial one. Synthetic: a real partial extract was not available, so only its heading is changed in the fixtures."""

import json
from itertools import combinations, permutations

import pytest

from kataster_mcp import lv, sprava
from kataster_mcp.cache import Cache
from test_cli import run_inproc
from test_osoba import _offline
from test_plomba import ARGS, DATE, E503, FIX, HTML, LATER, NEWER, OLDER, PREVIEW, SEAL, _at, _call, _import, _sealed
from test_starsi_vypis import _called

EARLIER = "5.10.2026 18:00:00"
FLATS = (FIX / "lv_nahlad_byty_anon.html").read_text(encoding="utf-8")
FLATS_DATE = "13.11.2026 18:00:00"
LATE = "neulozene_ciastocne_vypisy"
SAID = "which is not marked as partial; the newer"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _part(page: str = HTML, date: str = NEWER) -> str:
    head = "VÝPIS Z KATASTRA NEHNUTEĽNOSTÍ"
    assert head in page
    return _at(page, date).replace(head, "ČIASTOČNÝ VÝPIS Z KATASTRA NEHNUTEĽNOSTÍ")


def _said(out: dict) -> list[str]:
    return [w for w in out["varovania"] if SAID in w]


def _expected(stored: str = f"as of {DATE}", left_out: str = NEWER, end: str = "") -> str:
    return (f"LV 1926: the stored copy is the document {stored}, which is not marked as partial; the newer partial extract "
            f"(čiastočný výpis) as of {left_out} was not stored. Tools that read the stored import "
            "(kataster_osoba_prehlad, kataster_sprava, kataster_kontrola_prilohy) therefore work with the older data of the "
            f"whole LV{end}.")


def _row(s, key: str = "871541|1926") -> dict:
    return s.app_state.osoby.get(lv.IMPORT, lv.LV_VER, key, None)[0]


def _short(row: dict) -> tuple:
    d = row["lv"]
    return d["zdroj_typ"], d["uplnost"]["rozsah"], d["hlavicka"].get("Údaje platné k"), json.dumps(d.get(OLDER), sort_keys=True)


async def _import_in(tmp_path, pages, together: bool):
    s = _offline(tmp_path)
    if not together:
        return s, await _import(s, *pages)
    folder = tmp_path / "lv"
    folder.mkdir()
    for n, page in enumerate(pages):
        (folder / f"{n}.html").write_text(page, encoding="utf-8")
    return s, await _call(s, "kataster_lv_import", {"path": str(folder)})


@pytest.mark.anyio
@pytest.mark.parametrize("together", [False, True], ids=["one by one", "folder"])
@pytest.mark.parametrize("order", list(permutations(range(3))), ids=str)
@pytest.mark.parametrize("pages, kind, date, seal", [
    ((HTML, _part(), _at(PREVIEW, LATER)), "nahlad_lv", LATER, False),
    ((HTML, _part(_sealed(SEAL)), _at(PREVIEW, LATER)), "nahlad_lv", LATER, True),
    ((HTML, _part(date=LATER), _at(PREVIEW, EARLIER)), "vypis_lv_html", DATE, None),
    ((HTML, _part(date=LATER), _at(PREVIEW, NEWER)), "nahlad_lv", NEWER, False),
    ((HTML, _part(), PREVIEW), "vypis_lv_html", DATE, None),
    ((HTML, _part(), _part(date=LATER)), "vypis_lv_html", DATE, None)],
    ids=["preview newest", "preview newest, seal", "preview oldest", "partial newest", "same date", "two partial"])
async def test_every_order_stores_the_same(tmp_path, pages, kind, date, seal, order, together):
    s, _ = await _import_in(tmp_path, [pages[i] for i in order], together)
    d = _row(s)["lv"]
    assert (d["zdroj_typ"], d["uplnost"]["rozsah"], d["hlavicka"]["Údaje platné k"]) == (kind, "unverified", date)
    note = d.get(OLDER)
    if seal is None:
        assert note is None
    else:  # the seal of the partial extract is not lost with it; without one the whole LV is what the note is about
        assert (note["udaje_platne_k"], len(note["plomby"]), "ciastocny" in note) == ((NEWER, 1, True) if seal else (DATE, 0, False))


def _doc(kind: str, day: int, seal: bool) -> dict:
    preview = kind in "NB"
    return {"lv": "1", "zdroj_typ": "nahlad_lv" if preview else "vypis_lv_html", "cast_c": [], "tarchy": "none",
            "hlavicka": {"Katastrálne územie": "871541 X", "Údaje platné k": f"{day}.10.2026 18:00:00"},
            "cast_a": [], "stavby": [], "cast_b": {"vlastnici": []},
            "plomby": None if preview else [{"stav": "read", "konanie": f"V-{day}/2000", "tyka_sa": {"druh": "lv"}}] * seal,
            "uplnost": {"rozsah": "partial" if kind in "CB" else "unverified"}}


def test_every_order_of_up_to_three_documents(tmp_path):
    """V whole extract, C partial extract, N preview, B preview without all units, each with every date, C and V also with
    a seal: the best is the newest of those that are not partial, and it is the same in every order with all it carries."""
    docs = [(k, day, seal) for k in "VCNB" for day in (1, 2, 3) for seal in ((False, True) if k in "VC" else (False,))]
    cache = Cache(tmp_path / "o.sqlite", private=True)
    key = f"{lv.ku_code('871541 X')}|1"
    for docs in [c for n in (2, 3) for c in combinations(docs, n) if len({day for _, day, _ in c}) == n]:
        rows = set()
        for order in permutations(docs):
            with cache.db:
                cache.db.execute("DELETE FROM cache")
            seen = []
            for doc in order:
                lv.store_import(cache, _doc(*doc), ["x"], [])
            seen.append(cache.get(lv.IMPORT, lv.LV_VER, key, None)[0]["lv"])
            lv.store_import(cache, _doc("N", 4, False), ["x"], [])  # what a preview imported later learns of the seals
            seen.append(cache.get(lv.IMPORT, lv.LV_VER, key, None)[0]["lv"])
            rows.add(json.dumps(seen, sort_keys=True))
        best = max(docs, key=lambda d: (d[0] not in "CB", d[1]))
        assert len(rows) == 1, docs
        stored = json.loads(rows.pop())[0]
        assert (stored["hlavicka"]["Údaje platné k"][0], stored["zdroj_typ"], stored["uplnost"]["rozsah"]) == (
            str(best[1]), _doc(*best)["zdroj_typ"], _doc(*best)["uplnost"]["rozsah"])


@pytest.mark.anyio
@pytest.mark.parametrize("together", [False, True], ids=["one by one", "folder"])
@pytest.mark.parametrize("whole, stored", [(HTML, f"as of {DATE}"), (PREVIEW, f"as of {DATE}"), (_at(HTML, ""), "without a date of data")],
                         ids=["extract", "preview", "no date"])
async def test_both_orders_say_the_same(tmp_path, whole, stored, together):
    seen = []
    for name, pages in (("a", (whole, _part())), ("b", (_part(), whole))):
        (tmp_path / name).mkdir()
        s, out = await _import_in(tmp_path / name, pages, together)
        assert _said(out) == [_expected(stored)]
        data = out["data"]["lv"][0] if together else out["data"]
        seen.append((_short(_row(s)), data["zmeny"]))
        assert "ciastocne" not in _row(s)  # a partial extract without a seal leaves nothing
    assert seen[0] == seen[1]
    assert seen[0][1]["do"]["ciastocny"] is True and "ciastocne_porovnanie" in seen[0][1]


@pytest.mark.anyio
async def test_seal_of_the_partial_extract_that_was_not_stored(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, _part(_sealed(SEAL)), HTML)
    assert _said(out) == [_expected(end="; of the newer one they only mention the seal (plomba)")]
    [kept] = _row(s)["ciastocne"]
    assert kept["udaje_platne_k"] == NEWER and len(kept["plomby"]) == 1
    assert "ciastocne" not in out["data"] and OLDER not in _row(s)["lv"]
    await _import(s, _at(HTML, LATER))  # an extract of the whole LV with newer data shows the seals itself
    assert "ciastocne" not in _row(s) and LATE not in _row(s)["lv"]


UNREAD = "Plomba nečitateľná FIKTOVÁ"
OTHER = SEAL.replace("V-1/", "Z-9/")
WARNED = ("LV 1926{ku}: a newer partial extract (čiastočný výpis) as of " + NEWER + ", which was not stored, {said}. The stored "
          "data of the whole LV are as of {date}; check a new extract of the whole LV (výpis z LV).")
READ = "has a seal (plomba): V-1/2000 (parcel E 507)"


def _items(s, cislo: str = "507") -> list[dict]:
    parcel = {"ku_kod": "871541", "register": "E", "cislo": cislo}
    return sprava.seals(parcel, sprava._imports_of(s.app_state, parcel), None)


async def _tools(s) -> tuple[list[str], list[str]]:
    overview = await _call(s, "kataster_osoba_prehlad", ARGS)
    annex = await _call(s, "kataster_kontrola_prilohy", {"ku": "871541", "lv": "1926", "riadky": [
        {"cislo": "507", "register": "E", "vymera_m2": 4720}]})
    return ([w for w in out["varovania"] if "which was not stored" in w] for out in (overview, annex)), annex["varovania"]


@pytest.mark.anyio
@pytest.mark.parametrize("newer_first", [True, False])
@pytest.mark.parametrize("whole", [HTML, PREVIEW], ids=["extract", "preview"])
async def test_the_tools_tell_the_seal_of_the_extract_that_was_not_stored(tmp_path, whole, newer_first):
    s, pages = _offline(tmp_path), [whole, _part(_sealed(SEAL))]
    await _import(s, *(pages[::-1] if newer_first else pages))
    [note] = _row(s)["lv"][LATE]
    assert set(note) == {"udaje_platne_k", "plomby", "neprecitane_riadky", "poznamka"}
    assert (note["udaje_platne_k"], note["neprecitane_riadky"], note["plomby"]) == (
        NEWER, 0, [{"konanie": "V-1/2000", "tyka_sa": {"druh": "parcela", "register": "E", "cislo": "507"}}])
    (overview, annex), said = await _tools(s)
    assert overview == [WARNED.format(ku=" (k.ú. 871541)", said=READ, date=DATE)]
    assert annex == [WARNED.format(ku="", said=READ, date=DATE)]
    assert any("may change the data the annex was compared with" in w for w in said)
    [item] = _items(s)  # one row, and never "nenájdená"
    assert (item["stav"], item["stav_kod"], item["zdroj"]) == ("zistené", "found", "čiastočný výpis LV 1926, neuložený")
    assert item["text"] == ("Novší čiastočný výpis LV 1926 k 7.10.2026, ktorý sa neuložil, má plombu: V-1/2000 (táto parcela). "
                            "Uložené údaje celého LV sú k 6.10.2026, treba nový výpis.")
    assert item["navod"]
    [item] = _items(s, "503")
    assert "má plombu: pri iných parcelách (počet: 1). " in item["text"] and "V-1/2000" not in item["text"]


@pytest.mark.anyio
async def test_seal_row_of_the_left_out_extract_that_was_not_read(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, _part(_sealed(UNREAD)), HTML)
    (overview, annex), said = await _tools(s)
    assert annex == [WARNED.format(ku="", said="mentions a seal (plomba) in 1 row(s) that were not read", date=DATE)]
    assert len(overview) == 1 and any("could not be verified" in w for w in said)
    [item] = _items(s)
    assert (item["stav"], item["stav_kod"]) == ("nezistené", "unread")
    assert "ktorý sa neuložil, spomína plombu v neprečítaných riadkoch (počet: 1)." in item["text"]
    assert "FIKTOVÁ" not in json.dumps([out["data"], out["varovania"], overview, said, item], ensure_ascii=False)


@pytest.mark.anyio
async def test_without_a_seal_nothing_is_said(tmp_path):
    """A partial extract does not show the whole LV, so its silence tells nothing."""
    s = _offline(tmp_path)
    await _import(s, HTML, _part())
    (overview, annex), _ = await _tools(s)
    assert LATE not in _row(s)["lv"] and overview == annex == []
    (tmp_path / "folder").mkdir()
    _, out = await _import_in(tmp_path / "folder", [HTML, _part(_sealed(SEAL))], together=True)
    assert [n["udaje_platne_k"] for n in out["data"]["lv"][0][LATE]] == [NEWER]  # the summary of a folder has it too
    assert [i["stav_kod"] for i in _items(s)] == ["not_found"]


@pytest.mark.anyio
@pytest.mark.parametrize("order", list(permutations(range(3))), ids=str)
async def test_every_left_out_extract_is_told(tmp_path, order):
    """Partial extracts are made for selected parcels, so an older one may show a seal the newest does not list."""
    pages = [HTML, _part(_sealed(SEAL)), _part(_sealed(OTHER, after=">503<"), LATER)]
    s = _offline(tmp_path)
    await _import(s, *(pages[i] for i in order))
    assert [(n["udaje_platne_k"], n["plomby"][0]["konanie"]) for n in _row(s)["lv"][LATE]] == [
        (LATER, "Z-9/2000"), (NEWER, "V-1/2000")]
    [item] = _items(s)
    assert item["text"].startswith("Novší čiastočný výpis LV 1926 k 8.10.2026, ktorý sa neuložil, má plombu: pri iných "
                                   "parcelách (počet: 1). Novší čiastočný výpis LV 1926 k 7.10.2026, ")


@pytest.mark.anyio
async def test_seal_the_stored_extract_shows_itself_is_not_repeated(tmp_path):
    s = _offline(tmp_path)
    await _import(s, _sealed(SEAL), _part(_sealed(SEAL)))
    assert LATE not in _row(s)["lv"] and [i["stav_kod"] for i in _items(s)] == ["found"]
    s = _offline(tmp_path / "b")
    await _import(s, _sealed(SEAL), _part(_sealed(SEAL, OTHER)))
    assert [p["konanie"] for n in _row(s)["lv"][LATE] for p in n["plomby"]] == ["Z-9/2000"]
    assert ["V-1/2000" in i["text"] for i in _items(s)] == [False, True]  # the newer data first


@pytest.mark.anyio
@pytest.mark.parametrize("whole", [HTML, PREVIEW], ids=["extract", "preview"])
async def test_the_same_date_of_data(tmp_path, whole):
    """Data on the portal are of the evening before, so two documents saved on one day have the same date."""
    s = _offline(tmp_path)
    await _import(s, _part(_sealed(SEAL), DATE), whole)
    (overview, annex), _ = await _tools(s)
    assert len(overview) == 1 and f": a partial extract (čiastočný výpis) as of {DATE}, which was not stored, has" in annex[0]
    assert _items(s)[0]["text"].startswith("Čiastočný výpis LV 1926 k 6.10.2026, ktorý sa neuložil, má plombu: V-1/2000")


def test_cache_key_covers_everything_that_writes_the_note():
    """The note is a part of the stored LV: another way to build it must not be mixed with the notes stored before."""
    todo, seen = {lv._note_left_out, lv.sealed_partials}, set()
    while todo - seen:
        func = (todo - seen).pop()
        seen.add(func)
        todo |= _called(func)
    assert {"left_out_seals", "_extract_note"} <= {f.__name__ for f in seen}
    assert {f.__name__ for f in seen - set(lv.LV_FUNCS)} == set()


@pytest.mark.anyio
async def test_newer_document_of_the_whole_lv_ends_the_note(tmp_path):
    s = _offline(tmp_path)
    await _import(s, HTML, _part(_sealed(SEAL)), _at(PREVIEW, LATER))
    data = _row(s)["lv"]  # now the partial extract is the older one: the other note takes over
    assert LATE not in data and data[OLDER]["udaje_platne_k"] == NEWER and data[OLDER]["plomby"]
    (overview, annex), _ = await _tools(s)
    assert overview == annex == [] and [i["stav_kod"] for i in _items(s)] == ["unknown"]


@pytest.mark.anyio
async def test_what_only_the_partial_one_listed(tmp_path):
    """The parcel 507 is only in the partial extract of the same date: the whole one is stored, the loss is told."""
    s = _offline(tmp_path)
    out = await _import(s, _part(date=DATE), HTML.replace(">507<", ">9507<"))
    assert _said(out) == [] and _row(s)["lv"]["uplnost"]["rozsah"] == "unverified"
    [lost] = [w for w in out["varovania"] if "replaced" in w]
    assert lost.startswith("LV 1926: a document that is not marked as partial replaced the stored partial one; only the partial "
                           "one listed: 1 parcely (")
    out = await _import(s, _at(HTML, LATER))  # between two whole ones the words stay as they were
    assert any(w.startswith("LV 1926: newer data replaced the stored copy; no longer listed: 1 parcely") for w in out["varovania"])


@pytest.mark.anyio
@pytest.mark.parametrize("pages", [
    (_part(date=DATE), _part()), (_part(), _part(date=DATE)),                   # both are partial
    (_at(HTML, LATER), _part()), (_part(), _at(HTML, LATER)),                   # the whole one is newer
    (HTML, _part(date=DATE)), (_part(date=DATE), HTML),                         # or as new
    (HTML, _part(date="")), (_at(HTML, NEWER), HTML)],
    ids=["two partial, older first", "two partial, newer first", "newer whole first", "newer whole last",
         "same date, whole first", "same date, partial first", "partial without a date", "two whole"])
async def test_silent_when_no_newer_partial_one_was_left_out(tmp_path, pages):
    assert _said(await _import(_offline(tmp_path), *pages)) == []


@pytest.mark.anyio
@pytest.mark.parametrize("newer_first", [True, False])
async def test_preview_without_all_units(tmp_path, newer_first):
    """A preview of a block of flats that does not show all units is partial as well, but it is no partial extract."""
    cut = FLATS.replace(FLATS_DATE, "14.11.2026 18:00:00").replace("Počet bytov: ", "Počet bytov: 9")
    s = _offline(tmp_path)
    [note] = _said(await _import(s, *((cut, FLATS) if newer_first else (FLATS, cut))))
    assert "; the newer document that does not show all units as of 14.11.2026 18:00:00 was not stored. " in note
    [row] = [json.loads(r[0]) for r in s.app_state.osoby.db.execute("SELECT data FROM cache WHERE zdroj=?", (lv.IMPORT,))]
    assert row["lv"]["hlavicka"]["Údaje platné k"] == FLATS_DATE and "jednotky_poznamka" not in row["lv"]


@pytest.mark.anyio
async def test_note_has_no_content_of_the_documents(tmp_path):
    s = _offline(tmp_path)
    [note] = _said(await _import(s, _part(_sealed(SEAL)), HTML))
    data = _row(s)["lv"]
    texts = [v for o in data["cast_b"]["vlastnici"] for v in o.values() if isinstance(v, str) and len(v) > 5]
    assert len(texts) > 1 and not [t for t in [*texts, "FIKT", "V-1/2000", "507", str(tmp_path)] if t in note]


def test_command_line_says_it_too(tmp_path, capsys):
    for name, page in (("partial", _part()), ("whole", HTML)):
        path = tmp_path / f"{name}.html"
        path.write_text(page, encoding="utf-8")
        code, out = run_inproc(tmp_path, capsys, "lv", "import", str(path))
        assert code == 0
    assert _said(out) == [_expected()] and out["data"]["ulozenie"] == {"stav": "stored"}
