"""Integration tests for the API-retrieved fields on /consommations-pdl.

Covers reading mixed (manual + API) and API-only rows, conflict flagging
(statut = "conflit"), source arbitration via PATCH sourceRetenue, and the
guarantee that manual write endpoints never touch the API fields.

API values are injected via factories/DB directly: their write path (Enedis
retrieval job) is out of scope here.
"""

from app.enums.role import RoleEnum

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


class TestGetConsommationPDLAPIFields:
    """Reading rows holding API values."""

    async def test_get_mixed_row_exposes_api_fields_and_conflict(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A mixed row exposes both values in camelCase with statut 'conflit'."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{conso.id}"),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1234.56
        assert data["cout"] == 185.50
        assert data["consommationApi"] == 1300.00
        assert data["apiProvider"] == "enedis"
        assert data["apiUpdatedAt"] is not None
        assert data["apiNature"] == "B"
        assert data["sourceRetenue"] is None
        assert data["statut"] == "conflit"
        assert "hasConflict" not in data
        # Detail companions of the conflict display are part of the payload
        assert "saisieUserName" in data
        assert "saisieAt" in data
        assert data["conflit"] == {
            "valeurManuelle": 1234.56,
            "valeurApi": 1300.00,
            "ecart": 65.44,
        }

    async def test_get_api_only_row(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An API-only row has null manual fields and no conflict."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_api_seule"]

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{conso.id}"),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] is None
        assert data["cout"] is None
        assert data["consommationApi"] == 1250.00
        assert data["apiProvider"] == "enedis"
        assert data["statut"] == "api"
        # apiUpdatedAt backs the "Télérelevé · [date]" detail display
        assert data["apiUpdatedAt"] is not None

    async def test_get_manual_only_row_has_null_api_fields(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A pre-existing manual row exposes null API fields (non-regression)."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_data["op"], new_user
        )
        conso = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{conso.id}"),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1234.56
        assert data["consommationApi"] is None
        assert data["apiProvider"] is None
        assert data["apiUpdatedAt"] is None
        assert data["apiNature"] is None
        assert data["sourceRetenue"] is None
        assert data["statut"] != "conflit"


class TestPatchSourceRetenue:
    """Arbitrating a manual/API conflict via PATCH sourceRetenue."""

    async def test_select_api_source_resolves_conflict(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'api' persists the choice and clears the conflict."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "api"
        assert data["statut"] != "conflit"
        # Both values remain readable
        assert data["consommation"] == 1234.56
        assert data["consommationApi"] == 1300.00
        # The arbitration is traced: motif and selection author/date
        assert data["motif"] == "erreur_compteur"
        assert data["motifPrecision"] is None
        assert data["selectionUserId"] is not None
        assert data["selectionUserName"] is not None
        assert data["selectionAt"] is not None

    async def test_select_manual_source(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'manuelle' persists the choice."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sourceRetenue"] == "manuelle"
        assert data["statut"] == "correction_manuelle"
        assert data["motif"] == "saisie_manuelle_selectionnee"

    async def test_select_source_without_motif_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting a source without a replacement reason is a business error."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"sourceRetenue": "api"},
        )

        assert response.status_code == 422
        assert response.json()["name"] == "ConsommationPDLMotifRequisError"

    async def test_motif_autre_without_precision_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """motif = 'autre' without motifPrecision fails schema validation."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"sourceRetenue": "api", "motif": "autre"},
        )

        assert response.status_code == 422

    async def test_motif_autre_with_precision_is_persisted(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """motif = 'autre' persists the free-text precision."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={
                "sourceRetenue": "api",
                "motif": "autre",
                "motifPrecision": "Relevé contesté par le fournisseur",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["motif"] == "autre"
        assert data["motifPrecision"] == "Relevé contesté par le fournisseur"

    async def test_select_api_source_without_api_value_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'api' on a manual-only row is a business error."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_data["op"], new_user
        )
        conso = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"sourceRetenue": "api", "motif": "erreur_compteur"},
        )

        assert response.status_code == 422
        assert response.json()["name"] == "ConsommationPDLSourceInvalideError"

    async def test_select_manual_source_without_manual_value_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Selecting 'manuelle' on an API-only row is a business error."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_api_seule"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
            },
        )

        assert response.status_code == 422
        assert response.json()["name"] == "ConsommationPDLSourceInvalideError"

    async def test_select_manual_source_with_manual_value_in_same_patch(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Providing the manual value and selecting it in the same PATCH works."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_api_seule"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={
                "consommation": 1240.0,
                "cout": 186.0,
                "sourceRetenue": "manuelle",
                "motif": "saisie_manuelle_selectionnee",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1240.0
        assert data["sourceRetenue"] == "manuelle"
        # Both traces are set: the manual entry and the source selection
        assert data["saisieUserName"] is not None
        assert data["saisieAt"] is not None
        assert data["selectionUserName"] is not None

    async def test_invalid_source_value_returns_422(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An unknown sourceRetenue value fails schema validation."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"sourceRetenue": "enedis"},
        )

        assert response.status_code == 422


class TestManualWritesNeverTouchAPIFields:
    """POST/PUT/PATCH manual entry endpoints must ignore the API fields."""

    async def test_create_ignores_api_fields_in_payload(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """API fields sent on POST are silently ignored."""
        await grant_editor(
            integration_db_session, consommation_pdl_hierarchy["op"], new_user
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "mois": 1,
                "consommation": 1234.56,
                "cout": 185.50,
                "consommationApi": 9999.0,
                "apiProvider": "enedis",
                "sourceRetenue": "api",
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["consommation"] == 1234.56
        assert data["consommationApi"] is None
        assert data["apiProvider"] is None
        assert data["sourceRetenue"] is None

    async def test_patch_manual_fields_preserves_api_fields(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCHing the manual value leaves the API fields untouched."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={"consommation": 1300.0, "consommationApi": 1.0},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1300.0
        assert data["consommationApi"] == 1300.00
        assert data["apiProvider"] == "enedis"
        # Values now equal: the conflict disappears
        assert data["statut"] != "conflit"
        assert data["conflit"] is None

    async def test_put_preserves_api_fields(
        self,
        consommation_pdl_with_api_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PUT replaces the manual entry but keeps the API value and fields."""
        await grant_editor(
            integration_db_session, consommation_pdl_with_api_data["op"], new_user
        )
        conso = consommation_pdl_with_api_data["conso_mixte"]
        pdl = consommation_pdl_with_api_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{conso.id}"),
            json={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "mois": 1,
                "consommation": 1500.0,
                "cout": 225.0,
                "consommationApi": 1.0,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1500.0
        assert data["consommationApi"] == 1300.00
        assert data["apiProvider"] == "enedis"
        assert data["apiNature"] == "B"
