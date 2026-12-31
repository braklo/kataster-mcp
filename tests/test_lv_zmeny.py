"""Comparison of two imports of the same LV (anonymized fixtures, no network)."""

import copy

import pytest

from kataster_mcp import navod
from kataster_mcp.lv import MAX_ASIDE, changes, parse_page
from test_core import FIX, _call
from test_osoba import _offline


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _extract() -> dict:
    return parse_page((FIX / "lv_vypis_anon.html").read_bytes())


def _newer(d: dict) -> dict:
    out = copy.deepcopy(d)
    out["hlavicka"]["Údaje platné k"] = "7.10.2026 18:00:00"
    return out


def test_identical_copies_have_no_changes():
    d = _extract()
    out = changes(d, copy.deepcopy(d))
    assert out["bez_zmien"] is True
    assert not {"vlastnici", "parcely", "stavby", "tarchy"} & out.keys()


def test_owner_left_share_changed_parcel_edited():
    old = _extract()
    new = _newer(old)
    gone = new["cast_b"]["vlastnici"].pop(1)
    new["cast_b"]["vlastnici"][0]["podiel"] = "1/1"
    new["cast_a"][0]["vymera_m2"] += 10
    new["cast_a"].append({"register": "E", "cislo": "9999", "vymera_m2": 1})
    new["cast_c"] = ["Vecné bremeno TEST-9/2026"]
    new["tarchy"] = "present"
    out = changes(old, new)
    assert out["bez_zmien"] is False
    assert [o["meno"] for o in out["vlastnici"]["ubudli"]] == [gone["meno"]]
    assert out["vlastnici"]["zmeneny_podiel"][0]["podiel"] == ["1/2", "1/1"]
    assert out["parcely"]["pribudli"] == ["E 9999"]
    assert out["parcely"]["zmenene"][0]["vymera_m2"] == [old["cast_a"][0]["vymera_m2"], new["cast_a"][0]["vymera_m2"]]
    assert out["tarchy"]["pribudli"] == ["Vecné bremeno TEST-9/2026"]
    assert out["od"]["udaje_platne_k"] == "6.10.2026 18:00:00" and out["do"]["udaje_platne_k"] == "7.10.2026 18:00:00"


def test_direction_follows_data_date_not_argument_order():
    old = _extract()
    new = _newer(old)
    new["cast_a"] = new["cast_a"][1:]
    out = changes(new, old)
    assert out["parcely"]["ubudli"] == [f"{old['cast_a'][0]['register']} {old['cast_a'][0]['cislo']}"]
    assert out["do"]["udaje_platne_k"] == "7.10.2026 18:00:00"


def test_encumbrances_not_compared_between_preview_and_extract():
    preview = parse_page((FIX / "lv_nahlad_anon.html").read_bytes())
    out = changes(preview, _extract())
    assert "tarchy" not in out and "tarchy_neporovnane" in out


def test_html_and_pdf_extract_are_not_without_changes():
    """Same LV, same date: nothing differs, but encumbrances of different kinds of document are not compared."""
    pdf = parse_page((FIX / "lv_vypis_anon_generated.pdf").read_bytes())
    for pair in ((_extract(), pdf), (pdf, _extract())):
        out = changes(*pair)
        assert out["bez_zmien"] is None and "HTML extract, PDF extract" in out["tarchy_neporovnane"]
        assert not {"vlastnici", "parcely", "stavby", "tarchy", "plomby_neporovnane"} & out.keys()
    pdf["cast_a"][0]["vymera_m2"] += 1
    assert changes(_extract(), pdf)["bez_zmien"] is False


def test_unknown_encumbrances_are_not_without_changes():
    new = _newer(_extract())
    new["cast_c"], new["tarchy"] = [], "unknown"
    out = changes(_extract(), new)
    assert out["bez_zmien"] is None and "missing or unreadable" in out["tarchy_neporovnane"]


# --- partial extract (synthetic: a real one was not available, so what its parts B and C carry is an assumption)

def _selected(d: dict, *numbers: str) -> dict:
    out = copy.deepcopy(d)
    out["cast_a"] = [r for r in out["cast_a"] if r["cislo"] in numbers]
    out["uplnost"]["rozsah"] = "partial"
    assert len(out["cast_a"]) == len(numbers)
    return out


