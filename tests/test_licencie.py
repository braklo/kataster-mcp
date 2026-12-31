"""Every source the server names carries a licence; only sources without any stated terms are 'neuvedené'."""

import importlib
import pkgutil
import re
from pathlib import Path

import kataster_mcp
import kataster_mcp.sources
from kataster_mcp.envelope import Envelope
from kataster_mcp.licencie import LICENCES, UNKNOWN, licence
from kataster_mcp.sources import layers

SRC = Path(kataster_mcp.__file__).parent
# deliberately without a licence: the ESKN portal (and local imports of its pages) and providers without terms
NO_TERMS = {"lv_import", "portal_blokacia", "vupop_hodnota", "svp_mpo"}


def _all_source_ids() -> set[str]:
    ids = set()
    for pkg in (kataster_mcp, kataster_mcp.sources):
        for m in pkgutil.iter_modules(pkg.__path__):
            mod = importlib.import_module(f"{pkg.__name__}.{m.name}")
            ids |= {v for k, v in vars(mod).items()
                    if isinstance(v, str) and re.fullmatch(r"[a-z0-9_]+", v)
                    and (k == "IMPORT" or re.fullmatch(r"(\w+_)?SOURCE(_\w+)?", k))}
    ids |= {spec.source_id for spec in layers.LAYERS.values()}
    for f in SRC.rglob("*.py"):
        ids |= set(re.findall(r"\.source\(\s*\"([a-z0-9_]+)\"", f.read_text(encoding="utf-8")))
    return ids


def test_source_entry_has_licence():
    env = Envelope()
    env.source("ugkk_inspire_wfs", "u", oficialny=True, z_cache=False)
    env.source("eskn_identify", "u", oficialny=False, z_cache=False)
    assert [z["licencia"] for z in env.zdroje] == ["CC BY 4.0", UNKNOWN]
    assert licence("uupv_upd").startswith("digitálny ÚPN obce (ÚÚPV) CC BY-NC 4.0")
    assert licence("ugkk_kn_wms") == licence("kn_wms") == "CC BY 4.0"
    assert licence("sgudds_geology").startswith("© ŠGÚDŠ")
    assert licence("geocloud_pusr") == "CC BY 4.0 podľa záznamu Pamiatkového úradu SR na geoportáli; pri kópii neuvedená"


def test_every_source_id_in_code_has_a_licence():
    ids = _all_source_ids()
    assert {"ugkk_kn_wms", "osm_tiles", "eskn_detail", "vupop_bpej", "portal_blokacia"} <= ids  # positive control
    missing = {i for i in ids - NO_TERMS if not i.startswith("eskn_") and i not in LICENCES}
    assert not missing, missing
    assert all(licence(i) == UNKNOWN for i in ids if i.startswith("eskn_") or i in NO_TERMS)
