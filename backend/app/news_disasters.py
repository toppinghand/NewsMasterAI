"""Recognize explicit English and Portuguese reports of a facility closing or reopening."""

import re
import unicodedata
from functools import lru_cache
from importlib.resources import files


# Keep the grammar affirmative and singular. Advisories, named facilities, multiple
# locations and modifiers need more evidence than two terse headlines can supply.
HAZARDS = {
    "flood": "flood floods flooding enchente enchentes inundação inundações",
    "landslide": "landslide landslides deslizamento deslizamentos",
    "earthquake": "earthquake earthquakes terremoto terremotos",
}
ACTIONS = {
    "close": "close closes closed fecha fecham fechou fecharam",
    "reopen": "reopen reopens reopened reabre reabrem reabriu reabriram",
}
FACILITIES = {"airport": "airport aeroporto", "bridge": "bridge ponte", "port": "port porto"}


def vocabulary(groups):
    return {alias: canonical for canonical, aliases in groups.items() for alias in aliases.split()}


HAZARD = vocabulary(HAZARDS)
ACTION = vocabulary(ACTIONS)
FACILITY = vocabulary(FACILITIES)
COUNTRY = vocabulary(
    {
        "brazil": "brazil brasil",
        "portugal": "portugal",
        "spain": "spain espanha",
        "france": "france frança",
        "italy": "italy itália",
        "japan": "japan japão",
        "argentina": "argentina",
        "mexico": "mexico méxico",
    }
)
NAME = r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[-'][A-ZÀ-ÖØ-Þ]?[a-zà-öø-ÿ]+)?"
PLACE = rf"{NAME}(?: (?:d[aeo]s? )?{NAME}){{0,3}}"
PATTERN = re.compile(
    rf"(?:(?P<country>(?i:{'|'.join(COUNTRY)})) )?"
    rf"(?P<hazard>(?i:{'|'.join(HAZARD)}))"
    rf"(?: (?i:in|em) (?P<early>{PLACE}))? "
    rf"(?P<action>(?i:{'|'.join(ACTION)})) (?:(?i:the|an?|o) )?"
    rf"(?P<facility>(?i:{'|'.join(FACILITY)}))"
    rf"(?: (?i:in|em) (?P<late>{PLACE}))?[.!]?"
)
AFTERMATH = re.compile(
    rf"(?P<facility>(?i:{'|'.join(FACILITY)}))"
    rf"(?: (?i:in|em) (?P<early>{PLACE}))? "
    rf"(?P<action>(?i:{'|'.join(ACTION)}))"
    rf"(?: (?i:in|em) (?P<late>{PLACE}))? (?i:after|após) "
    rf"(?:(?i:an?|um|uma) )?(?P<hazard>(?i:{'|'.join(HAZARD)}))[.!]?"
)


@lru_cache(maxsize=1)
def broad_locations():
    names = set(COUNTRY) | {
        "africa",
        "áfrica",
        "asia",
        "ásia",
        "europe",
        "europa",
        "america",
        "américa",
        "the north",
        "the south",
        "north",
        "south",
        "norte",
        "sul",
    }
    # tzdata is an existing runtime dependency and ships its ISO country table offline.
    table = files("tzdata.zoneinfo").joinpath("iso3166.tab").read_text(encoding="utf-8")
    names.update(
        line.split("\t", 1)[1].casefold() for line in table.splitlines() if line and not line.startswith("#")
    )
    return names


def incident(title):
    """Return the identity and optional country qualifier, only for one complete location."""
    title = " ".join(unicodedata.normalize("NFC", title).split())
    match = PATTERN.fullmatch(title) or AFTERMATH.fullmatch(title)
    if not match or bool(match["early"]) == bool(match["late"]):
        return None
    place = match["early"] or match["late"]
    if place.casefold() in broad_locations():
        return None
    location = "".join(
        c for c in unicodedata.normalize("NFD", place.casefold()) if not unicodedata.combining(c)
    )
    key = "|".join(
        (
            location,
            HAZARD[match["hazard"].casefold()],
            ACTION[match["action"].casefold()],
            FACILITY[match["facility"].casefold()],
        )
    )
    return {"key": key, "country": COUNTRY.get((match.groupdict().get("country") or "").casefold())}
