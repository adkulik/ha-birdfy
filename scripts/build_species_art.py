"""Build the species -> illustration list for the collage card.

Usage:
    python scripts/build_species_art.py "Multiling IOC 15.1.xlsx" <HABirdDashboard checkout>

The illustrations are by AvianVisitors and HABirdDashboard (MIT licence) and are
named after the scientific name. build_art_images.py then makes the small
versions the card loads.

It writes custom_components/birdfy_connect/species_names/art.json.gz:
English-name lookup keys -> file name without extension.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

import openpyxl

from build_species_names import ALIASES, OUT, _write, find_header, lookup_keys

# Birds filed under a scientific name that differs from IOC's.
RENAMED = {
    "accipiter-cooperii": "astur-cooperii",
    "accipiter-gentilis": "astur-gentilis",
    "bubulcus-ibis": "ardea-ibis",
    "charadrius-bicinctus": "anarhynchus-bicinctus",
    "coccothraustes-vespertinus": "hesperiphona-vespertina",
    "corvus-monedula": "coloeus-monedula",
    "dryobates-villosus": "leuconotopicus-villosus",
    "elseyornis-melanops": "charadrius-melanops",
    "emblema-modestum": "aidemosyne-modesta",
    "eopsaltria-capito": "tregellasia-capito",
    "gallirallus-philippensis": "hypotaenidia-philippensis",
    "glareola-isabella": "stiltia-isabella",
    "leiothlypis-lucidae": "leiothlypis-luciae",
    "megaloprepia-magnifica": "ptilinopus-magnificus",
    "oreothlypis-ruficapilla": "leiothlypis-ruficapilla",
    "oressochen-jubatus": "neochen-jubata",
    "oressochen-melanopterus": "chloephaga-melanoptera",
    "phalacrocorax-auritus": "nannopterum-auritum",
    "psitteuteles-pusillus": "parvipsitta-pusilla",
    "regulus-calendula": "corthylio-calendula",
    "trichoglossus-concinnus": "glossopsitta-concinna",
}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def main(ioc: str, checkout: str) -> None:
    files = {path.stem for path in (Path(checkout) / "avian/assets/illustrations").glob("*.png")}
    drawn = {RENAMED.get(name, name): name for name in sorted(files) if not name.endswith("-2")}

    ws = openpyxl.load_workbook(ioc, read_only=True).worksheets[0]
    header_row, header = find_header(ws)
    english_col = header.index("english")
    latin_col = next(i for i, title in enumerate(header) if title.startswith("ioc"))

    exact: dict[str, str | None] = {}
    loose: dict[str, set[str | None]] = {}
    found = set()
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        english, latin = row[english_col], row[latin_col]
        if not isinstance(english, str) or not isinstance(latin, str):
            continue
        art = drawn.get(slug(latin))
        found.add(slug(latin))
        keys = lookup_keys(english)
        exact.setdefault(keys[0], art)
        for key in keys[1:]:
            # The species itself counts, so a short name two species share matches neither.
            loose.setdefault(key, set()).add(art or slug(latin) + "?")
    names = {key: art for key, art in exact.items() if art}
    for key, arts in loose.items():
        if len(arts) == 1 and key not in exact and not (art := next(iter(arts))).endswith("?"):
            names[key] = art
    for alias, target in ALIASES.items():
        if target in names:
            names.setdefault(alias, names[target])

    _write(OUT / "art.json.gz", dict(sorted(names.items())))
    missing = [old for old, new in RENAMED.items() if new not in found]
    print(f"{len(set(names.values()))} illustrated species, {len(names)} lookup keys")
    if missing:
        print("Renamed species not on the IOC list:", ", ".join(missing))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
