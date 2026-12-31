"""Parcels with the same register and number on one LV: the original k.ú. tells them apart. Synthetic, no network."""

import copy
from itertools import combinations_with_replacement, permutations, product

import pytest

from kataster_mcp.lv import changes
from kataster_mcp.parsers.lv import parse_lv
from test_osoba import _offline
from test_plomba import HTML, NEWER, _at, _import

OLD, NEW = "8.10.2026 18:00:00", "9.10.2026 18:00:00"
H, D, X = "Horná Ves", "Dolná Ves", "Iná Ves"
BASE = parse_lv(HTML)
ROW = next(r for r in BASE["cast_a"] if r["cislo"] == "507")
SAID = "E 507: more parcels of the LV have this register and number"
CHANGED = SAID + "; they changed, but it cannot be told which of those in `mimo_porovnania` the change concerns"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _doc(rows, date: str, partial: bool = False, legend: dict | None = None) -> dict:
    """The LV with the parcels E 507 given as (original k.ú., area[, land type])."""
    d = copy.deepcopy(BASE)
    d["cast_a"] = [r for r in d["cast_a"] if r["cislo"] != "507"] + [
        {**ROW, "povodne_ku": unit, "vymera_m2": area, **({"druh_pozemku": kind[0]} if kind else {})}
        for unit, area, *kind in rows]
    d["hlavicka"]["Údaje platné k"] = date
    if partial:
        d["uplnost"]["rozsah"] = "partial"
    if legend:
        d["legenda"]["povodne_ku"] = legend
    return d


def _of(old, new, partial=(False, False), legends=(None, None)) -> dict:
    return changes(_doc(old, OLD, partial[0], legends[0]), _doc(new, NEW, partial[1], legends[1]))


def _names(unit: str) -> str:
    return f"E 507 (pôvodné k.ú. {unit})"


@pytest.mark.parametrize("units", [(H, D, X), ("", D, X), ("", "", "")])
def test_nothing_changed_whatever_the_order_of_rows(units):
    rows = [(u, 100 * n) for n, u in enumerate(units, 1)]
    for several in (rows[:2], rows):
        for order in permutations(several):
            out = _of(several, order)
            assert out["bez_zmien"] is True
            assert not {"parcely", "mimo_porovnania", "ciastocne_porovnanie"} & out.keys()
    kinds = [("", 100, "Orná pôda"), ("", 100, "Ostatná plocha")]
    assert _of(kinds, kinds[::-1])["bez_zmien"] is True
    # the rows of one original k.ú. belong together, so the row without it is the one left
    assert _of([(H, 100), (D, 100), (D, 100)], [("", 100), (D, 100), (D, 100)])["bez_zmien"] is True


@pytest.mark.parametrize("old, new, expected", [
    ([(H, 100), (D, 200)], [(D, 200)], {"ubudli": [_names(H)]}),
    ([(H, 100), (D, 200)], [(H, 100)], {"ubudli": [_names(D)]}),
    ([(H, 100), (D, 100)], [(D, 100)], {"ubudli": [_names(H)]}),
    ([(H, 100)], [(D, 200), (H, 100)], {"pribudli": [_names(D)]}),
    ([(H, 100), (D, 200), (X, 300)], [(X, 300), (H, 100)], {"ubudli": [_names(D)]}),
    ([(H, 100), (D, 200)], [(H, 150), (D, 200)], {"zmenene": [{"parcela": _names(H), "vymera_m2": [100, 150]}]}),
    ([(H, 100), (D, 200)], [(H, 200), (D, 100)], {"zmenene": [{"parcela": _names(D), "vymera_m2": [200, 100]},
                                                              {"parcela": _names(H), "vymera_m2": [100, 200]}]}),
    ([(H, 100), (D, 200)], [(D, 250)],
     {"ubudli": [_names(H)], "zmenene": [{"parcela": _names(D), "vymera_m2": [200, 250]}]}),
    ([("", 100), (D, 200)], [(D, 200)], {"ubudli": ["E 507 (100 m²)"]}),
    ([("", 100), (D, 200)], [("", 200)],
     {"ubudli": [_names(D)], "zmenene": [{"parcela": "E 507", "vymera_m2": [100, 200]}]}),
    ([("", 100), ("", 200)], [("", 200)], {"ubudli": ["E 507 (100 m²)"]}),
    ([("", 100), ("", 100)], [("", 100)], {"ubudli": ["E 507 (100 m²)"]}),
    ([("", 100), ("", 200)], [("", 200), ("", 300), ("", 100)], {"pribudli": ["E 507 (300 m²)"]}),
    ([("", 100), ("", 200)], [("", 200), ("", 150)], {"zmenene": [{"parcela": "E 507", "vymera_m2": [100, 150]}]}),
    ([("", 100, "Orná pôda"), ("", 200)], [("", 200), ("", 100, "Ostatná plocha")],
     {"zmenene": [{"parcela": "E 507 (100 m²)", "druh_pozemku": ["Orná pôda", "Ostatná plocha"]}]}),
    # once in both documents, but of another original k.ú.: another parcel
    ([(H, 100)], [(D, 100)], {"pribudli": [_names(D)], "ubudli": [_names(H)]}),
    # what is unknown in one of the documents is no difference, and the area tells the rows apart
    ([(H, 100), (D, 200)], [("", 200)], {"ubudli": [_names(H)]}),
    # the same area: it is not known which of them the row left is
    ([(H, 100), (D, 100)], [("", 100)], {"ubudli": ["E 507 (100 m²)"]}),
    ([("", None), ("", 200)], [("", 200)], {"ubudli": ["E 507"]}),
    # the same original k.ú. more than once
    ([(H, 200)], [(H, 100), (H, 200)], {"pribudli": [_names(H)]}),
    ([(H, 100), (H, 200)], [(H, 200)], {"ubudli": [_names(H)]}),
    ([("", 100), ("", 100), (D, 100), (D, 100)], [("", 100), ("", 100), (D, 100)], {"ubudli": [_names(D)]}),
])
def test_what_changed(old, new, expected):
    for a, b in product(permutations(old), permutations(new)):
        out = _of(a, b)
        assert out["parcely"] == expected
        assert out["bez_zmien"] is False
        assert not {"mimo_porovnania", "ciastocne_porovnanie"} & out.keys()


