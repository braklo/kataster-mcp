"""Note of an older LV extract at a stored newer preview (starsi_vypis): the same whichever was imported first, its seals
and the state of its part C, always as of its own date. Every entry, company and proceeding is invented."""

import inspect
import json
from itertools import permutations

import pytest

from kataster_mcp import lv, sprava
from kataster_mcp.cache import PERSONAL_TTL, parser_version
from kataster_mcp.lv import older_extract, parse_page, store_import
from test_osoba import _offline
from test_plomba import (ARGS, DATE, E503, HTML, LATER, NEWER, OLDER, PARCEL, PREVIEW, SEAL, UNREAD, _at, _call, _import,
                         _older, _sealed, _stored)
from test_tarchy import CLEAR, ENTRY, _with_c

EARLY = "5.10.2026 18:00:00"
ANNEX = {"ku": "871541", "lv": "1926", "riadky": [{"riadok": 1, "register": "E", "cislo": "507", "vymera_m2": 4720}]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _doc(page: str, date: str = DATE, partial: bool = False) -> dict:
    data = parse_page(_at(page, date).encode())
    if partial:  # synthetic: a real partial extract was not available
        data["uplnost"]["rozsah"] = "partial"
    return data


def _store(s, *docs: dict) -> dict:
    for d in docs:
        store_import(s.app_state.osoby, json.loads(json.dumps(d)), ["x"], [])
    return _stored(s)


def _short(data: dict) -> dict:
    return {k: v for k, v in data[OLDER].items() if k != "poznamka"}


# --- the order of the imports

@pytest.mark.anyio
@pytest.mark.parametrize("extract, note", [
    (_sealed(SEAL), _older(("V-1/2000", PARCEL))), (_sealed(UNREAD), _older(unread=1)), (HTML, _older()),
    (_with_c(ENTRY), _older(part_c="see cast_c")), (_with_c("Bez zápisu."), _older(part_c="unknown")),
    (_with_c(SEAL), _older(("V-1/2000", {"druh": "lv"}), part_c="unknown"))],
    ids=["seal", "unread seal", "none", "entry", "other wording", "only a seal in part C"])
async def test_both_orders_store_the_same(tmp_path, extract, note):
    stored = []
    for name, pages in (("a", (extract, _at(PREVIEW, NEWER))), ("b", (_at(PREVIEW, NEWER), extract))):
        s = _offline(tmp_path / name)
        out = await _import(s, *pages)
        stored.append(_stored(s))
        assert out["data"]["ulozenie"]["stav"] == ("stored" if name == "a" else "preserved_existing")
    assert stored[0] == stored[1] and stored[0]["zdroj_typ"] == "nahlad_lv"
    assert {k: v for k, v in _short(stored[0]).items() if k != "plomby"} == {k: v for k, v in note.items() if k != "plomby"}
    assert [p["konanie"] for p in stored[0][OLDER]["plomby"]] == [p["konanie"] for p in note["plomby"]]
    assert "not the current state" in stored[0][OLDER]["poznamka"]
    said = json.dumps(stored[0][OLDER], ensure_ascii=False)
    assert "TEST-9" not in said and "FIKTÍVN" not in said and "Kúpna" not in said


def test_any_order_of_four_documents_stores_the_same(tmp_path):
    """The newest older extract decides even when it has nothing to say: an extract still older must not speak instead."""
    docs = [_doc(_sealed(SEAL), EARLY), _doc(_with_c("Bez zápisu.")), _doc(PREVIEW, NEWER), _doc(PREVIEW, LATER)]
    stored = [_store(_offline(tmp_path / str(n)), *order) for n, order in enumerate(permutations(docs))]
    assert len(stored) == 24 and all(d == stored[0] for d in stored)
    assert _short(stored[0]) == _older(part_c="unknown") and stored[0]["hlavicka"]["Údaje platné k"] == LATER


def test_older_and_newer_extract_after_the_preview(tmp_path):
    s = _offline(tmp_path)
    assert _short(_store(s, _doc(PREVIEW, LATER), _doc(HTML)))["udaje_platne_k"] == DATE
    assert _short(_store(s, _doc(_sealed(SEAL), EARLY))) == _older()  # older than the noted one: nothing changes
    assert _short(_store(s, _doc(_with_c(ENTRY), NEWER))) == _older(date=NEWER, part_c="see cast_c")
    last = _store(s, _doc(HTML, "9.10.2026 18:00:00"))
    assert last["zdroj_typ"] == "vypis_lv_html" and OLDER not in last


def test_two_extracts_of_one_date_do_not_depend_on_the_order(tmp_path):
    one, two = _doc(_sealed(SEAL)), _doc(_sealed(SEAL.replace("V-1", "V-9")))
    partial = _doc(_sealed(SEAL.replace("V-1", "V-5")), partial=True)
    preview = _doc(PREVIEW, NEWER)
    notes = [older_extract(preview, list(order)) for order in permutations([one, two, partial])]
    assert all(n == notes[0] for n in notes) and "ciastocny" not in notes[0]
    for sealed, number in ((one, "V-1/2000"), (partial, "V-5/2000")):  # a clean copy of that date does not hide the seal
        for order in permutations([sealed, _doc(HTML)]):
            assert older_extract(preview, list(order))["plomby"] == [{"konanie": number, "tyka_sa": PARCEL}]


def test_stored_time_does_not_move(tmp_path):
    """The preview with the note must not live longer than without it."""
    s = _offline(tmp_path)
    _store(s, _doc(PREVIEW, NEWER))
    db = s.app_state.osoby.db
    db.execute("UPDATE cache SET ulozene = ulozene - 1000")
    db.commit()
    [(before,)] = db.execute("SELECT ulozene FROM cache").fetchall()
    assert OLDER in _store(s, _doc(HTML))
    assert db.execute("SELECT ulozene FROM cache").fetchall() == [(before,)]
    db.execute("UPDATE cache SET ulozene = ulozene - ?", (PERSONAL_TTL,))
    s.app_state.osoby.purge()
    assert db.execute("SELECT COUNT(*) FROM cache").fetchone() == (0,)


def test_second_connection_sees_the_note(tmp_path):
    """The change is committed, not only visible inside this process."""
    _store(_offline(tmp_path), _doc(PREVIEW, NEWER), _doc(HTML))
    assert _short(_stored(_offline(tmp_path))) == _older()


@pytest.mark.anyio
@pytest.mark.parametrize("first, call", [
    ((), ("extract", "preview")), ((), ("preview", "extract")), (("preview",), ("early", "extract")),
    (("preview",), ("extract", "early")), (("early",), ("preview", "extract")), (("later",), ("preview", "extract"))])
async def test_files_of_one_call_and_the_stored_copy_give_one_note(tmp_path, first, call):
    pages = {"early": _at(_sealed(SEAL), EARLY), "extract": _with_c(ENTRY), "preview": _at(PREVIEW, NEWER),
             "later": _at(PREVIEW, LATER)}
    s = _offline(tmp_path)
    await _import(s, *(pages[n] for n in first)) if first else None
    (tmp_path / "lv").mkdir()
    for n, name in enumerate(call):
        (tmp_path / "lv" / f"{n}.html").write_text(pages[name], encoding="utf-8")
    await _call(s, "kataster_lv_import", {"path": str(tmp_path / "lv")})
    assert _stored(s)["zdroj_typ"] == "nahlad_lv" and _short(_stored(s)) == _older(part_c="see cast_c")


def _called(func) -> set:
    """Functions of this package that the function names in its code, comprehensions included."""
    found, codes = set(), [func.__code__]
    while codes:
        code = codes.pop()
        codes += [c for c in code.co_consts if inspect.iscode(c)]
        names = [func.__globals__.get(n) for n in code.co_names]
        names += [getattr(m, n, None) for m in names if inspect.ismodule(m) for n in code.co_names]
        found |= {f for f in names if inspect.isfunction(f) and f.__module__.startswith("kataster_mcp")}
    return found


def test_cache_key_covers_everything_that_writes_the_note():
    """A changed rule must not leave notes made by the old one in the cache."""
    todo, seen = [lv._note_older], set()
    while todo:
        func = todo.pop()
        seen.add(func)
        todo += _called(func) - seen
    assert {"older_extract", "part_c_state", "starts_seal"} <= {f.__name__ for f in seen}
    assert {f.__name__ for f in seen - set(lv.LV_FUNCS)} == set()
    assert lv.LV_VER == parser_version(*lv.LV_FUNCS)


# --- a partial extract

@pytest.mark.parametrize("preview_first", [True, False])
@pytest.mark.parametrize("page, note", [
    (HTML, None), (_with_c(ENTRY), None),
    (_sealed(SEAL), _older(("V-1/2000", PARCEL), part_c="unknown") | {"ciastocny": True}),
    (_with_c(SEAL, ENTRY), _older(("V-1/2000", {"druh": "lv"}), part_c="see cast_c") | {"ciastocny": True})],
    ids=["none", "entry", "seal", "seal and entry"])
def test_partial_extract_speaks_only_of_its_seals_and_entries(tmp_path, page, note, preview_first):
    docs = [_doc(page, partial=True), _doc(PREVIEW, NEWER)]
    stored = _store(_offline(tmp_path), *(reversed(docs) if preview_first else docs))
    assert (OLDER in stored) == (note is not None)
    if note:
        assert {k: v for k, v in _short(stored).items() if k != "plomby"} == {k: v for k, v in note.items() if k != "plomby"}


def test_partial_extract_does_not_replace_the_note_of_a_full_one(tmp_path):
    stored = _store(_offline(tmp_path), _doc(PREVIEW, LATER), _doc(HTML), _doc(HTML, NEWER, partial=True))
    assert _short(stored) == _older()


# --- where the note is shown

@pytest.mark.anyio
async def test_import_of_the_older_extract_says_where_it_went(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, _at(PREVIEW, NEWER), _with_c(ENTRY))
    [kept] = [w for w in out["varovania"] if "not stored; the stored copy is kept" in w]
    assert kept.endswith("The stored newer LV preview now carries a note from this extract (starsi_vypis).")
    assert OLDER not in out["data"] and out["data"]["zdroj_typ"] == "vypis_lv_html"
    out = await _import(s, _at(HTML, EARLY))
    [kept] = [w for w in out["varovania"] if "not stored; the stored copy is kept" in w]
    assert "carries a note" not in kept
    s = _offline(tmp_path / "extract")
    out = await _import(s, _at(HTML, NEWER), HTML)
    assert not any("carries a note" in w for w in out["varovania"])


@pytest.mark.anyio
@pytest.mark.parametrize("extract, said", [
    (HTML, "said 'Bez tiarch.' in part C"), (_with_c(ENTRY), "had encumbrances (ťarchy) in part C"),
    (_with_c("Bez zápisu."), None)], ids=["none", "entry", "unknown"])
async def test_overview_and_annex_tell_the_state_of_part_c(tmp_path, extract, said):
    s = _offline(tmp_path)
    await _import(s, _at(PREVIEW, NEWER), extract)
    for name, tool, args in (("LV 1926 (k.ú. 871541)", "kataster_osoba_prehlad", ARGS), ("LV 1926", "kataster_kontrola_prilohy", ANNEX)):
        found = [w for w in (await _call(s, tool, args))["varovania"] if "an older extract" in w]
        assert found == ([f"{name}: an older extract (data as of {DATE}) {said}. Not the current state; for that check a "
                          "new extract (výpis z LV)."] if said else [])


@pytest.mark.anyio
async def test_overview_joins_the_older_extracts_in_one_warning(tmp_path):
    s = _offline(tmp_path)
    for lv in ("1926", "1927", "1928"):
        page = _with_c(ENTRY) if lv == "1927" else _sealed(SEAL) if lv == "1928" else HTML
        await _import(s, page.replace("1926", lv), _at(PREVIEW, NEWER).replace("1926", lv))
    found = [w for w in (await _call(s, "kataster_osoba_prehlad", ARGS))["varovania"] if "an older extract" in w]
    assert len(found) == 2 and "LV 1928" in found[0] and "still pending" in found[0]
    assert "LV 1926 (k.ú. 871541): an older extract" in found[1] and "; LV 1927 (k.ú. 871541): an older extract" in found[1]
    assert "LV 1928" not in found[1] and found[1].count("Not the current state") == 1


# --- the report

def _noted(preview: str, extract: str, partial: bool = False) -> dict:
    data = _doc(preview, NEWER)
    data[OLDER] = older_extract(data, [_doc(extract, partial=partial)])
    return data


def _row(data: dict) -> str:
    return sprava.encumbrances(CLEAR, [(data, {}, 0.0)])["text"]


def test_report_adds_what_the_older_extract_said():
    assert _row(_noted(PREVIEW, HTML)) == ("Náhľad LV 1926 k 7.10.2026 nemá v časti C zápis; výpis k 6.10.2026 uvádzal „Bez "
                                           "tiarch.“ V mape nie je zakreslená ťarcha.")
    data = _noted(PREVIEW, HTML)
    data[OLDER]["udaje_platne_k"] = None
    assert "výpis k neuvedenému dátumu uvádzal „Bez tiarch.“" in _row(data)


@pytest.mark.parametrize("extract, partial", [(_with_c(ENTRY), False), (_with_c("Bez zápisu."), False), (_sealed(SEAL), True)],
                         ids=["entry", "unknown", "partial"])
def test_report_claims_nothing_more_for_other_states(extract, partial):
    assert _row(_noted(PREVIEW, extract, partial)) == _row(_doc(PREVIEW, NEWER))


def test_report_seal_row_ignores_an_older_extract_without_a_seal():
    with_note, without = ([(d, {}, 0.0)] for d in (_noted(PREVIEW, HTML), _doc(PREVIEW, NEWER)))
    assert sprava.seals(E503, with_note, None) == sprava.seals(E503, without, None)
