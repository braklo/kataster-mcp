"""Verify the portable QGIS archive through the map tool, with offline geometry."""

import json
from pathlib import Path
from urllib.parse import parse_qs
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kataster_mcp import render
from test_core import _call
from test_mapa import _server

PARCELS = [{"ku": "871541", "cislo": "E 503"}]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("background", ["orto+kn", "kn", "orto", "osm"])
async def test_portable_project(tmp_path, background):
    requests = []
    mcp = _server(tmp_path, requests)
    result = await _call(mcp, "kataster_mapa", {
        "parcely": PARCELS, "format": ["qgis", "geojson"], "podklad": background,
        "qgis_vrstvy": ["dmr", "ochrana", "dmr"], "popisky": False, "out_dir": str(tmp_path),
    })
    data = result["data"]
    assert len(requests) == 1 and "cp_uo" in requests[0].url.path
    assert not any(data["podklad_dotazy"].values())
    path = Path(data["subory"]["qgis"])
    assert path.suffix == ".zip"
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == {"kataster.qgs", "parcely.geojson", "ZDROJE.txt"}
        project = ET.fromstring(archive.read("kataster.qgs"))
        sources = archive.read("ZDROJE.txt").decode()
        assert archive.read("parcely.geojson").decode() == Path(data["subory"]["geojson"]).read_text(encoding="utf-8")
        features = json.loads(archive.read("parcely.geojson"))["features"]
    assert features[0]["geometry"]["type"] in {"Polygon", "MultiPolygon"}
    assert set(features[0]["properties"]) == {"ku_kod", "ku_nazov", "cislo", "register", "oznacenie", "vymera_m2"}
    layers = {layer.findtext("id").split("_")[0]: layer for layer in project.findall("projectlayers/maplayer")}
    assert set(layers) == {"parcely", "orto", "kn", "dmr", "ochrana"} | ({"osm"} if background == "osm" else set())
    assert layers["parcely"].findtext("datasource") == "./parcely.geojson"
    assert layers["parcely"].get("labelsEnabled") == "0"
    assert project.findtext("projectCrs/spatialrefsys/authid") == "EPSG:4326"
    assert project.find("ProjectViewSettings/DefaultViewExtent").get("xmin")
    tree = project.findall("layer-tree-group/layer-tree-layer")
    assert tree[0].get("id") == layers["parcely"].findtext("id")
    assert {n.get("id").split("_")[0] for n in tree if n.get("checked") == "Qt::Checked"} == {"parcely", *background.split("+")}
    for name in ("kn", "orto", "dmr", "ochrana"):
        uri = parse_qs(layers[name].findtext("datasource"), keep_blank_values=True)
        assert uri["crs"] == ["EPSG:4326"] and uri["url"][0].startswith("https://")
        assert len(uri["layers"]) == len(uri["styles"]) and uri["url"][0] in sources
    assert parse_qs(layers["kn"].findtext("datasource"))["layers"] == render.KN_LAYERS.split(",")


@pytest.mark.anyio
@pytest.mark.parametrize("options", [
    {"format": ["html", "qgis"], "cyklus": "2017-2019"},
    {"format": ["geojson"], "qgis_vrstvy": ["ochrana"]},
    {"format": ["qgis"], "qgis_vrstvy": ["invalid"]},
])
async def test_invalid_options_make_no_requests(tmp_path, options):
    requests = []
    mcp = _server(tmp_path, requests)
    with pytest.raises(ToolError):
        await mcp.call_tool("kataster_mapa", {"parcely": PARCELS, **options})
    assert not requests
