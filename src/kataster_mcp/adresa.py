"""kataster_adresa: address -> address point (Register adries MV SR) -> parcel at that point (INSPIRE WFS).

One geocoder request per address text (kept in the private cache, so choosing a candidate repeats nothing).
Several candidates: the list is returned and no parcel is looked up. One candidate (or a chosen one): the C and
E parcels at the address point. No ESKN detail, no owners.
"""

import time
from typing import Annotated

from pydantic import Field

from shapely.geometry import Point

from . import geo
from .cache import PERSONAL_TTL, parser_version, ts_iso
from .envelope import Envelope, KatasterError
from .sources import ra, wfs

RA_VER = parser_version(ra.parse_candidates, ra.payload)
NO_HIT = ("The Register of addresses found no address for this text. Check the spelling (street, number, "
          "municipality), or search by parcel number with kataster_parcela (ku + cislo); a plot without a building "
          "with a house number has no address.")
NEAR_M = 1.0  # address point this close to a parcel boundary: the building may stand on more parcels


def boundary_distance_m(parcel: dict, lat: float, lon: float) -> float | None:
    """Distance in metres from the address point to the boundary of the parcel, from the WFS geometry."""
    if not parcel.get("geometria"):
        return None
    shp = geo.parcel_shape(parcel["geometria"])
    return round(geo.to_metric(shp.boundary, lat).distance(geo.to_metric(Point(lon, lat), lat)), 2)


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_adresa(
        adresa: Annotated[str, Field(description="Address: street and number (súpisné/orientačné), municipality, "
                                                 "e.g. 'Pribinova 2 Bratislava' or 'Vyšný Kubín 112'.")],
        kandidat: Annotated[int | None, Field(description="Number of the candidate from a previous answer with "
                                                          "several candidates (1 = first).")] = None,
    ) -> dict:
        """Find the parcel of an address: Register of addresses (MV SR) gives the address point, ÚGKK WFS the parcel.

        The address point is at the building entrance, 0.30 m inside the building, so the C parcel returned is
        the parcel under the building (plus an E parcel if one lies there). When the text matches several
        addresses the answer lists candidates (kandidati) and looks up no parcel: call again with kandidat=N.
        Each parcel carries vzdialenost_od_hranice_m (address point to the parcel boundary, from the geometry
        already fetched); under 1 m a warning says the building may stand on more parcels.
        One geocoder request per address text (cached), then two WFS point queries. No owners here.
        """
        from .server import _strip, _wfs_cached, _with_ku  # late: server imports this module

        env = Envelope()
        try:
            text = " ".join(adresa.split())
            if len(text) < 3:
                raise KatasterError("invalid_input", "Give an address: street and number, municipality.")
            key = text.casefold()
            hit = app.osoby.get(ra.SOURCE, RA_VER, key, PERSONAL_TTL)
            if hit is not None:
                candidates, ts = hit
                cached = True
            else:
                data = await app.http.post_json(ra.URL, ra.payload(text))
                try:
                    candidates = ra.parse_candidates(data)
                except (KeyError, TypeError, ValueError, IndexError) as e:
                    raise KatasterError("parser_drift", f"Register of addresses geocoder answer changed: {e}") from e
                ts = app.osoby.put(ra.SOURCE, RA_VER, key, candidates)
                cached = False
            env.source(ra.SOURCE, ra.URL, oficialny=True, z_cache=cached, cas=ts_iso(ts), autor=ra.LICENCE)
            if not candidates:
                return env.ok({"najdene": 0, "kandidati": [], "rada": NO_HIT})
            if kandidat is not None and not 1 <= kandidat <= len(candidates):
                raise KatasterError("invalid_input", f"kandidat must be 1 to {len(candidates)}.")
            if kandidat is None and len(candidates) > 1:
                return env.ok({"najdene": len(candidates),
                               "kandidati": [{"kandidat": i, **c} for i, c in enumerate(candidates, 1)],
                               "rada": "Several addresses match: call kataster_adresa again with kandidat=N "
                                       "(no new geocoder request), or give a more exact address."})
            chosen = candidates[(kandidat or 1) - 1]
            lat, lon = chosen["lat"], chosen["lon"]
            parcels = []
            for reg in ("C", "E"):
                pkey = f"pt|{reg}|{lat:.7f}|{lon:.7f}"
                parcels += await _wfs_cached(app, env, pkey, reg,
                                             lambda reg=reg: wfs.at_point(app.http, lat, lon, reg))
            if not parcels:
                env.warn("No parcel at the address point in the INSPIRE WFS (registers C and E).")
            shown = []
            for p in parcels:
                d = boundary_distance_m(p, lat, lon)
                shown.append({**_with_ku(_strip(p, False)), "vzdialenost_od_hranice_m": d})
                if d is not None and d < NEAR_M:
                    env.warn(f"The address point is {d} m from the boundary of parcel {p['register']} {p['cislo']}: "
                             "the building may stand on more parcels; check them in the cadastral map.")
            out = {"adresa": chosen, "bod": {"lat": lat, "lon": lon, "popis": "address point: building entrance, "
                                                                            "0.30 m inside (vyhl. 142/2015)"},
                   "parcely": shown}
            env.warn(f"Address from the Register of addresses (MV SR, CC BY 4.0) as of {time.strftime('%Y-%m-%d', time.localtime(ts))}; "
                     "the parcel is the one under the entrance point, a building can stand on more parcels.")
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