def test_partial_extract_compares_only_the_common_parcels():
    full = _extract()
    out = changes(full, _selected(_newer(full), "503", "507"))
    assert out["bez_zmien"] is None and "parcely" not in out
    assert out["do"]["ciastocny"] is True and "ciastocny" not in out["od"]
    assert out["ciastocne_porovnanie"].startswith("the newer document is a partial extract (čiastočný výpis): ")
    assert "only the parcels in both documents (2) were compared" in out["ciastocne_porovnanie"]
    side = out["mimo_porovnania"]["parcely"]["len_v_starsom"]
    assert side["pocet"] == 24 == len(side["zoznam"]) and "E 518/1" in side["zoznam"] and "E 503" not in side["zoznam"]
    assert out["mimo_porovnania"].keys() == {"parcely"}


def test_older_partial_extract_does_not_add_parcels():
    full = _extract()
    out = changes(_selected(full, "503"), _newer(full))
    assert out["bez_zmien"] is None and "parcely" not in out
    assert out["od"]["ciastocny"] is True and out["ciastocne_porovnanie"].startswith("the older document is a partial")
    assert out["mimo_porovnania"]["parcely"].keys() == {"len_v_novsom"}


def test_parcel_only_in_the_partial_extract_is_not_added():
    full, new = _extract(), _selected(_newer(_extract()), "503", "507")
    full["cast_a"] = [r for r in full["cast_a"] if r["cislo"] != "507"]
    out = changes(full, new)
    assert out["bez_zmien"] is None and "parcely" not in out
    assert out["mimo_porovnania"]["parcely"]["len_v_novsom"] == {"pocet": 1, "zoznam": ["E 507"]}


def test_change_of_a_common_parcel_is_a_change():
    full = _extract()
    new = _selected(_newer(full), "503")
    new["cast_a"][0]["vymera_m2"] += 1
    out = changes(full, new)
    assert out["bez_zmien"] is False and [p["parcela"] for p in out["parcely"]["zmenene"]] == ["E 503"]
    assert out["mimo_porovnania"]["parcely"]["len_v_starsom"]["pocet"] == 25


def test_two_partial_extracts_compare_the_intersection():
    full = _extract()
    out = changes(_selected(full, "503", "507"), _selected(_newer(full), "507", "541"))
    assert out["bez_zmien"] is None and "older document is" in out["ciastocne_porovnanie"]
    assert "and the newer document is" in out["ciastocne_porovnanie"] and "(1) were" in out["ciastocne_porovnanie"]
    assert out["mimo_porovnania"]["parcely"] == {"len_v_starsom": {"pocet": 1, "zoznam": ["E 503"]},
                                                 "len_v_novsom": {"pocet": 1, "zoznam": ["E 541"]}}
    same = changes(_selected(full, "503"), _selected(_newer(full), "503"))
    assert same["bez_zmien"] is None and "mimo_porovnania" not in same  # the rest of the LV is not known
    assert "whether anything else on the LV changed is not known" in same["ciastocne_porovnanie"]


def _with_all_parts(d: dict) -> dict:
    out = copy.deepcopy(d)
    out["stavby"] = [{"supisne_cislo": "1", "parcela": "503"}]
    out["cast_c"], out["tarchy"] = ["Vecné bremeno TEST-9/2026"], "see cast_c"
    return out


def test_what_a_partial_extract_does_not_show_is_not_gone():
    full = _with_all_parts(_extract())
    new = _selected(_newer(_extract()), "507")
    gone = new["cast_b"]["vlastnici"].pop(1)
    out = changes(full, new)
    assert out["bez_zmien"] is None and not {"vlastnici", "stavby", "tarchy"} & out.keys()
    aside = out["mimo_porovnania"]
    assert aside["vlastnici"] == aside["tarchy"] == {"len_v_starsom": {"pocet": 1}}  # no names, no text
    assert aside["stavby"]["len_v_starsom"] == {"pocet": 1, "zoznam": ["súpisné číslo 1 na parcele 503"]}
    assert gone["meno"] not in str(out) and "TEST-9" not in str(out)
    back = changes(_selected(_extract(), "507"), _newer(full))
    assert back["bez_zmien"] is None and back["mimo_porovnania"]["tarchy"] == {"len_v_novsom": {"pocet": 1}}


