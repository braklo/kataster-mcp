"""kataster_sprava offline: layer results of E 503 captured live (no personal data), inner tool calls faked."""

import json
import os
import stat
from pathlib import Path

import pytest

from kataster_mcp import sprava
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from test_core import FIX

FIXT = json.loads((FIX / "sprava_vrstvy_e503.json").read_text(encoding="utf-8"))
PARCEL = {**FIXT["parcela"], "referencny_bod": {"lat": 49.17938831, "lon": 19.31608047}}
OWNERS = {"lv": "1926", "druh_pozemku": "Trvalý trávny porast",
          "vlastnici": [{"meno": "FIKTÍVNY Vlastník", "podiel": "1/1"}]}


class Res:
    def __init__(self, data):
        self.structured_content = {"data": data, "zdroje": [{"id": "x", "url": "u", "oficialny": True, "z_cache": True,
                                                              "cas": "2026-12-13T12:00:00+01:00"}], "varovania": []}


def _server(tmp_path, calls, map_fails=False):
    s = create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l")
    real = s.call_tool

    async def fake(name, args):
        if name == "kataster_sprava":
            return await real(name, args)
        calls.append(name)
        if name == "kataster_parcela":
            return Res(PARCEL)
        if name == "kataster_vrstvy":
            assert args["vrstvy"] == sprava.LAYERS
            return Res({"vrstvy": FIXT["vrstvy"]})
        if name == "kataster_mapa":
            if map_fails:
                raise RuntimeError('{"chyba": {"typ": "unavailable", "sprava": "WMS down"}}')
            p = Path(args["out_dir"]) / "m.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"\x89PNG fake")
            return Res({"subory": {"png": str(p)}})
        if name == "kataster_vlastnici":
            return Res(OWNERS)
        raise AssertionError(name)

    s.call_tool = fake
    return s, real


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def _report(s, real, args):
    res = await real("kataster_sprava", args)
    return res.structured_content or json.loads(res.content[0].text)


def test_constraints_e503_failed_layer_is_unknown_and_pho_always_unknown():
    items = sprava.constraints(FIXT["vrstvy"])
    by = {}
    for i in items:
        by.setdefault(i["tema"], []).append(i)
    assert by["Ochrana prírody"][0]["stav"] == sprava.FOUND and "Chočské vrchy" in by["Ochrana prírody"][0]["text"]
    assert by["Ochranné pásma vedení a ciest"][0]["stav"] == sprava.UNKNOWN  # siete failed live (ZBGIS down)
    assert by["Ochranné pásmo vodného zdroja"][0]["stav"] == sprava.UNKNOWN
    assert by["Radónové riziko"][0]["text"] == "stredné"
    assert by["Pozemkové úpravy"][0]["stav"] == sprava.FOUND
    assert all(i["zdroj"] for i in items)


@pytest.mark.anyio
async def test_html_report_without_owners(tmp_path):
    calls = []
    s, real = _server(tmp_path, calls)
    out = await _report(s, real, {"ku": "871541", "cislo": "E 503"})
    d = out["data"]
    assert calls == ["kataster_parcela", "kataster_vrstvy", "kataster_mapa"]
    page = Path(d["subor"]).read_text(encoding="utf-8")
    assert "@page" in page and "size: A4" in page and "data:image/png;base64," in page
    assert "Nejde o výpis z listu vlastníctva" in page and "Ctrl+P" in page
    assert "dá sa stavať" not in page.lower() and "Vlastníci" not in page
    assert "_osobne-udaje" not in d["subor"] and "Ochranné pásma vedení a ciest" in d["nezistene"]
    assert "Druh pozemku" in page and sprava.UNKNOWN in page


