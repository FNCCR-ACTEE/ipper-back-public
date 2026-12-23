"""Integration tests for POST /consommations-pdl/{id}/arbitrage.

The dedicated arbitration endpoint resolves a manual/API conflict by
selecting the retained source, with the same business rules as the PATCH
path (selected source must hold a value, motif required, 'autre' needs a
precision) and re-arbitration allowed.
"""

from uuid import uuid4

import pytest

from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


async def grant_editor(integration_db_session, op, new_user):
    """Give the test user editor rights on the fixture's OP."""
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=new_user,
        role=RoleEnum.editor,
    )


class TestArbitrageConsommationPDL:
    """Arbitrating a manual/API conflict via the dedicated endpoint."""

    async def test_arbitrage_select_api_resolves_conflict(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'api' clears the conflict and traces the selection."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "api"
        assert data["motif"] == "erreur_compteur"
        assert data["conflit"] is None
        assert data["statut"] == "api"
        # Both values remain readable
        assert data["consommation"] == 1234.56
        assert data["consommationApi"] == 1300.00
        # The selection author/date is denormalized
        assert data["selectionUserId"] == str(new_user.id)
        assert data["selectionUserName"] is not None
        assert data["selectionAt"] is not None
        assert data["ajustement"]["motifAbsence"] == "pdl_sans_site"

    async def test_arbitrage_select_manuelle_gives_correction_manuelle(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'manuelle' over an API value is a manual correction."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "manuelle"
        assert data["conflit"] is None
        assert data["statut"] == "correction_manuelle"

    async def test_arbitrage_motif_autre_with_precision_is_persisted(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The 'autre' motif persists its free-text precision."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "autre",
                "motifPrecision": "Relevé contesté auprès du fournisseur",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["motif"] == "autre"
        assert data["motifPrecision"] == "Relevé contesté auprès du fournisseur"

    async def test_arbitrage_motif_autre_without_precision_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The 'autre' motif requires a motifPrecision."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={"sourceRetenue": "manuelle", "motif": "autre"},
        )

        assert response.status_code == 422

    async def test_arbitrage_precision_with_other_motif_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A motifPrecision is only allowed with the 'autre' motif."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "api",
                "motif": "erreur_compteur",
                "motifPrecision": "précision interdite ici",
            },
        )

        assert response.status_code == 422

    async def test_arbitrage_missing_motif_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The motif is a required field of the arbitration payload."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={"sourceRetenue": "api"},
        )

        assert response.status_code == 422

    async def test_arbitrage_source_api_without_api_value_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'api' on a manual-only row is rejected."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        pdl = consommation_pdl_with_api_data["pdl"]
        manual_only = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
        )

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{manual_only.id}/arbitrage"),
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert response.status_code == 422

    async def test_arbitrage_source_manuelle_without_manual_value_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'manuelle' on an API-only row is rejected."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_api_seule"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
            },
        )

        assert response.status_code == 422

    async def test_arbitrage_re_arbitrage_overrides_previous_choice(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A new arbitration overwrites the previous one, clearing the
        precision when leaving the 'autre' motif."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]
        url = build_api_url(f"consommations-pdl/{conso.id}/arbitrage")

        first = await authenticated_async_client.post(
            url,
            json={
                "sourceRetenue": "manuelle",
                "motif": "autre",
                "motifPrecision": "Premier arbitrage",
            },
        )
        assert first.status_code == 200

        second = await authenticated_async_client.post(
            url,
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert second.status_code == 200
        data = second.json()
        assert data["sourceRetenue"] == "api"
        assert data["motif"] == "erreur_compteur"
        assert data["motifPrecision"] is None
        assert data["statut"] == "api"

    @pytest.mark.parametrize(
        "motif",
        [
            "compteur_defaillant",
            "compteur_remplace",
            "ecart_releve_physique",
            "incoherence_historique",
            "telereleve_selectionne",
        ],
    )
    async def test_arbitrage_simple_motifs_are_persisted(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
        motif,
    ):
        """Every simple motif (no precision required) is accepted and persisted."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={"sourceRetenue": "api", "motif": motif},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "api"
        assert data["motif"] == motif
        assert data["statut"] == "api"
        assert data["conflit"] is None

    async def test_arbitrage_manuelle_with_consommation_updates_value(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'manuelle' with a value corrects the manual entry."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "erreur_compteur",
                "consommation": 1520.50,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "manuelle"
        assert data["consommation"] == 1520.50
        assert data["consommationFinale"] == 1520.50
        assert data["statut"] == "correction_manuelle"
        assert data["conflit"] is None
        # The manual entry author/date is refreshed alongside the selection
        assert data["saisieUserId"] == str(new_user.id)
        assert data["saisieAt"] is not None
        assert data["selectionUserId"] == str(new_user.id)

    async def test_arbitrage_consommation_with_source_api_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A manual value is only allowed with sourceRetenue = 'manuelle'."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "api",
                "motif": "telereleve_selectionne",
                "consommation": 1520.50,
            },
        )

        assert response.status_code == 422

    async def test_arbitrage_manuelle_with_consommation_on_api_only_row(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A value provided on an API-only row creates the manual entry
        and retains it in one operation."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_api_seule"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
                "consommation": 999.99,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "manuelle"
        assert data["consommation"] == 999.99
        assert data["consommationApi"] == 1250.00
        assert data["consommationFinale"] == 999.99
        assert data["statut"] == "correction_manuelle"
        assert data["saisieUserId"] == str(new_user.id)

    async def test_arbitrage_negative_consommation_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The provided manual value must not be negative (ER_040)."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "erreur_compteur",
                "consommation": -10,
            },
        )

        assert response.status_code == 422

    async def test_arbitrage_zero_consommation_accepted(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Zero is a legitimate manual correction value (ER_040)."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "erreur_compteur",
                "consommation": 0,
            },
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["sourceRetenue"] == "manuelle"
        assert data["consommation"] == 0.0
        assert data["consommationFinale"] == 0.0
        assert data["statut"] == "correction_manuelle"

    async def test_arbitrage_nonexistent_id_returns_404(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An unknown consumption id yields 404."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{uuid4()}/arbitrage"),
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert response.status_code == 404

    async def test_arbitrage_invalid_source_value_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An unknown sourceRetenue value is rejected by the schema."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.post(
            build_api_url(f"consommations-pdl/{conso.id}/arbitrage"),
            json={"sourceRetenue": "fournisseur", "motif": "erreur_compteur"},
        )

        assert response.status_code == 422
