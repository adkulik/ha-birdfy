"""Shrink the illustrations the collage card uses to small WebP files.

Usage:
    python scripts/build_art_images.py <HABirdDashboard checkout> <output folder>

Run build_species_art.py first. The output goes to the "species-art" branch,
which holds nothing else: jsDelivr only serves packages up to 50 MB.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
import shutil
import sys

from PIL import Image

LIST = Path(__file__).resolve().parent.parent / "custom_components/birdfy_connect/species_names/art.json.gz"
SIDE = 480  # px, the longest side


def shrink(job: tuple[Path, Path]) -> int:
    source, target = job
    image = Image.open(source).convert("RGBA")
    image = image.crop(image.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox())
    image.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
    image.save(target, "WEBP", quality=78, method=4)
    return target.stat().st_size


def main(checkout: str, output: str) -> None:
    source = Path(checkout) / "avian/assets/illustrations"
    target = Path(output) / "illustrations"
    target.mkdir(parents=True, exist_ok=True)
    names = sorted(set(json.loads(gzip.decompress(LIST.read_bytes())).values()))
    with ProcessPoolExecutor() as pool:
        sizes = list(pool.map(shrink, [(source / f"{n}.png", target / f"{n}.webp") for n in names], chunksize=16))
    shutil.copy(Path(checkout) / "LICENSE", Path(output) / "LICENSE")
    print(f"{len(sizes)} illustrations, {sum(sizes) / 1e6:.1f} MB, largest {max(sizes) / 1e3:.0f} kB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
