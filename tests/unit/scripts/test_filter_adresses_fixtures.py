"""Unit tests for the adresses fixture filter script."""

from scripts.filter_adresses_fixture import (
    collect_referenced_cle_interop_bans,
    filter_adresses_file,
)


ADRESSES_HEADER = "objects:\n"

ADRESSES_BODY = """  - data:
      cle_interop_ban: "KEEP_A"
      code_insee: "94033"
      position: 0101000020e6100000aa
    model: app.models.Adresse
  - data:
      cle_interop_ban: 'KEEP_B'
      rep: ""
    model: app.models.Adresse
  - data:
      cle_interop_ban: DROP_C
      code_postal: "94300"
    model: app.models.Adresse
"""

SITES = """objects:
  - data:
      adresse_principale_id: "KEEP_A"
    model: app.models.site.Site
  - data:
      adresse_principale_id: "KEEP_A"
    model: app.models.site.Site
  - data:
      adresse_principale_id: null
    model: app.models.site.Site
"""

BATIMENTS = """objects:
  - data:
      adresse_principale_id: "KEEP_B"
    model: app.models.batiment.Batiment
  - data:
      adresse_principale_id: null
    model: app.models.batiment.Batiment
"""


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_collect_referenced_cle_interop_bans(tmp_path):
    """Referenced keys are collected from both files, deduplicated, nulls skipped."""
    sites = _write(tmp_path, "sites.yaml", SITES)
    batiments = _write(tmp_path, "batiments.yaml", BATIMENTS)

    referenced = collect_referenced_cle_interop_bans(sites, batiments)

    assert referenced == {"KEEP_A", "KEEP_B"}


def test_filter_keeps_only_referenced_blocks_verbatim(tmp_path):
    """Kept blocks keep their exact formatting; dropped blocks vanish."""
    adresses = _write(tmp_path, "adresses.yaml", ADRESSES_HEADER + ADRESSES_BODY)

    kept, removed, missing = filter_adresses_file(adresses, {"KEEP_A", "KEEP_B"})

    assert (kept, removed) == (2, 1)
    assert missing == set()
    result = adresses.read_text(encoding="utf-8")
    # Byte-identical kept blocks: quoting style of KEEP_A and KEEP_B preserved.
    assert 'cle_interop_ban: "KEEP_A"' in result
    assert "cle_interop_ban: 'KEEP_B'" in result
    assert "DROP_C" not in result
    assert result.count("model: app.models.Adresse") == 2


def test_filter_reports_referenced_keys_missing_from_fixture(tmp_path):
    """Referenced keys absent from adresses.yaml are reported as missing."""
    adresses = _write(tmp_path, "adresses.yaml", ADRESSES_HEADER + ADRESSES_BODY)

    kept, removed, missing = filter_adresses_file(
        adresses, {"KEEP_A", "KEEP_B", "NOWHERE"}
    )

    assert (kept, removed) == (2, 1)
    assert missing == {"NOWHERE"}


def test_filter_writes_to_explicit_output_path(tmp_path):
    """When an output path is given, the source file is left untouched."""
    adresses = _write(tmp_path, "adresses.yaml", ADRESSES_HEADER + ADRESSES_BODY)
    output = tmp_path / "filtered.yaml"

    kept, _, _ = filter_adresses_file(adresses, {"KEEP_A"}, output)

    assert kept == 1
    assert "KEEP_B" in adresses.read_text(encoding="utf-8")  # source untouched
    result = output.read_text(encoding="utf-8")
    assert "KEEP_A" in result
    assert "KEEP_B" not in result
