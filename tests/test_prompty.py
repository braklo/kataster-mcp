"""MCP prompts: listed, filled with arguments, owners only where asked."""

import pytest

from test_osoba import _offline


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_prompts_are_listed_and_rendered(tmp_path):
    server = _offline(tmp_path)
    names = {p.name for p in await server.list_prompts()}
    assert {"preverenie_pozemku", "vlastnici_parcely", "nehnutelnosti_osoby", "zmeny_na_lv"} <= names
    check = await server.get_prompt("preverenie_pozemku", {"ku": "871541", "parcela": "E 503"})
    text = " ".join(m.content.text for m in check.messages)
    assert "E 503" in text and "kataster_vrstvy" in text and "nezistené" in text
    assert "kataster_vlastnici" not in text and "nezisťuj" in text


@pytest.mark.anyio
async def test_person_prompt_keeps_search_with_the_user(tmp_path):
    out = await _offline(tmp_path).get_prompt("nehnutelnosti_osoby", {"ku": "871541", "priezvisko": "Vlastník",
                                                                    "meno": "Fiktívny"})
    text = " ".join(m.content.text for m in out.messages)
    assert "kataster_osoba_navod" in text and "sám nehľadá" in text