def test_what_only_the_partial_extract_shows_is_a_change():
    """A new owner or encumbrance must not be hidden: the other document is not partial and does not have it."""
    old = _extract()
    old["cast_b"]["vlastnici"].pop(1)
    out = changes(old, _selected(_newer(_with_all_parts(_extract())), "507"))
    assert out["bez_zmien"] is False and out["tarchy"]["pribudli"] == ["Vecné bremeno TEST-9/2026"]
    assert len(out["vlastnici"]["pribudli"]) == 1 and out["stavby"]["pribudli"]


def test_share_of_an_owner_in_a_partial_extract_is_compared():
    new = _selected(_newer(_extract()), "507")
    new["cast_b"]["vlastnici"][0]["podiel"] = "1/1"
    out = changes(_extract(), new)
    assert out["bez_zmien"] is False and out["vlastnici"]["zmeneny_podiel"][0]["podiel"] == ["1/2", "1/1"]


# --- a person entered more than once (more shares, e.g. from different deeds); all persons are invented

def _owner(name: str, share: str, **extra) -> dict:
    return {"meno": f"FIKTÍVNY {name}", "datum_narodenia": "1.1.1950", "podiel": share, **extra}


ADAM_2, ADAM_4, BORIS = _owner("Adam", "1/2"), _owner("Adam", "1/4"), _owner("Boris", "1/4")


def _owned(*owners: dict, newer: bool = False, partial: bool = False) -> dict:
    d = _newer(_extract()) if newer else _extract()
    d["cast_b"]["vlastnici"] = [{**o, "poradie": n} for n, o in enumerate(copy.deepcopy(owners), 1)]
    return _selected(d, "503") if partial else d


def _row(o: dict, share, *entries: int) -> dict:
    return {**o, "podiel": share, **({"pocet_zapisov": list(entries)} if entries else {})}


@pytest.mark.parametrize("old, new, expected", [
    ([ADAM_2, ADAM_4, BORIS], [ADAM_4, BORIS], {"ubudli": [_row(ADAM_2, "1/2", 2, 1)]}),  # used to be "no changes"
    ([ADAM_2, ADAM_4, BORIS], [ADAM_2, BORIS], {"ubudli": [_row(ADAM_4, "1/4", 2, 1)]}),
    ([ADAM_4, BORIS], [ADAM_2, ADAM_4, BORIS], {"pribudli": [_row(ADAM_2, "1/2", 1, 2)]}),
    ([ADAM_2, ADAM_4, BORIS], [BORIS], {"ubudli": [_row(ADAM_2, "1/2", 2, 0), _row(ADAM_4, "1/4", 2, 0)]}),
    ([ADAM_4, ADAM_4, BORIS], [ADAM_4, BORIS], {"ubudli": [_row(ADAM_4, "1/4", 2, 1)]}),  # two entries, the same share
    ([ADAM_2, ADAM_4, BORIS], [ADAM_2, _owner("Adam", "1/8"), BORIS],
     {"zmeneny_podiel": [_row(ADAM_4, ["1/4", "1/8"], 2, 2)]}),
    ([ADAM_2, ADAM_4], [_owner("Adam", "3/4")],  # not known which entry became the new one
     {"pribudli": [_row(ADAM_4, "3/4", 2, 1)], "ubudli": [_row(ADAM_2, "1/2", 2, 1), _row(ADAM_4, "1/4", 2, 1)]}),
    ([ADAM_2, BORIS], [_owner("Adam", "1/8"), BORIS], {"zmeneny_podiel": [_row(ADAM_2, ["1/2", "1/8"])]}),
], ids=["first-gone", "second-gone", "entry-added", "person-gone", "same-shares", "share-changed", "joined", "one-entry"])
def test_every_entry_of_a_person_is_compared(old, new, expected):
    out = changes(_owned(*old), _owned(*new, newer=True))
    assert out["bez_zmien"] is False and out["vlastnici"] == expected and "mimo_porovnania" not in out