def test_a_parcel_that_is_there_once_is_compared_as_before():
    assert _of([("", 100)], [("", 150)])["parcely"] == {"zmenene": [{"parcela": "E 507", "vymera_m2": [100, 150]}]}
    assert _of([(H, 100)], [(H, 150)])["parcely"] == {"zmenene": [{"parcela": "E 507", "vymera_m2": [100, 150]}]}
    assert _of([(H, 100)], [("", 150)])["parcely"] == {"zmenene": [{"parcela": "E 507", "vymera_m2": [100, 150]}]}
    assert _of([(H, 100)], [("", 100)])["bez_zmien"] is True
    assert _of([(H, 100)], [])["parcely"] == {"ubudli": ["E 507"]}
    for unit in ("", H):
        out = _of([(unit, 100)], [("", 150)], (False, True))
        assert out["parcely"] == {"zmenene": [{"parcela": "E 507", "vymera_m2": [100, 150]}]}


@pytest.mark.parametrize("old, new, older, newer", [
    ([("", 100), ("", 200)], [("", 150), ("", 250)],
     ["E 507 (100 m²)", "E 507 (200 m²)"], ["E 507 (150 m²)", "E 507 (250 m²)"]),
    ([("", 100), ("", 200)], [("", 250)], ["E 507 (100 m²)", "E 507 (200 m²)"], ["E 507 (250 m²)"]),
    ([("", 300), ("", 100)], [("", 300), ("", 150), ("", 250)], ["E 507 (100 m²)"], ["E 507 (150 m²)", "E 507 (250 m²)"]),
])
def test_what_cannot_be_paired_is_a_change_of_an_unknown_one(old, new, older, newer):
    out = _of(old, new)
    assert out["bez_zmien"] is False
    assert "parcely" not in out
    assert out["mimo_porovnania"]["parcely"] == {"len_v_starsom": {"pocet": len(older), "zoznam": older},
                                                 "len_v_novsom": {"pocet": len(newer), "zoznam": newer}}
    assert out["ciastocne_porovnanie"] == CHANGED


def test_a_certain_change_elsewhere_stays_a_change():
    old, new = _doc([("", 100), ("", 200)], OLD), _doc([("", 150), ("", 250)], NEW)
    new["cast_a"][0]["vymera_m2"] += 1
    out = changes(old, new)
    assert out["bez_zmien"] is False and len(out["parcely"]["zmenene"]) == 1
    assert out["ciastocne_porovnanie"] == CHANGED