def test_print_breaks_between_rows_and_repeats_the_table_head():
    """What a browser needs for a clean second page; the number of pages itself can only be checked by printing."""
    items = sprava.constraints(FIXT["vrstvy"])
    owners = {"vlastnici": [{"meno": "FIKTÍVNY Vlastník", "podiel": "1/1"}]}
    page = sprava.html("Parcela", [("Parcela", "E 503")], items, owners, [], "2026-12-27T12:00:00+01:00", b"png")
    css, body = page.split("</style>")
    assert "tr, li, footer { break-inside: avoid; }" in css and "h2 { break-after: avoid; }" in css
    assert "thead { display: table-header-group; break-inside: avoid; }" in css
    table = body[body.index('<table class="obm">'):]
    head, rest = table.split("</thead>")
    assert head.count("<tr>") == 1 and head.count("<th>") == 4 and "<td>" not in head
    rows, after = rest.split("</table>")
    assert rows.startswith("<tbody>") and rows.count("<tr>") == len(items) and "<th>" not in rows
    assert body.index('class="mapa"') < body.index('<table class="obm">')
    assert after.index("FIKTÍVNY") < after.index("<footer>") and after.rstrip().endswith("</footer>\n</body></html>")


@pytest.mark.anyio
async def test_markdown_with_owners_is_private_file(tmp_path):
    calls = []
    s, real = _server(tmp_path, calls, map_fails=True)
    out = await _report(s, real, {"ku": "871541", "cislo": "E 503", "format": "markdown", "vlastnici": True,
                                  "out_dir": str(tmp_path / "elsewhere")})
    d = out["data"]
    assert "kataster_vlastnici" in calls
    path = Path(d["subor"])
    assert path.name.endswith("_osobne-udaje.md") and path.parent == tmp_path / "d" / "spravy"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "FIKTÍVNY Vlastník" in d["text"] and "Trvalý trávny porast" in d["text"]
    assert any("Map not drawn" in w for w in out["varovania"]) and any("out_dir was ignored" in w for w in out["varovania"])


def test_failed_layer_reason_is_slovak_and_english_stays_for_the_model():
    en = ("VÚPOP soil portal (portal.vupop.sk) did not answer. Check your internet connection; if it works, the "
          "outage is on the provider's side and most likely temporary; try again later.")
    items = sprava.constraints({"bpej": {"chyba": {"typ": "unavailable", "sprava": en}}})
    item = next(i for i in items if i["tema"] == "Chránená pôda")
    assert item["stav"] == sprava.UNKNOWN and item["chyba"] == en
    assert item["text"].startswith("Zdroj neodpovedal (portal.vupop.sk)") and "Check" not in item["text"]
    assert sprava.reason({"typ": "unavailable", "sprava": "X (ags.geology.sk) did not answer. The error is on the "
                          "provider's side"}) == "Zdroj neodpovedal (ags.geology.sk), pravdepodobne výpadok u poskytovateľa."
    assert sprava.reason({"typ": "blocked", "sprava": "blocked"}).startswith("Zdroj dočasne obmedzil prístup")
    assert sprava.reason(None) == "Vrstva nebola dostupná."
    assert "nezistené" not in item["text"] and "(" not in sprava.reason({"typ": "limit_reached", "sprava": "x"})


def test_outside_built_up_area_explains_1990_boundary_and_land_use_plan():
    out = {"v_zastavanom_uzemi": False, "nazov": "mimo zastavaného územia obce"}
    rows = dict(sprava.facts(PARCEL, {"zastavane_uzemie": out}, None, None))
    assert rows["Umiestnenie"].startswith("mimo zastavaného územia obce. ")
    assert "1. 1. 1990" in rows["Umiestnenie"] and "200/2022" in rows["Umiestnenie"]
    inside = {"v_zastavanom_uzemi": True, "nazov": "v zastavanom území obce"}
    assert dict(sprava.facts(PARCEL, {"zastavane_uzemie": inside}, None, None))["Umiestnenie"] == "v zastavanom území obce"
    assert dict(sprava.facts(PARCEL, {}, None, None))["Umiestnenie"] == sprava.UNKNOWN