@pytest.mark.parametrize("partial", [False, True])
def test_order_of_entries_is_not_a_change(partial):
    spaced = {**ADAM_4, "podiel": "1 / 4"}
    out = changes(_owned(ADAM_2, ADAM_4, BORIS), _owned(spaced, BORIS, ADAM_2, newer=True, partial=partial))
    assert "vlastnici" not in out and "vlastnici" not in out.get("mimo_porovnania", {})
    assert out["bez_zmien"] is (None if partial else True)


@pytest.mark.parametrize("shown", [ADAM_2, ADAM_4], ids=["first", "second"])
def test_entry_missing_from_a_partial_extract_is_not_compared(shown):
    full, part = (ADAM_2, ADAM_4, BORIS), (shown, BORIS)
    for old, new, side in ((_owned(*full), _owned(*part, newer=True, partial=True), "len_v_starsom"),
                           (_owned(*part, partial=True), _owned(*full, newer=True), "len_v_novsom")):
        out = changes(old, new)
        assert out["bez_zmien"] is None and "vlastnici" not in out
        assert out["mimo_porovnania"]["vlastnici"] == {side: {"pocet": 1}} and "FIKTÍVNY" not in str(out)


def test_entry_only_in_the_partial_extract_is_a_change():
    out = changes(_owned(ADAM_2, BORIS), _owned(ADAM_2, ADAM_4, newer=True, partial=True))
    assert out["bez_zmien"] is False and out["vlastnici"] == {"pribudli": [_row(ADAM_4, "1/4", 1, 2)]}
    assert out["mimo_porovnania"]["vlastnici"] == {"len_v_starsom": {"pocet": 1}}  # Boris


def test_two_flats_of_one_person_are_not_entries_of_one_owner():
    flats = [_owner("Adam", "1/1", jednotka={"druh": "byt", "vchod": "1", "cislo": str(n)}) for n in (1, 2)]
    out = changes(_owned(*flats), _owned(flats[1], newer=True))
    assert out["vlastnici"] == {"ubudli": [flats[0]]}  # without the number of entries


# --- a seal under a person entered more than once; every owner list below is numbered from 1

ADAM_8, JOINT = _owner("Adam", "1/8"), [_owner(n, "1/2", bsm=True) for n in ("Adam", "Eva")]


def _seal(number: int, **extra) -> dict:
    return {"konanie": "V-1/2000", "register": "V", "druh_listiny": "Kúpna zmluva",
            "tyka_sa": {"druh": "vlastnik", "poradie": number}, **extra}


def _seals_of(old: list, was: int | None, new: list, now: int | None, partial: bool = False) -> tuple[dict, dict]:
    """The LV with a seal under owner no. `was`, then under no. `now` -> (all changes, those of seals without the note
    on what `ubudli` means)."""
    a, b = _owned(*old), _owned(*new, newer=True, partial=partial)
    for d, n in ((a, was), (b, now)):
        d["plomby"] = [{**_seal(n), "stav": "read"}] if n else []
    out = changes(a, b)
    assert "FIKTÍVNY" not in str(out.get("plomby")) + str(out.get("mimo_porovnania"))
    return out, {k: v for k, v in out.get("plomby", {}).items() if k != "poznamka"}


@pytest.mark.parametrize("old, was, new, now", [
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_4, ADAM_2, BORIS], 1),
    ([ADAM_2, ADAM_4, BORIS], 1, [BORIS, ADAM_4, {**ADAM_2, "podiel": "1 / 2"}], 3),
    ([ADAM_4, ADAM_4, ADAM_2], 3, [ADAM_2, ADAM_4, ADAM_4], 1),  # this one has a share of its own
    ([ADAM_4, ADAM_4, BORIS], 2, [ADAM_4, ADAM_4, BORIS], 2),
    ([ADAM_2, BORIS], 1, [BORIS, ADAM_2], 2),
], ids=["order", "order-and-spaces", "own-share", "same-shares-same-number", "one-entry"])
def test_seal_that_stayed_under_its_entry_is_not_a_change(old, was, new, now):
    out, seals = _seals_of(old, was, new, now)
    assert out["bez_zmien"] is True and not seals


