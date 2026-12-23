"""Integration tests covering CSV / Excel formula injection defenses.

Two complementary scenarios are exercised end-to-end:

- The input layer rejects formula payloads with HTTP 422 on PATCH endpoints.
- The output layer neutralizes any malicious value that may already be in
  the database (bypassing the input layer via raw SQL or pre-fix data).
"""

from io import BytesIO

from openpyxl import load_workbook
import pytest
from sqlalchemy import select

from app.enums.role import RoleEnum
from app.models import Batiment

from tests.factory.batiment import BatimentFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


MALICIOUS_FORMULA = '=HYPERLINK("file:///etc/hosts","Ouvrir fichier")'


# Maps the API field name (camelCase, used in JSON payloads) to the matching
# SQLAlchemy attribute (snake_case, used on the Python model).
API_FIELD_TO_MODEL_ATTR: dict[str, str] = {
    "nom": "nom",
}


class TestPatchBatimentRejectsFormulaInjection:
    """Input-layer: PATCH /batiments/{id} must reject formula payloads."""

    @pytest.mark.parametrize("api_field", list(API_FIELD_TO_MODEL_ATTR))
    async def test_patch_batiment_rejects_formula_in_text_field(
        self,
        api_field,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN: A user with editor rights and a persisted bâtiment
        WHEN: PATCH /batiments/{id} sends a CSV-formula payload on a text field
        THEN: API responds 422 (input layer rejection) and the database value
              is not mutated.
        """
        # GIVEN
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP CSV Injection"
        )
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site CSV Injection"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Légitime",
            siren_occupant="123456789",
        )
        model_attr = API_FIELD_TO_MODEL_ATTR[api_field]
        original_value = getattr(batiment, model_attr)

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={api_field: MALICIOUS_FORMULA},
        )

        # THEN — input layer rejects with 422 and the error targets the malicious field.
        assert response.status_code == 422
        errors = response.json()["detail"]
        assert any(
            err["type"] == "value_error" and err["loc"][-1] == api_field
            for err in errors
        ), f"No value_error on field {api_field} in {errors!r}"

        # AND — the database value is unchanged
        await integration_db_session.refresh(batiment)
        assert getattr(batiment, model_attr) == original_value


class TestExportNeutralizesPersistedMaliciousValues:
    """Output-layer: even if a malicious value exists in DB (bypassing the
    input layer via raw SQL or pre-fix data), the XLSX export must render
    it as inert text."""

    async def test_export_neutralizes_malicious_value_persisted_in_db(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A bâtiment whose 'nom' was inserted directly via SQLAlchemy with
               a malicious formula (bypassing PATCH validation)
        WHEN: GET /sites/export?opId=<id> downloads the XLSX
        THEN: The "Nom du bâtiment" cell is rendered as a string prefixed with a
              single quote — Excel will not interpret it as a formula.
        """
        # GIVEN
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="OP Export Defense In Depth",
        )
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Export Defense",
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Légitime",
        )

        # Bypass the input layer: write the malicious value straight to the DB.
        batiment.nom = MALICIOUS_FORMULA
        integration_db_session.add(batiment)
        await integration_db_session.commit()
        # Sanity check: the row really contains the unescaped formula
        stored = await integration_db_session.execute(
            select(Batiment).where(Batiment.id == batiment.id)
        )
        stored_row = stored.scalar_one()
        assert stored_row.nom == MALICIOUS_FORMULA

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"sites/export?opId={op.id}")
        )

        # THEN
        assert response.status_code == 200
        wb = load_workbook(BytesIO(response.content))
        ws = wb["Sites et bâtiments"]

        nom_col = next(
            col
            for col in range(1, ws.max_column + 1)
            if ws.cell(1, col).value == "Nom du bâtiment"
        )
        cell = ws.cell(2, nom_col)
        assert cell.data_type == "s"  # string, not formula
        assert isinstance(cell.value, str)
        assert cell.value == "'" + MALICIOUS_FORMULA