@pytest.mark.parametrize("partial", [(False, True), (True, False), (True, True)])
def test_a_partial_extract_does_not_say_that_one_of_them_is_gone(partial):
    out = _of([(H, 100), (D, 200)], [(D, 200)], partial)
    assert out["bez_zmien"] is None and "parcely" not in out
    assert out["mimo_porovnania"]["parcely"] == {"len_v_starsom": {"pocet": 1, "zoznam": [_names(H)]}}
    parcels = len(BASE["cast_a"])
    assert f"only the parcels in both documents ({parcels}) were compared" in out["ciastocne_porovnanie"]
    assert SAID not in out["ciastocne_porovnanie"]
    # the original k.ú. pairs them also here
    out = _of([(H, 100), (D, 200)], [(D, 250)], partial)
    assert out["parcely"] == {"zmenene": [{"parcela": _names(D), "vymera_m2": [200, 250]}]}
    # without it the row left may be one that the other document does not show
    out = _of([("", 100), ("", 200)], [("", 200), ("", 250)], partial)
    assert out["bez_zmien"] is None and "parcely" not in out
    assert SAID in out["ciastocne_porovnanie"] and "partial extract" in out["ciastocne_porovnanie"]
    assert "they changed" not in out["ciastocne_porovnanie"]
    # not even when none of the rows is the same
    out = _of([("", 100), ("", 200)], [("", 150), ("", 250)], partial)
    assert out["bez_zmien"] is None and "parcely" not in out and "they changed" not in out["ciastocne_porovnanie"]


def test_part_a_of_a_preview_is_whole_even_when_its_units_are_not():
    old, new = _doc([("", 100), ("", 200)], OLD, True), _doc([("", 150), ("", 250)], NEW, True)
    for d in (old, new):
        d["zdroj_typ"] = "nahlad_lv"
    out = changes(old, new)
    assert out["bez_zmien"] is False and CHANGED in out["ciastocne_porovnanie"]


def test_the_original_unit_as_a_code_or_by_the_legend():
    legend, other = {"1": H, "2": D}, {"1": D, "2": H}
    changed = {"zmenene": [{"parcela": _names(D), "vymera_m2": [200, 250]}]}
    assert _of([(H, 100), ("2", 200)], [("1", 100), (D, 250)], legends=(legend, legend))["parcely"] == changed
    # the names go before the codes, which may be numbered in each document anew
    assert _of([("1", 100), ("2", 200)], [("2", 100), ("1", 200)], legends=(legend, other))["bez_zmien"] is True
    # one of the documents without a legend: by the codes
    out = _of([("1", 100), ("2", 100)], [("2", 100)], legends=(legend, None))
    assert out["parcely"] == {"ubudli": [_names("1")]}
    # a code against a name: not known, so by the area
    assert _of([("1", 100), ("2", 200)], [(H, 200), (D, 100)])["bez_zmien"] is True
    assert _of([(H, 100), (D, 200)], [("horná  VES", 100), (D, 200)])["bez_zmien"] is True


def test_no_small_set_of_parcels_is_reported_wrongly():
    """The rules are computed here, not by the code under test."""
    kinds = [(u, a) for u in ("", H, D) for a in (100, 200)]
    sets = [c for n in range(3) for c in combinations_with_replacement(kinds, n)]
    for old, new in product(sets, sets):
        out = _of(old, new)
        listed = out.get("parcely", {})
        if sorted(old) == sorted(new):
            assert out["bez_zmien"] is True
        if len(old) != len(new) or sorted(a for _, a in old) != sorted(a for _, a in new):
            assert out["bez_zmien"] is not True, (old, new)
        assert out["bez_zmien"] is not None, (old, new)
        if "mimo_porovnania" not in out:
            assert len(listed.get("pribudli", [])) - len(listed.get("ubudli", [])) == len(new) - len(old), (old, new)
        assert _of(old, new, (False, True))["bez_zmien"] is not True


ROW_507 = HTML[HTML.rindex("<tr>", 0, HTML.index(">507<")):HTML.index("</tr>", HTML.index(">507<")) + len("</tr>")]


def _page(*units: str) -> str:
    """The extract as HTML with one row of 507 per original k.ú. and its legend."""
    empty = 'class="black10Bold"></td>'
    assert ROW_507.count(empty) == 1 and ROW_507.count(">4720<") == 1
    rows = "".join(ROW_507.replace(empty, f'class="black10Bold">{u}</td>').replace(">4720<", f">{4720 + int(u or 0)}<")
                   for u in units)
    legend = HTML.index("<tr>", HTML.index("Legenda"))
    page = (HTML[:legend] + '<tr><td colspan="2" class="black10"> Pôvodné katastrálne územie</td></tr>'
            + "".join(f'<tr><td class="black10">{c}</td><td class="black10">{n}</td></tr>' for c, n in (("1", H), ("2", D)))
            + HTML[legend:])
    return page.replace(ROW_507, rows)


@pytest.mark.anyio
async def test_import_says_which_of_them_is_gone(tmp_path):
    parsed = [r["povodne_ku"] for r in parse_lv(_page("1", "2"))["cast_a"] if r["cislo"] == "507"]
    assert parsed == [H, D]
    s = _offline(tmp_path)
    await _import(s, _page("1", "2"))
    out = await _import(s, _at(_page("2"), NEWER))
    assert out["data"]["zmeny"]["parcely"] == {"ubudli": [_names(H)]}
    assert out["data"]["zmeny"]["bez_zmien"] is False
