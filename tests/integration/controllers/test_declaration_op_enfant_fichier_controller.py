"""Integration tests for POST /declarations-op-enfants/{op_id}/controle-fichier."""

import io
import zipfile

from httpx import AsyncClient
from openpyxl import Workbook
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS,
    DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES,
)
from app.enums.declaration_op_enfant_motif import DeclarationOpEnfantMotifEnum
from app.enums.role import RoleEnum
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublicParent

from tests.factory.organisme_public import OrganismePublicFactory
from tests.integration.controllers.test_declaration_op_enfant_controller import (
    _grant,
    _make_op_with_role,
)
from tests.utils import build_api_url


OP_ID = "111000111"
CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def _upload(
    client: AsyncClient,
    op_id: str,
    filename: str,
    content: bytes,
    content_type: str = CSV_TYPE,
):
    return await client.post(
        build_api_url(f"declarations-op-enfants/{op_id}/controle-fichier"),
        files={"file": (filename, io.BytesIO(content), content_type)},
    )


async def _create_known_ops(db: AsyncSession, sirens: list[str]) -> dict[str, str]:
    """Create one known collectivité per SIREN and return {siren: nom}."""
    noms = {}
    for siren in sirens:
        op = await OrganismePublicFactory.create(
            session=db, id=siren, nom=f"Commune {siren}"
        )
        noms[siren] = op.nom
    return noms


