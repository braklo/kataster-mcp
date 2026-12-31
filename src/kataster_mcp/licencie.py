"""Licence of each data source, shown as `licencia` next to every entry in `zdroje` and in exports.

Values as checked in the national open data catalogue (NKOD) and the providers' terms; a source whose licence
was not found is "neuvedené" (no open licence stated), never a guess. The licence of the code (MIT) does not
apply to the data.
"""

UNKNOWN = "neuvedené"
CC_BY = "CC BY 4.0"

LICENCES = {
    # ÚGKK / GKÚ: INSPIRE parcels, DTM, cadastral map WMS, ZBGIS (NKOD, verified 2026-10-10)
    "ugkk_inspire_wfs": CC_BY,
    "ugkk_inspire_wfs_ku": CC_BY,
    "ugkk_inspire_dtm": CC_BY,
    "zbgis_dmr": CC_BY,
    "kn_wms": CC_BY,
    "ugkk_kn_wms": CC_BY,
    "kn_wms_tarchy": CC_BY,  # encumbrances read from the same cadastral map WMS
    "zbgis_liniove_objekty": CC_BY,
    "zbgis_ortofoto_datum": CC_BY,
    # orthophoto mosaic: GKÚ terms of use (2021), not an open licence
    "zbgis_ortofoto": "podmienky GKÚ, autor „GKÚ Bratislava, NLC“ (nie otvorená licencia)",
    "zbgis_ortofoto_archiv": "podmienky GKÚ, autor „GKÚ Bratislava, NLC“ (nie otvorená licencia)",
    "vupop_bpej": "CC0",
    "vupop_lpis": "CC0 / CC BY 4.0 podľa ročníka",
    "nlc_uzivatel": CC_BY,
    "nlc_les": "CC BY 4.0 (JPRL), CC0 (lesné typy)",
    "sopsr_wfs": CC_BY,
    "mprv_pu": CC_BY,
    "mprv_ovn": CC_BY,
    "vuvh_chvo": CC_BY,
    # the copy states no licence; the geoportal records of the same four datasets by the publisher do (2026-12-27)
    "geocloud_pusr": "CC BY 4.0 podľa záznamu Pamiatkového úradu SR na geoportáli; pri kópii neuvedená",
    "ra_geocoder": "CC BY 4.0 (údaje Registra adries); podmienky API geokódera neuvedené",
    "uupv_upd": "digitálny ÚPN obce (ÚÚPV) CC BY-NC 4.0; BSK a BBSK CC BY 4.0 (pozri licencia pri funkčnej ploche)",
    "osm_tiles": "ODbL, © prispievatelia OpenStreetMap",
    # copyrightText of the ŠGÚDŠ services: free to the public, the copyright mark must be kept
    "sgudds_geology": "© ŠGÚDŠ, bezplatne s uvedením zdroja (otvorená licencia neuvedená)",
}


def licence(source_id: str) -> str:
    return LICENCES.get(source_id, UNKNOWN)
