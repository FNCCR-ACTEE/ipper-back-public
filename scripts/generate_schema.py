"""Generate an ER diagram (SVG/PNG) from SQLAlchemy models using Graphviz.

Usage:
    uv run python scripts/generate_schema.py

Prerequisites:
    brew install graphviz  # macOS
    apt-get install graphviz  # Debian/Ubuntu
"""

from __future__ import annotations

from pathlib import Path
import shutil
import sys


# Ensure the project root is in the Python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.utils.schema_diagram import generate_schema  # noqa: E402


OUTPUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "db"
OUTPUT_NAME = "schema"


def main() -> None:
    if shutil.which("dot") is None:
        print(
            "Error: Graphviz 'dot' command not found.\n"
            "Install it with: brew install graphviz (macOS) "
            "or apt-get install graphviz (Debian/Ubuntu)",
            file=sys.stderr,
        )
        sys.exit(1)

    dot = generate_schema()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    output_base = str(OUTPUT_DIR / OUTPUT_NAME)

    dot.render(output_base, format="svg", cleanup=True)
    print(f"SVG written to {output_base}.svg")

    dot.render(output_base, format="png", cleanup=True)
    print(f"PNG written to {output_base}.png")


if __name__ == "__main__":
    main()