def _xlsx_bytes(column_a: list[object]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row_number, value in enumerate(column_a, start=1):
        sheet.cell(row=row_number, column=1, value=value)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_validate_fichier_with_38_valid_and_4_short_sirens_splits_them(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN 38 known collectivités and a CSV listing them plus 4 eight-digit values
    WHEN POST /declarations-op-enfants/{op_id}/controle-fichier
    THEN 38 lines are retained with their name and 4 ignored as format_incorrect.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    valid = [f"2000{n:05d}" for n in range(38)]
    noms = await _create_known_ops(integration_db_session, valid)
    invalid = [f"1000{n:04d}" for n in range(4)]
    content = ("SIREN\n" + "\n".join(valid + invalid) + "\n").encode()

    response = await _upload(authenticated_async_client, OP_ID, "liste.csv", content)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["nbLignesRetenues"] == 38
    assert [line["siren"] for line in body["lignesRetenues"]] == valid
    assert all(
        line["raisonSociale"] == noms[line["siren"]] for line in body["lignesRetenues"]
    )
    assert body["nbLignesIgnorees"] == 4
    assert [line["valeur"] for line in body["lignesIgnorees"]] == invalid
    assert {line["motif"] for line in body["lignesIgnorees"]} == {
        DeclarationOpEnfantMotifEnum.format_incorrect.value
    }
    assert body["doublons"] == []


@pytest.mark.asyncio
async def test_validate_fichier_with_spaced_duplicate_retains_once_and_reports_it(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a CSV with "200 000 158" and "200000158" for a known collectivité
    WHEN the file is checked
    THEN the SIREN is retained once and listed in doublons.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    await _create_known_ops(integration_db_session, ["200000158"])

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"200 000 158\n200000158\n"
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["nbLignesRetenues"] == 1
    assert body["lignesRetenues"][0]["siren"] == "200000158"
    assert body["nbLignesIgnorees"] == 0
    assert body["doublons"] == ["200000158"]


@pytest.mark.asyncio
async def test_validate_fichier_with_unknown_siren_flags_introuvable_without_external_lookup(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    mock_lookup_siren_external,
):
    """
    GIVEN a 9-digit SIREN with no organisme_public row
    WHEN the file is checked
    THEN the line is ignored as introuvable and the external SIREN API is not called.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"576385284\n"
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["nbLignesRetenues"] == 0
    assert body["lignesIgnorees"] == [
        {
            "valeur": "576385284",
            "motif": DeclarationOpEnfantMotifEnum.introuvable.value,
        }
    ]
    mock_lookup_siren_external.assert_not_called()


@pytest.mark.asyncio
async def test_validate_fichier_with_header_bom_crlf_and_blank_rows_counts_no_error(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a CSV with a BOM, a blank first row, a "N° SIREN 2024" header, CRLF
          line endings and blank rows
    WHEN the file is checked
    THEN neither the header nor the blank rows are counted as ignored lines.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    await _create_known_ops(integration_db_session, ["200000158"])
    content = "\ufeff\r\nN° SIREN 2024\r\n\r\n200000158\r\n\r\n\r\n".encode()

    response = await _upload(authenticated_async_client, OP_ID, "liste.csv", content)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["nbLignesRetenues"] == 1
    assert body["nbLignesIgnorees"] == 0


@pytest.mark.asyncio
async def test_validate_fichier_with_op_own_siren_flags_op_parent(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a CSV listing the OP's own SIREN
    WHEN the file is checked
    THEN that line is ignored with motif op_parent.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", f"{OP_ID}\n".encode()
    )

    assert response.status_code == 200, response.text
    assert response.json()["lignesIgnorees"] == [
        {"valeur": OP_ID, "motif": DeclarationOpEnfantMotifEnum.op_parent.value}
    ]


@pytest.mark.asyncio
async def test_validate_fichier_with_ancestors_flags_op_parent(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN the chain grand-parent -> parent -> OP and a CSV listing the parent,
          a known unrelated collectivité and the grand-parent (IS-2159)
    WHEN the file is checked for the OP
    THEN both ancestors are ignored with motif op_parent, in file order, and
         only the unrelated collectivité is retained.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    await _create_known_ops(
        integration_db_session, ["120000120", "130000130", "140000140"]
    )
    integration_db_session.add_all(
        [
            OrganismePublicParent(parent_id="120000120", child_id="130000130"),
            OrganismePublicParent(parent_id="130000130", child_id=OP_ID),
        ]
    )
    await integration_db_session.commit()

    response = await _upload(
        authenticated_async_client,
        OP_ID,
        "liste.csv",
        b"130000130\n140000140\n120000120\n",
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [ligne["siren"] for ligne in body["lignesRetenues"]] == ["140000140"]
    motif = DeclarationOpEnfantMotifEnum.op_parent.value
    assert body["lignesIgnorees"] == [
        {"valeur": "130000130", "motif": motif},
        {"valeur": "120000120", "motif": motif},
    ]


@pytest.mark.asyncio
async def test_validate_fichier_with_xlsx_reads_numeric_and_text_cells(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an .xlsx with a header, an int cell, a float cell, a spaced text cell,
          a 14-digit SIRET and blank rows
    WHEN the file is checked
    THEN numeric cells are read as SIRENs and the SIRET is format_incorrect.
    """
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    await _create_known_ops(
        integration_db_session, ["200000158", "214900015", "200071876"]
    )
    content = _xlsx_bytes(
        ["SIREN", 200000158, 214900015.0, None, " 200 071 876 ", "21490001500012"]
    )

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.xlsx", content, XLSX_TYPE
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [line["siren"] for line in body["lignesRetenues"]] == [
        "200000158",
        "214900015",
        "200071876",
    ]
    assert body["lignesIgnorees"] == [
        {
            "valeur": "21490001500012",
            "motif": DeclarationOpEnfantMotifEnum.format_incorrect.value,
        }
    ]


@pytest.mark.asyncio
async def test_validate_fichier_with_pdf_returns_415(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.pdf", b"%PDF-1.4", "application/pdf"
    )

    assert response.status_code == 415, response.text
    assert response.json()["name"] == "DeclarationOpEnfantFichierFormatNonSupporteError"


@pytest.mark.asyncio
async def test_validate_fichier_above_one_mo_returns_413(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    content = b"1" * (DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS + 1)

    response = await _upload(authenticated_async_client, OP_ID, "liste.csv", content)

    assert response.status_code == 413, response.text
    assert response.json()["name"] == "DeclarationOpEnfantFichierTropVolumineuxError"


@pytest.mark.asyncio
async def test_validate_fichier_with_zip_bomb_xlsx_returns_413(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """A tiny .xlsx whose sheet declares more than the decompressed budget is refused."""
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            b"0" * (DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES + 1),
        )
    content = buffer.getvalue()
    assert len(content) < DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.xlsx", content, XLSX_TYPE
    )

    assert response.status_code == 413, response.text
    assert (
        response.json()["name"]
        == "DeclarationOpEnfantFichierDecompresseTropVolumineuxError"
    )


@pytest.mark.asyncio
async def test_validate_fichier_with_corrupt_xlsx_returns_422(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.xlsx", b"not a zip at all", XLSX_TYPE
    )

    assert response.status_code == 422, response.text
    assert response.json()["name"] == "DeclarationOpEnfantFichierIllisibleError"


@pytest.mark.asyncio
async def test_validate_fichier_does_not_change_perimeter_nor_declarations(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with one child and a valid file listing another known collectivité
    WHEN the file is checked
    THEN organisme_public_parents and declaration_op_enfant are untouched.
    """
    await _make_op_with_role(
        integration_db_session, user_token["user"], OP_ID, child_ids=["222000222"]
    )
    await _create_known_ops(integration_db_session, ["200000158"])
    parents_before = await integration_db_session.scalar(
        select(func.count()).select_from(OrganismePublicParent)
    )
    declarations_before = await integration_db_session.scalar(
        select(func.count()).select_from(DeclarationOpEnfant)
    )

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"200000158\n"
    )

    assert response.status_code == 200, response.text
    assert response.json()["nbLignesRetenues"] == 1
    integration_db_session.expire_all()
    parents_after = await integration_db_session.scalar(
        select(func.count()).select_from(OrganismePublicParent)
    )
    declarations_after = await integration_db_session.scalar(
        select(func.count()).select_from(DeclarationOpEnfant)
    )
    assert parents_after == parents_before
    assert declarations_after == declarations_before


@pytest.mark.asyncio
async def test_validate_fichier_without_role_on_op_returns_404(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """The path source hides existence: no role on an existing OP → 404, not 403."""
    await OrganismePublicFactory.create(session=integration_db_session, id=OP_ID)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"200000158\n"
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role", [RoleEnum.reader, RoleEnum.editor, RoleEnum.editor_sites_pdl]
)
async def test_validate_fichier_with_non_admin_member_returns_404(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    role: RoleEnum,
):
    """Only the administrators of the OP declare its perimeter: 404."""
    await _make_op_with_role(
        integration_db_session, user_token["user"], OP_ID, role=role
    )
    await _create_known_ops(integration_db_session, ["200000158"])

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"200000158\n"
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_validate_fichier_with_ipper_admin_without_op_role_returns_200(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """An IPPER global admin administers every OP, even without a role on it."""
    await OrganismePublicFactory.create(session=integration_db_session, id=OP_ID)
    await _create_known_ops(integration_db_session, ["200000158"])
    await _grant(integration_db_session, user_token["user"], None, RoleEnum.ipper_admin)

    response = await _upload(
        authenticated_async_client, OP_ID, "liste.csv", b"200000158\n"
    )

    assert response.status_code == 200, response.text
    assert response.json()["nbLignesRetenues"] == 1


@pytest.mark.asyncio
async def test_validate_fichier_with_unknown_op_returns_404(
    authenticated_async_client: AsyncClient,
):
    response = await _upload(
        authenticated_async_client, "999999999", "liste.csv", b"200000158\n"
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_validate_fichier_without_file_field_returns_422(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    await _make_op_with_role(integration_db_session, user_token["user"], OP_ID)

    response = await authenticated_async_client.post(
        build_api_url(f"declarations-op-enfants/{OP_ID}/controle-fichier"),
        data={"autre": "champ"},
    )

    assert response.status_code == 422, response.text
