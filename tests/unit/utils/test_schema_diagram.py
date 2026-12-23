"""Unit tests for the ER diagram: it must show the reference tables too.

The ``referentiel_*`` tables live on their own metadata object
(``ReferentielBase``, see app/db/base.py). The diagram reads a metadata, so a
diagram built from ``Base.metadata`` alone silently hides them.
"""

import pytest

from app.enums.diagram_group import DiagramGroup
from app.models.referentiel import ReferentielRnb
from app.utils.schema_diagram import _get_table_group, generate_schema


REFERENTIEL_TABLES = (
    "referentiel_rnb",
    "referentiel_adresse",
    "referentiel_adresse_bdnb",
    "referentiel_parcelle",
)


@pytest.fixture(scope="module")
def diagram_source() -> str:
    return generate_schema().source


class TestReferenceTablesInTheDiagram:
    def test_every_reference_table_has_a_node(self, diagram_source):
        for table in REFERENTIEL_TABLES:
            assert table in diagram_source

    def test_the_group_of_a_reference_table_is_found(self):
        """The lookup walks both registries: without that, the reference tables
        would be drawn with the fallback colour instead of their group."""
        assert _get_table_group(ReferentielRnb.__table__) is DiagramGroup.referentiel

    def test_the_group_legend_lists_the_reference_tables(self, diagram_source):
        # Tables are listed alphabetically inside their domain.
        assert (
            "referentiel_adresse, referentiel_adresse_bdnb, referentiel_parcelle,"
            " referentiel_rnb" in diagram_source
        )
