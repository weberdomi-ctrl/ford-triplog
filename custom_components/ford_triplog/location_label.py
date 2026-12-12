"""Short, readable location labels for the Triplog panel.

Journey items store the full reverse-geocoded display name, for example
"Migros, 4, Wiesentalstrasse, Uznaberg, Uznach, Wahlkreis See-Gaster,
St. Gallen, 8730, Schweiz / Suisse / Svizzera / Svizra". The panel shows
the compact form "Migros, Wiesentalstrasse 4, 8730 Uznach" instead.
Stored data is not changed.
"""

from __future__ import annotations

import re

_POSTCODE = re.compile(r"^(?:[A-Z]{1,2}-)?\d{4,5}$")
_HOUSE_NUMBER = re.compile(r"^\d+[a-zA-Z]?(?:[-/]\d+[a-zA-Z]?)?$")
# Administrative areas between the municipality and the state.
_DISTRICT_PREFIXES = (
    "wahlkreis", "bezirk", "landkreis", "kreis", "district", "verwaltungs",
    "regierungsbezirk", "amt ", "canton", "kanton", "arrondissement",
    "distretto", "powiat", "gmina",
)
_COUNTRIES = {
    "schweiz", "suisse", "svizzera", "switzerland", "deutschland", "germany",
    "österreich", "austria", "italia", "italy", "france", "liechtenstein",
    "nederland", "belgique", "belgië", "polska", "united kingdom",
}

# A label with at most this many comma-separated parts is already short
# (for example "Home" or "Wiesentalstrasse 4, 8730 Uznach").
_MAX_SHORT_PARTS = 3


def _is_country(part: str) -> bool:
    return "/" in part or part.lower() in _COUNTRIES


def _is_district(part: str) -> bool:
    return part.lower().startswith(_DISTRICT_PREFIXES)


def short_location(text: str | None, fallback: str | None = None) -> str | None:
    """Return a compact label for a stored location string.

    Short labels are returned unchanged. Long reverse-geocoded names are
    condensed to place name, street and postcode/city. When the municipality
    cannot be recognised, ``fallback`` (for example the trip's compact
    address) is used if given.
    """

    if not isinstance(text, str) or not text.strip():
        return fallback or None
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(parts) <= _MAX_SHORT_PARTS:
        return text.strip()

    parts = [part for part in parts if not _is_country(part)]
    postcode = next((part for part in parts if _POSTCODE.match(part)), None)

    # Municipality: the part right before the first district-like entry.
    city = None
    for index, part in enumerate(parts):
        if _is_district(part) and index > 0:
            city = parts[index - 1]
            break

    name = None
    street = None
    number_index = next(
        (index for index, part in enumerate(parts[:3]) if _HOUSE_NUMBER.match(part)),
        None,
    )
    if number_index is not None and number_index + 1 < len(parts):
        street = f"{parts[number_index + 1]} {parts[number_index]}"
        if number_index > 0:
            name = parts[0]
    elif not _POSTCODE.match(parts[0]):
        street = parts[0]

    if city is None and fallback:
        return fallback
    place = " ".join(part for part in (postcode, city) if part) or None
    label = ", ".join(part for part in (name, street, place) if part)
    return label or text.strip()
