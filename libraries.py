"""Well-known libraries and their redeem links, as data.

These fill in the "Add Library" form. Nothing here is required: every
field stays editable, and "Custom library" starts blank. Adding a
library is adding an entry here.

Only links seen on the library's own pages (or a guide describing
them) are listed. A paper is left out when its link isn't published;
the person can paste it in themselves.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class KnownLibrary:
    id: str
    name: str
    homepage: str
    links: dict[str, str] = field(default_factory=dict)  # {paper id: link}


KNOWN_LIBRARIES: dict[str, KnownLibrary] = {lib.id: lib for lib in (
    # Pratt has no direct links: each paper's page in its database list
    # has a "View Database" button, then asks for the card number (no
    # PIN). The Banner then asks for the library's promo code, PRATT.
    KnownLibrary(
        id="pratt", name="Enoch Pratt Free Library (Baltimore)",
        homepage="https://www.prattlibrary.org",
        links={
            "nyt": "https://www.prattlibrary.org/research/databases"
                   "/new-york-times",   # 24-hour passes
            "wsj": "https://www.prattlibrary.org/research/databases"
                   "/wall-street-journal",
            "sun": "https://www.prattlibrary.org/research/databases"
                   "/baltimore-sun",   # 3 days when signed in
            "banner": "https://www.prattlibrary.org/research/databases"
                      "/baltimore-banner",   # promo code PRATT
        },
    ),
    KnownLibrary(
        id="sfpl", name="San Francisco Public Library",
        homepage="https://sfpl.org",
        links={
            "nyt": "https://ezproxy.sfpl.org/login/nyt",
            "wsj": "https://ezproxy.sfpl.org/login?url=https://partner.wsj"
                   ".com/p/1148200010/enter-redemption-code/P43606U85WE7",
        },
    ),
    KnownLibrary(
        id="lapl", name="Los Angeles Public Library",
        homepage="https://www.lapl.org",
        links={"nyt": "https://m.lapl.org/validate/auth_rm.php?db=nyt"},
    ),
    KnownLibrary(
        id="spl", name="The Seattle Public Library",
        homepage="https://www.spl.org",
        links={
            "nyt": "https://ezproxy.spl.org/login/nyt",
            "wsj": "https://ezproxy.spl.org/login?url=https://partner.wsj"
                   ".com/p/1148200010/enter-redemption-code/P319U5M4W3C2",
        },
    ),
    KnownLibrary(
        id="sjpl", name="San José Public Library",
        homepage="https://www.sjpl.org",
        links={"nyt": "https://nytimes.com/subscription/redeem"
                      "?campaignId=8JXJX&gift_code=98e471d27ef41b3b"},
    ),
    KnownLibrary(
        id="pacl", name="Palo Alto City Library",
        homepage="https://library.cityofpaloalto.org",
        links={
            "nyt": "https://pacl.idm.oclc.org/login/NYT",
            "wsj": "https://pacl.idm.oclc.org/login/wsj",
        },
    ),
)}

CUSTOM = "custom"


def choices() -> list[tuple[str, str]]:
    """(id, name) pairs for the form's "Start from" list."""
    return ([(lib.id, lib.name) for lib in KNOWN_LIBRARIES.values()]
            + [(CUSTOM, "Custom library")])
