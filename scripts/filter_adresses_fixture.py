#!/usr/bin/env python3
"""Filter ``app/fixtures/data/adresses.yaml`` down to the addresses referenced
by ``sites.yaml`` and ``batiments.yaml``.

The file is large and a YAML round-trip would re-quote and reorder every
kept entry. Instead this filter works line by line: each ``- data:`` ...
``model: app.models.Adresse`` block is kept verbatim only when its
``cle_interop_ban`` is referenced by a site or bâtiment; everything else is
dropped byte for byte.

Usage:
    python scripts/filter_adresses_fixture.py [--fixtures-dir app/fixtures/data]
"""

import argparse
from pathlib import Path
import re
import sys

import yaml


_DATA_START = "  - data:\n"
_MODEL_PREFIX = "    model: "
_ADRESSE_MODEL_LINE = f"{_MODEL_PREFIX}app.models.Adresse\n"
_CLE_INTEROP_BAN_RE = re.compile(r'^\s*cle_interop_ban:\s*["\']?([^"\']+)["\']?\s*$')


def collect_referenced_cle_interop_bans(
    sites_path: Path, batiments_path: Path
) -> set[str]:
    """Return the non-null ``adresse_principale_id`` values of both fixtures."""
    referenced: set[str] = set()
    for path in (sites_path, batiments_path):
        with open(path, encoding="utf-8") as file:
            data = yaml.safe_load(file)
        for item in data.get("objects", []):
            value = item.get("data", {}).get("adresse_principale_id")
            if value:
                referenced.add(str(value))
    return referenced


def filter_adresses_file(
    adresses_path: Path, referenced: set[str], output_path: Path | None = None
) -> tuple[int, int, set[str]]:
    """Rewrite ``adresses_path`` keeping only referenced address blocks.

    Args:
        adresses_path: Path of the adresses fixture to filter.
        referenced: Set of cle_interop_ban values to keep.
        output_path: Destination path (defaults to in-place replacement).

    Returns:
        Tuple of (kept, removed, missing) where ``missing`` holds referenced
        keys that were not found in the adresses fixture at all.
    """
    output_path = output_path or adresses_path
    tmp_path = output_path.with_name(output_path.name + ".tmp")

    present: set[str] = set()
    kept = 0
    removed = 0

    block: list[str] | None = None
    block_key: str | None = None

    with (
        open(adresses_path, encoding="utf-8") as source,
        open(tmp_path, "w", encoding="utf-8") as destination,
    ):
        for line in source:
            if line == _DATA_START:
                block = [line]
                block_key = None
                continue

            if block is None:
                # Outside any object block (e.g. the ``objects:`` header).
                destination.write(line)
                continue

            block.append(line)

            match = _CLE_INTEROP_BAN_RE.match(line)
            if match:
                block_key = match.group(1)

            if line.startswith(_MODEL_PREFIX):
                is_adresse = line == _ADRESSE_MODEL_LINE
                if is_adresse and block_key is not None:
                    present.add(block_key)
                if is_adresse and block_key in referenced:
                    destination.writelines(block)
                    kept += 1
                else:
                    removed += 1
                block = None
                block_key = None

    tmp_path.replace(output_path)

    return kept, removed, referenced - present


def main(argv: list[str] | None = None) -> int:
    """Run the fixture filter and report the result."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "app" / "fixtures" / "data",
        help="Directory containing sites.yaml, batiments.yaml and adresses.yaml",
    )
    args = parser.parse_args(argv)

    fixtures_dir: Path = args.fixtures_dir
    adresses_path = fixtures_dir / "adresses.yaml"
    sites_path = fixtures_dir / "sites.yaml"
    batiments_path = fixtures_dir / "batiments.yaml"

    for path in (sites_path, batiments_path, adresses_path):
        if not path.exists():
            print(f"❌ Missing fixture file: {path}", file=sys.stderr)
            return 1

    referenced = collect_referenced_cle_interop_bans(sites_path, batiments_path)
    kept, removed, missing = filter_adresses_file(adresses_path, referenced)

    print(f"Referenced addresses (sites + batiments): {len(referenced)}")
    print(f"Kept address blocks: {kept}")
    print(f"Removed address blocks: {removed}")

    if missing:
        print(
            "❌ Referenced addresses missing from adresses.yaml: "
            f"{', '.join(sorted(missing))}",
            file=sys.stderr,
        )
        return 2

    print(f"✅ Filtered fixture written: {adresses_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
