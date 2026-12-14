"""Register adries MV SR geocoder (rageo.minv.sk): address text -> address points (WGS84).

The address point lies at the entrance, 0.30 m inside the building (vyhl. 142/2015 § 1 ods. 4), so the parcel
under it is the parcel of the building. Data CC BY 4.0 (RA open data); terms of automated use of the geocoder
are not published, hence one request per address at the ESKN pace and no bulk use.
"""

URL = "https://rageo.minv.sk/geocoder/api/v1/search"
SOURCE = "ra_geocoder"
LICENCE = "Register adries MV SR, CC BY 4.0"
SIZE = 10


def payload(text: str) -> dict:
    return {"text": text, "categories": ["adresa"], "size": SIZE}


def parse_candidates(data: dict) -> list[dict]:
    """Geocoder answer -> candidates, best first. Raises ValueError on an unexpected shape."""
    items = data["items"]
    if not isinstance(items, list):
        raise TypeError("items is not a list")
    out = []
    for it in items:
        if it.get("category") != "adresa":
            continue
        lon, lat = it["geometry"]["coordinates"][:2]
        out.append({
            "adresa": it["text"],
            "obec": it.get("municipality"),
            "okres": it.get("county"),
            "lat": round(float(lat), 7),
            "lon": round(float(lon), 7),
            "skore": round(float(it.get("score") or 0), 2),
            "id": (it.get("source") or "").rsplit("/", 1)[-1] or None,
            "uri": it.get("source"),
        })
    return sorted(out, key=lambda c: -c["skore"])
