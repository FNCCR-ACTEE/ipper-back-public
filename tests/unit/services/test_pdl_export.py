"""Unit tests for the PDL list export: row builder, search and filename."""

from datetime import UTC, date, datetime
import uuid

import pytest

from app.constants.pdl_export import (
    EXPORT_HEADERS,
    HEADER_ADRESSE_ARMOIRE,
    HEADER_DERNIERE_DONNEE,
    HEADER_IDENTIFIANT_INTERNE,
    HEADER_IDENTIFIANT_PDL,
    HEADER_RATTACHEMENT,
    HEADER_TYPE_ENERGIE,
    HEADER_TYPE_RATTACHEMENT,
)
from app.enums.energy_type import EnergyTypeEnum
from app.models import Adresse, ArmoireEclairage, Batiment, Site
from app.models.pdl import DistributionPDL, PDLElectricite
from app.services.pdl_export import build_export_rows, filter_pdls_by_search
from app.utils.excel import make_pdl_export_filename


def _site(nom: str, *batiments: str) -> Site:
    return Site(
        id=uuid.uuid4(),
        nom=nom,
        batiments=[Batiment(id=uuid.uuid4(), nom=bat) for bat in batiments],
    )


def _site_row(site: Site, percentage: float) -> DistributionPDL:
    return DistributionPDL(site=site, site_id=site.id, percentage=percentage)


def _batiment_rows(site: Site, *percentages: float) -> list[DistributionPDL]:
    return [
        DistributionPDL(
            site=site,
            site_id=site.id,
            batiment=batiment,
            batiment_id=batiment.id,
            percentage=percentage,
        )
        for batiment, percentage in zip(site.batiments, percentages, strict=True)
    ]


def _pdl(**overrides) -> PDLElectricite:
    """Build a detached sites/batiments PDL with what the row builder reads."""
    defaults = {
        "id": uuid.uuid4(),
        "type_energie": "electricite",
        "pdl_identifier": "01234567890123",
        "custom_identifier": "Compteur A",
        "type_rattachement": "sites_batiments",
        "distribution": [],
        "armoire": None,
    }
    return PDLElectricite(**{**defaults, **overrides})


def _eclairage(armoire: ArmoireEclairage | None, **overrides) -> PDLElectricite:
    return _pdl(type_rattachement="armoire_eclairage", armoire=armoire, **overrides)


def _adresse() -> Adresse:
    return Adresse(
        cle_interop_ban="94080_0001_00012",
        numero=12,
        nom_voie="rue de Fontenay",
        code_postal="94300",
        nom_commune="Vincennes",
    )


def _row(pdl: PDLElectricite, derniere_donnee: datetime | None = None) -> dict:
    dates = {pdl.id: derniere_donnee} if derniere_donnee else {}
    [row] = build_export_rows([pdl], dates)
    return row


class TestEnergyLabel:
    @pytest.mark.parametrize("type_energie", list(EnergyTypeEnum))
    def test_every_energy_has_a_label(self, type_energie):
        """GIVEN any energy type
        WHEN its label is read
        THEN it is a display text, not the code
        """
        assert type_energie.label
        assert type_energie.label != type_energie.value


