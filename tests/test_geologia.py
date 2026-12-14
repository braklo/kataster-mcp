"""Layer geologia offline: real ŠGÚDŠ identify answers (fixtures, personal fields removed)."""

import json
import re
from pathlib import Path

import pytest
from shapely.geometry import box, shape

from kataster_mcp.sources import geologia
from kataster_mcp.sources.layers import Target

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / f"sgudds_{name}.json").read_text(encoding="utf-8"))


class Http:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    async def get_json(self, url, params=None):
        service = re.search(r"WebServices/(\w+)/MapServer/identify", url).group(1)
        self.calls.append((service, params["layers"], params["returnGeometry"]))
        return self.answers[service]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _e503():
    f = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))["features"][0]
    rp = f["properties"]["referencePoint"]["coordinates"]
    return Target(lat=rp[1], lon=rp[0], geom=shape(f["geometry"]), vymera_m2=1286, register="E", cislo="503",
                  ku_kod="871541")


def _box(b):
    g = box(*b)
    return Target(lat=g.centroid.y, lon=g.centroid.x, geom=g, vymera_m2=10000, register="C", cislo="1", ku_kod="000000")


@pytest.mark.anyio
async def test_e503_only_radon_four_services_one_request_each():
    http = Http({s: _load(f"{s.lower()}_e503") for s in ("SD", "RADON", "LOZISKA", "SBD")})
    out = await geologia.geologia(http, _e503())
    assert [c[0] for c in http.calls] == ["SD", "RADON", "LOZISKA", "SBD"]
    assert http.calls[0][2] == "true" and http.calls[2][1] == geologia.DEPOSIT_LAYERS
    assert out["radonove_riziko"] == ["stredné"]
    assert out["svahove_deformacie"] == [] and out["loziska"] == [] and out["v_dobyvacom_priestore"] is False
    assert "nie že riziko nie je" in out["poznamka"] and "ŠGÚDŠ" in out["copyright"]


@pytest.mark.anyio
async def test_landslide_with_share_and_no_personal_fields():
    empty = {"results": []}
    http = Http({"SD": _load("sd_vkubin_box"), "RADON": empty, "LOZISKA": empty, "SBD": empty})
    out = await geologia.geologia(http, _box((19.312, 49.179, 19.318, 49.181)))
    sd = out["svahove_deformacie"]
    assert len(sd) == 1 and sd[0]["typ"] == "Zosuvy" and 0 < sd[0]["podiel"] <= 1
    assert "Spracoval" not in json.dumps(_load("sd_vkubin_box"), ensure_ascii=False)


@pytest.mark.anyio
async def test_mining_area_handlova():
    empty = {"results": []}
    http = Http({"SD": empty, "RADON": empty, "LOZISKA": _load("loziska_handlova_box"), "SBD": empty})
    out = await geologia.geologia(http, _box((18.700, 48.715, 18.705, 48.718)))
    assert out["v_dobyvacom_priestore"] is True
    assert {d["vrstva"] for d in out["loziska"]} == {"Výhradné ložiská - CHLÚ", "Výhradné ložiská - DP"}
    assert any(d.get("dobyvaci_priestor") == "Handlová" for d in out["loziska"])


@pytest.mark.anyio
async def test_service_error_is_unavailable():
    from kataster_mcp.envelope import KatasterError

    err = {"error": {"code": 500, "message": "Service WebServices/SD/MapServer not started"}}
    with pytest.raises(KatasterError, match="not started"):
        await geologia.geologia(Http({"SD": err}), _e503())
