"""A made-up cadastre for tests: square parcels in k.ú. 871541 with invented numbers, owners and LVs, answered in the
shapes of the INSPIRE WFS, ESKN identify and the ESKN parcel detail (taken from the anonymized fixtures)."""

import copy
import json
import math
import re
from dataclasses import dataclass

import httpx
from shapely.geometry import Point, box, mapping

from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import eskn
from test_core import FIX, FakeTime, _mock_http

_WFS = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
_IDENT = json.loads((FIX / "eskn_identify_e503.json").read_text(encoding="utf-8"))
_DETAIL = (FIX / "eskn_detail_e_anon.html").read_text(encoding="utf-8")
KU = "871541"
LAT, LON, SIDE = 49.18, 19.31, 0.0002


@dataclass(frozen=True)
class Parcel:
    register: str
    number: str
    place: float  # in sides from the origin to the east; 1 apart = a common boundary
    area: int
    id: int
    original: str = "0"  # code of the original k.ú.
    inside: str = "2"  # position code: 1 inside the built-up area, 2 outside

    @property
    def shape(self):
        x = LON + self.place * SIDE
        return box(x, LAT, x + SIDE, LAT + SIDE)

    @property
    def point(self) -> dict:
        c = self.shape.centroid
        return {"lat": round(c.y, 8), "lon": round(c.x, 8)}

    def wfs(self) -> dict:
        f = copy.deepcopy(_WFS["features"][0])
        ref = f"{KU}_{self.number}.{self.register}"
        f["properties"] |= {"label": self.number, "nationalCadastralReference": ref, "areaValue": {"value": self.area, "@uom": "m2"},
                            "referencePoint": {"type": "Point", "coordinates": [self.point["lon"], self.point["lat"]]}}
        f["geometry"] = json.loads(json.dumps(mapping(self.shape)))
        return f

    def identify(self) -> dict:
        west, south, east, north = self.shape.bounds
        (x0, y0), (x1, y1) = eskn.to_3857(south, west), eskn.to_3857(north, east)
        sides = {"XMIN": x0 - 5, "YMIN": y0 - 5, "XMAX": x1 + 5, "YMAX": y1 + 5}
        full = {"PARCEL_NUMBER_LABEL": self.number} if self.register == "C" else {
            "PARCEL_NUMBER_FULL": self.number if self.original == "0" else f"{self.original}-{self.number}",
            "ORIGINAL_CADASTRAL_UNIT_CODE": self.original}
        unit = next(r["attributes"]["ID"] for r in _IDENT["results"] if r["layerName"].endswith("KN_C_CADASTRAL_UNITS"))
        return {"layerId": 1, "layerName": f"KNGISOWN.KN_PARCELS_{self.register}", "attributes": {
            "ID": str(self.id), "PARCEL_NUMBER": self.number, "CADASTRAL_UNIT_ID": unit, "FOLIO_ID": "Null",
            "DESCRIPTIVE_AREA_OF_PARCEL": str(self.area), "PLOT_LOCALIZATION_ID": self.inside, "PLOT_UTILISATION_ID": "-1",
            **full, **{k: f"{v:.2f}".replace(".", ",") for k, v in sides.items()}}}

    def detail(self) -> str:
        return (_DETAIL.replace("1926", str(9000 + self.id)).replace("1286", str(self.area))
                .replace("Fiktívny Vlastník", f"Fiktívny Vlastník {self.owner}"))

    @property
    def owner(self) -> str:
        return "ABCDEFGHIJ"[self.id]


class Portal:
    """Answers for the given parcels; `calls` has one row per request: (kind, what)."""

    def __init__(self, *parcels: Parcel, others: int | None = None):
        """others: status for every other service; None means that the test must not ask one."""
        self.parcels, self.calls, self.others = parcels, [], others

    def _features(self, rows) -> httpx.Response:
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [p.wfs() for p in rows]})

    def __call__(self, req: httpx.Request) -> httpx.Response:
        q, path, eskn_host = req.url.params, req.url.path, "kataster.skgeodesy.sk"
        if "inspirews" in req.url.host and "CQL_FILTER" in q:
            reg, cql = "E" if "cp_uo" in path else "C", q["CQL_FILTER"]
            mine = [p for p in self.parcels if p.register == reg]
            self.calls.append(("wfs", f"{reg} {cql}"))
            if m := re.fullmatch(r"nationalCadastralReference = '(.*)'", cql):
                return self._features(p for p in mine if f"{KU}_{p.number}.{p.register}" == m[1])
            if m := re.fullmatch(r"INTERSECTS\(geometry,POINT\((\S+) (\S+)\)\)", cql):
                return self._features(p for p in mine if p.shape.intersects(Point(float(m[2]), float(m[1]))))
            m = re.fullmatch(r"BBOX\(geometry,(.*)\)", cql)
            return self._features(p for p in mine if p.shape.intersects(box(*map(float, m[1].split(",")))))
        if req.url.host == eskn_host and path.endswith("/identify"):
            g = json.loads(q["geometry"])
            corners = [(g["x"], g["y"])] * 2 if "x" in g else [(g["xmin"], g["ymin"]), (g["xmax"], g["ymax"])]
            area = box(*(v for c in corners for v in _lonlat(*c)))
            hits = [p for p in self.parcels if p.shape.intersects(area)]
            self.calls.append(("identify", len(hits)))
            admin = [r for r in _IDENT["results"] if "PARCELS" not in r["layerName"]]
            return httpx.Response(200, json={"results": [r for p in hits for r in (p.identify(), p.identify())] + admin})
        if "/detail_p" in path:
            self.calls.append(("detail", int(q["id"])))
            page = next(p.detail() for p in self.parcels if p.id == int(q["id"]))
            return httpx.Response(200, text=page, headers={"content-type": "text/html"})
        if self.others is None:
            raise AssertionError(f"unexpected request {req.url}")
        return httpx.Response(self.others, text="")

    def server(self, tmp_path):
        return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity",
                             http=_mock_http(PUBLIC_POLICY, self, FakeTime()))

    def count(self, kind: str) -> int:
        return sum(k == kind for k, _ in self.calls)


def _lonlat(x: float, y: float) -> tuple[float, float]:
    return x * 180 / 20037508.34, math.atan(math.exp(y / 6378137)) * 360 / math.pi - 90