class TestBuildExportRows:
    def test_sites_pdl(self):
        """GIVEN a PDL shared by two sites, with consumptions
        WHEN the rows are built
        THEN it holds on one row, with every column in the display format
        """
        pdl = _pdl(
            distribution=[
                _site_row(_site("Mairie"), 66.666),
                _site_row(_site("École"), 33.3),
            ]
        )

        row = _row(pdl, datetime(2026, 3, 1, tzinfo=UTC))

        assert list(row) == EXPORT_HEADERS
        assert row == {
            HEADER_TYPE_ENERGIE: "Électricité",
            HEADER_IDENTIFIANT_PDL: "01234567890123",
            HEADER_IDENTIFIANT_INTERNE: "Compteur A",
            HEADER_TYPE_RATTACHEMENT: "Sites & bâtiments",
            HEADER_RATTACHEMENT: "Mairie (66,67 %) ; École (33,3 %)",
            HEADER_ADRESSE_ARMOIRE: "",
            HEADER_DERNIERE_DONNEE: date(2026, 3, 1),
        }

    def test_batiments_mode_sums_the_shares_per_site(self):
        """GIVEN a PDL distributed over the batiments of two sites
        WHEN the rows are built
        THEN each site appears once, with the sum of its batiments
        """
        mairie, ecole = _site("Mairie", "A", "B"), _site("École", "C")
        pdl = _pdl(
            distribution=[*_batiment_rows(mairie, 45, 15), *_batiment_rows(ecole, 40)]
        )

        assert _row(pdl)[HEADER_RATTACHEMENT] == "Mairie (60 %) ; École (40 %)"

    def test_missing_values_of_a_sites_pdl(self):
        """GIVEN an orphan PDL without internal identifier nor data
        WHEN the rows are built
        THEN the gaps read « Manquant », except the armoire address, which a
        sites/batiments PDL never has
        """
        row = _row(_pdl(custom_identifier=None))

        assert row[HEADER_IDENTIFIANT_INTERNE] == "Manquant"
        assert row[HEADER_RATTACHEMENT] == "Manquant"
        assert row[HEADER_DERNIERE_DONNEE] == "Manquant"
        assert row[HEADER_ADRESSE_ARMOIRE] == ""

    @pytest.mark.parametrize(
        ("armoire", "nom", "adresse"),
        [
            (
                lambda: ArmoireEclairage(
                    nom="Armoire Mairie", adresse_principale=_adresse()
                ),
                "Armoire Mairie",
                "12 rue de Fontenay, 94300 Vincennes",
            ),
            (
                lambda: ArmoireEclairage(nom="Armoire Mairie"),
                "Armoire Mairie",
                "Manquant",
            ),
            (
                lambda: ArmoireEclairage(adresse_principale=_adresse()),
                "Manquant",
                "12 rue de Fontenay, 94300 Vincennes",
            ),
            (lambda: None, "Manquant", "Manquant"),
        ],
    )
    def test_eclairage_pdl(self, armoire, nom, adresse):
        """GIVEN a public lighting PDL, with or without armoire details
        WHEN the rows are built
        THEN the armoire name and address are exported, « Manquant » if absent
        """
        row = _row(_eclairage(armoire()))

        assert row[HEADER_TYPE_RATTACHEMENT] == "Éclairage public"
        assert row[HEADER_RATTACHEMENT] == nom
        assert row[HEADER_ADRESSE_ARMOIRE] == adresse

    def test_rows_are_sorted_by_energy_then_identifier(self):
        """GIVEN PDLs in any order
        WHEN the rows are built
        THEN they follow the energy label (accents ignored), then the number
        """
        pdls = [
            _pdl(type_energie="gaz_naturel", pdl_identifier="1"),
            _pdl(pdl_identifier="3"),
            _pdl(pdl_identifier="2"),
        ]

        rows = build_export_rows(pdls, {})

        assert [row[HEADER_IDENTIFIANT_PDL] for row in rows] == ["2", "3", "1"]


class TestFilterPdlsBySearch:
    @pytest.mark.parametrize(
        ("search", "expected"),
        [
            (None, {"sites", "eclairage"}),
            ("   ", {"sites", "eclairage"}),
            ("ELECTRI", {"sites", "eclairage"}),
            ("ecole", {"sites"}),
            ("jules-f", {"sites"}),
            ("jules f", set()),
            ("3456", {"sites"}),
            ("compteur b", {"eclairage"}),
            ("place de l'église", {"eclairage"}),
            ("introuvable", set()),
        ],
    )
    def test_search(self, search, expected):
        """GIVEN a sites PDL and a public lighting PDL
        WHEN a text is searched
        THEN the PDLs displaying it are kept, case and accents ignored
        """
        pdls = {
            "sites": _pdl(distribution=[_site_row(_site("École Jules-Ferry"), 100)]),
            "eclairage": _eclairage(
                ArmoireEclairage(nom="Armoire place de l'Eglise"),
                pdl_identifier="99999999999999",
                custom_identifier="Compteur B",
            ),
        }

        found = filter_pdls_by_search(list(pdls.values()), search)

        assert found == [pdl for name, pdl in pdls.items() if name in expected]


class TestFilename:
    def test_filename_uses_the_op_slug_and_the_paris_day(self, mocker):
        """GIVEN an OP name with accents, late in the UTC evening
        WHEN the filename is built
        THEN it is ASCII and carries the day in Paris
        """
        now = datetime(2026, 12, 16, 23, 30, tzinfo=UTC)
        mock_datetime = mocker.patch("app.utils.excel.datetime")
        mock_datetime.now.side_effect = now.astimezone

        assert (
            make_pdl_export_filename("Saint-Étienne")
            == "IPPER_PDL_saint-etienne_2026-12-17.xlsx"
        )
