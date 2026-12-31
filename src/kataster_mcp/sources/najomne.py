"""Lowest yearly rent of farmland by law, counted from the official land value (layer hodnota).

Wording checked on Slov-Lex 2026-12-27:
- § 10 ods. 1 zákona č. 504/2003 Z. z.: the rent is at least 3 % of the value of farmland by a special regulation.
  Its footnote 11a is § 43 ods. 2 zákona č. 330/1991 Zb., under which vyhláška č. 38/2005 Z. z. was issued, so it is
  the value the layer returns. The wordings already published for 2028 and 2029 keep ods. 1 and ods. 5.
- It holds for leases by § 1 ods. 2 písm. a) and c). Built-up yards (písm. b)) go by § 10 ods. 2, leases that arose
  under § 22 zákona č. 229/1991 Zb. have 1 % (§ 23), and below two euros free use may be agreed (§ 10 ods. 5).
"""

PERCENT = 3
WORDING_SINCE = "2026-01-01"
LAW = "§ 10 ods. 1 zákona č. 504/2003 Z. z."
NOTE = (f"lowest yearly rent for the valued area, all co-owners together: {PERCENT} % of hodnota_pozemku_eur "
        f"(farmland rate, see poznamka) by {LAW} (wording since {WORDING_SINCE}). Only for farmland, "
        "or other land let for farming, leased for farming by a business (§ 1 ods. 2 písm. a) and c)); not for every "
        "lease and not a market rent. Leases that arose by law have 1 % (§ 23). Below 2 € a year the parties may agree "
        "on free use (§ 10 ods. 5)")


def yearly_eur(value_eur: float) -> float:
    return round(value_eur * PERCENT / 100, 2)