@pytest.mark.parametrize("old, was, new, now, owners", [
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_4, BORIS], 1, {"ubudli"}),
    ([ADAM_4, BORIS], 1, [ADAM_2, ADAM_4, BORIS], 2, {"pribudli"}),
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_8, ADAM_2, BORIS], 1, {"zmeneny_podiel"}),
    ([ADAM_2, BORIS], 1, [BORIS, ADAM_8], 2, {"zmeneny_podiel"}),
    ([ADAM_2, BORIS], 1, [ADAM_4, ADAM_8, BORIS], 1, {"pribudli", "ubudli"}),  # not known which is the old one: number
    ([ADAM_2, ADAM_4], 2, [ADAM_8, _owner("Adam", "3/4"), ADAM_4], 3, {"pribudli", "ubudli"}),
], ids=["entry-gone", "entry-added", "share-changed", "one-entry-share-changed", "split", "other-entry-split"])
def test_change_of_the_entries_is_not_a_change_of_the_seal(old, was, new, now, owners):
    out, seals = _seals_of(old, was, new, now)
    assert out["bez_zmien"] is False and out["vlastnici"].keys() == owners and "plomby" not in out


@pytest.mark.parametrize("old, was, new, now", [
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_2, ADAM_4, BORIS], None),
    ([ADAM_2, ADAM_4, BORIS], None, [ADAM_2, ADAM_4, BORIS], 2),
    ([ADAM_2, ADAM_4, BORIS], 1, [ADAM_2, ADAM_4, BORIS], 2),
    ([ADAM_2, ADAM_4, BORIS], 1, [ADAM_4, ADAM_2, BORIS], 1),  # the number stayed, the entry did not
    ([ADAM_2, ADAM_2, ADAM_4, ADAM_4], 1, [ADAM_4, ADAM_4, ADAM_2, ADAM_2], 1),
    ([ADAM_4, ADAM_4, BORIS], 1, [ADAM_4, ADAM_4, BORIS], 3),
    ([ADAM_4, ADAM_4, BORIS], 2, [ADAM_4, ADAM_4, BORIS], None),  # the newer one has no such proceeding at all
    ([ADAM_2, BORIS], 1, [ADAM_2, BORIS], 2),
], ids=["gone", "new", "other-entry", "other-entry-same-number", "other-pair", "other-person", "gone-same-shares",
        "one-entry"])
def test_seal_that_is_gone_or_under_another_entry_is_a_change(old, was, new, now):
    out, seals = _seals_of(old, was, new, now)
    assert out["bez_zmien"] is False and "vlastnici" not in out
    assert seals == {k: [_seal(n)] for k, n in (("pribudli", now), ("ubudli", was)) if n}


@pytest.mark.parametrize("old, new", [([ADAM_2, ADAM_4, ADAM_4], [ADAM_4]), ([ADAM_4], [ADAM_2, ADAM_4, ADAM_4])],
                         ids=["entries-gone", "entries-added"])
def test_same_number_of_an_entry_with_another_share_is_another_seal(old, new):
    assert _seals_of(old, 1, new, 1)[1] == {"pribudli": [_seal(1)], "ubudli": [_seal(1)]}


def test_note_is_only_for_the_same_proceeding():
    old, new = _owned(ADAM_4, ADAM_4), _owned(ADAM_4, ADAM_4, newer=True)
    old["plomby"], new["plomby"] = [{**_seal(1), "stav": "read"}], [{**_seal(2, konanie="V-2/2000"), "stav": "read"}]
    out = changes(old, new)["plomby"]
    assert out["ubudli"] == [_seal(1)] and out["pribudli"] == [_seal(2, konanie="V-2/2000")]


@pytest.mark.parametrize("old, was, new, now, same", [
    ([ADAM_4, ADAM_4, BORIS], 1, [ADAM_4, ADAM_4, BORIS], 2, None),
    ([ADAM_4, ADAM_4, BORIS], 2, [BORIS, ADAM_4, ADAM_4], 3, None),
    ([ADAM_4, ADAM_4, BORIS], 2, [ADAM_4, BORIS], 1, False),  # here the owners changed
    ([ADAM_4, BORIS], 1, [ADAM_4, ADAM_4, BORIS], 2, False),
    ([ADAM_2, BORIS], 1, [ADAM_4, ADAM_8, BORIS], 2, False),
], ids=["same-shares", "moved-down", "one-of-them-gone", "another-added", "split"])
def test_entries_the_share_does_not_tell_apart_go_by_number_with_a_note(old, was, new, now, same):
    out, seals = _seals_of(old, was, new, now)
    assert out["bez_zmien"] is same and ("vlastnici" in out) is (same is False) and seals.keys() == {"pribudli", "ubudli"}
    for side, number in (("ubudli", was), ("pribudli", now)):
        (seal,) = seals[side]
        assert "may be only a moved number" in seal.pop("poznamka") and seal == _seal(number)


V1, V2 = "V-1/2000", "V-2/2000"


@pytest.mark.parametrize("was, now, same", [
    ([(V1, 1)], [(V1, 2)], None),
    ([(V1, 1), (V2, 1)], [(V1, 2), (V2, 2)], None),
    ([(V1, 1)], [(V1, 2), (V2, 3)], False),  # another proceeding
    ([(V1, 1), (V2, 3)], [(V1, 2)], False),
    ([(V1, 1), (V1, 2)], [(V1, 3)], False),  # one of the two is gone whatever the numbers
    ([(V1, 3)], [(V1, 1), (V1, 2)], False),
], ids=["only-the-number", "two-proceedings", "and-a-new-one", "and-one-gone", "one-of-two-gone", "second-added"])
def test_seal_that_may_only_have_another_number_is_not_known_to_be_a_change(was, now, same):
    def lv(seals: list, newer: bool) -> dict:
        d = _owned(ADAM_4, ADAM_4, ADAM_4, newer=newer)
        return {**d, "plomby": [{**_seal(n, konanie=k), "stav": "read"} for k, n in seals]}
    old, new = lv(was, False), lv(now, True)
    out = changes(old, new)
    assert out["bez_zmien"] is same and "vlastnici" not in out and "plomby_neporovnane" not in out
    assert any("poznamka" in s for s in out["plomby"]["pribudli"])
    new["cast_a"][0]["vymera_m2"] += 1
    assert changes(old, new)["bez_zmien"] is False


def test_seal_with_a_moved_number_in_a_partial_extract():
    """It shows one of the two sealed entries, now as no. 1."""
    old, new = _owned(BORIS, ADAM_4, ADAM_4), _owned(ADAM_4, newer=True, partial=True)
    old["plomby"], new["plomby"] = [{**_seal(n), "stav": "read"} for n in (2, 3)], [{**_seal(1), "stav": "read"}]
    out = changes(old, new)
    assert out["bez_zmien"] is None and out["mimo_porovnania"]["plomby"]["len_v_starsom"]["pocet"] == 2
    assert out["plomby"].keys() == {"pribudli"} and "poznamka" in out["plomby"]["pribudli"][0]


def test_spouses_with_a_joint_share_and_one_of_them_with_another():
    def lv(*groups: list, sealed: int, newer: bool = False) -> dict:
        d = _owned(newer=newer)
        d["cast_b"]["vlastnici"] = [{**o, "poradie": n} for n, group in enumerate(groups, 1) for o in group]
        return {**d, "plomby": [{**_seal(sealed), "stav": "read"}]}
    old = lv(JOINT, [ADAM_4], sealed=1)
    assert changes(old, lv([ADAM_4], JOINT, sealed=2, newer=True))["bez_zmien"] is True
    out = changes(old, lv([ADAM_4], JOINT, sealed=1, newer=True))
    assert out["plomby"]["ubudli"] == out["plomby"]["pribudli"] == [_seal(1)]
    for sealed in (1, 2):  # under one of the spouses only
        out = changes(old, lv(JOINT[:1], JOINT[1:], [ADAM_4], sealed=sealed, newer=True))
        assert out["plomby"]["ubudli"] == [_seal(1)] and out["plomby"]["pribudli"] == [_seal(sealed)]


@pytest.mark.parametrize("old, was, shown, aside", [
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_2], True),
    ([ADAM_2, ADAM_4, BORIS], 2, [ADAM_4], False),
    ([ADAM_4, ADAM_4, BORIS], 2, [ADAM_4], True),  # not known which of the two it shows
    ([ADAM_4, ADAM_4, BORIS], 2, [ADAM_4, ADAM_4], False),
    ([ADAM_2, BORIS], 1, [BORIS], True),
    ([ADAM_2, BORIS], 1, [ADAM_8], False),
], ids=["not-shown", "shown", "one-of-two", "both-shown", "person-not-shown", "one-entry-shown"])
def test_seal_of_an_entry_a_partial_extract_does_not_show_is_not_gone(old, was, shown, aside):
    out, seals = _seals_of(old, was, shown, None, partial=True)
    assert seals == ({} if aside else {"ubudli": [_seal(was)]})
    assert out["mimo_porovnania"].get("plomby") == ({"len_v_starsom": {"pocet": 1, "zoznam": [_seal(was)]}} if aside else None)


def test_long_list_of_parcels_aside_is_cut_but_counted():
    full = _extract()
    full["cast_a"] += [{"register": "C", "cislo": str(n), "vymera_m2": 1} for n in range(1, 41)]
    side = changes(full, _selected(_newer(full), "507"))["mimo_porovnania"]["parcely"]["len_v_starsom"]
    assert side["pocet"] == 65 and len(side["zoznam"]) == MAX_ASIDE


def test_preview_without_all_units_does_not_lose_owners():
    old = parse_page((FIX / "lv_nahlad_byty_anon.html").read_bytes())
    new = copy.deepcopy(old)
    new["hlavicka"]["Údaje platné k"] = "1.12.2026 18:00:00"
    new["uplnost"]["rozsah"], new["jednotky_poznamka"] = "partial", "not all units"
    new["cast_b"]["vlastnici"].pop()
    new["cast_a"].append({"register": "C", "cislo": "9999", "vymera_m2": 1})
    out = changes(old, new)
    assert "vlastnici" not in out and out["mimo_porovnania"] == {"vlastnici": {"len_v_starsom": {"pocet": 1}}}
    assert out["ciastocne_porovnanie"].startswith("the newer document does not show all units: what")
    assert out["parcely"]["pribudli"] == ["C 9999"] and out["bez_zmien"] is False  # part A of a preview is whole


@pytest.mark.anyio
async def test_import_of_a_partial_extract_says_so(tmp_path):
    server = _offline(tmp_path)
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    await _call(server, "kataster_lv_import", {"html": original})
    out = await _call(server, "kataster_lv_import", {"html": original.replace("VÝPIS Z LISTU", "ČIASTOČNÝ VÝPIS Z LISTU")})
    assert out["data"]["zmeny"]["bez_zmien"] is None and "partial extract" in out["data"]["zmeny"]["ciastocne_porovnanie"]


@pytest.mark.anyio
async def test_second_import_reports_changes_and_watch_guide(tmp_path):
    server = _offline(tmp_path)
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    first = await _call(server, "kataster_lv_import", {"html": original})
    assert "zmeny" not in first["data"]
    newer = original.replace("6.10.2026 18:00:00", "7.10.2026 18:00:00").replace(">1286<", ">1290<")
    assert newer.count("7.10.2026 18:00:00") and ">1290<" in newer
    out = (await _call(server, "kataster_lv_import", {"html": newer}))["data"]
    assert out["zmeny"]["parcely"]["zmenene"][0]["vymera_m2"] == [1286, 1290]
    assert navod.WATCH_URL in " ".join(out["sledovanie_zmien"])


@pytest.mark.anyio
async def test_two_files_in_one_call_are_compared(tmp_path):
    server = _offline(tmp_path)
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    a, b = tmp_path / "a.html", tmp_path / "b.html"
    a.write_text(original, encoding="utf-8")
    b.write_text(original.replace("6.10.2026 18:00:00", "7.10.2026 18:00:00"), encoding="utf-8")
    out = (await _call(server, "kataster_lv_import", {"paths": [str(a), str(b)]}))["data"]
    assert out["lv"][0]["zmeny"]["bez_zmien"] is True


@pytest.mark.anyio
async def test_lv_url_carries_watch_guide(tmp_path):
    server = _offline(tmp_path)
    out = (await _call(server, "kataster_lv", {"ku": "871541", "lv": "1"}))["data"]
    assert "Sledovanie zmien na LV" in " ".join(out["sledovanie_zmien"])
