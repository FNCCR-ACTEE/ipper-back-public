"""Unit tests of the IMPORT audit events written per OP by the CSV import.

One event per OP processed by a file, all sharing the request id of the
upload; a failed OP is audited with its error, an unknown OP is not.
"""

from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from app.core.context import request_id_ctx
from app.schemas.site_import import SiteImportOpDetailSchema, SiteImportWarningSchema
from app.services.site_import import import_sites_from_csv


MODULE = "app.services.site_import"
OP_OK = "123456789"
OP_KO = "987654321"
CSV = (
    "batiment_nom;siren;site_nom;site_adresse;site_code_postal\n"
    f"Mairie;{OP_OK};Hôtel de ville;1 place de la Mairie;75001\n"
    f"École;{OP_KO};École Ferry;2 rue Ferry;75002\n"
    "Gymnase;Etat;Gymnase;3 rue du Sport;75003\n"
).encode()


def _detail(siren: str) -> SiteImportOpDetailSchema:
    return SiteImportOpDetailSchema(
        op_id=siren,
        sites_crees=1,
        batiments_crees=1,
        sites_supprimes=2,
        batiments_supprimes=3,
        pdls_crees=0,
        pdls_supprimes=0,
        avertissements=[SiteImportWarningSchema(op_id=siren, message="x")],
    )


async def _import_for_op(_db, siren, _groups):
    if siren == OP_KO:
        raise RuntimeError("boom")
    return _detail(siren)


@pytest.fixture
def request_id():
    """GIVEN an HTTP request context carrying a request id."""
    request_id = uuid4()
    token = request_id_ctx.set(request_id)
    yield request_id
    request_id_ctx.reset(token)


@pytest.mark.asyncio
class TestSiteImportAudit:
    @patch(f"{MODULE}.log_import_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value="Mairie de Test")
    @patch(f"{MODULE}._import_for_op", side_effect=_import_for_op)
    async def test_one_event_per_op_processed(
        self, _mock_import, _mock_op_name, mock_log_import, request_id
    ):
        """GIVEN a file with an OP that imports, an OP whose import fails and
        an invalid SIREN
        WHEN the file is imported
        THEN the imported OP gets an IMPORT event with its volumes, the failed
        OP gets one with the error and no DB lookup, the invalid SIREN none,
        and both events share the request id
        """
        await import_sites_from_csv(AsyncMock(), CSV)

        assert mock_log_import.await_count == 2
        ok, ko = (call.kwargs for call in mock_log_import.await_args_list)
        assert ok == {
            "import_id": request_id,
            "op_id": OP_OK,
            "op_name": "Mairie de Test",
            "new_values": {
                "sites_crees": 1,
                "batiments_crees": 1,
                "sites_supprimes": 2,
                "batiments_supprimes": 3,
                "pdls_crees": 0,
                "pdls_supprimes": 0,
                "avertissements": 1,
            },
        }
        assert ko == {
            "import_id": request_id,
            "op_id": OP_KO,
            "op_name": None,
            "new_values": {},
            "erreur": "RuntimeError: boom",
        }

    @patch(f"{MODULE}.log_import_audit")
    @patch(f"{MODULE}.get_op_name_by_id", side_effect=RuntimeError("db down"))
    @patch(f"{MODULE}._import_for_op", side_effect=_import_for_op)
    async def test_name_lookup_failure_counts_the_op_once_as_failed(
        self, mock_import, _mock_op_name, mock_log_import
    ):
        """GIVEN the OP name lookup fails
        WHEN the file is imported
        THEN the OP is not imported, is reported once in error, and gets a
        single IMPORT event carrying that error
        """
        response = await import_sites_from_csv(AsyncMock(), CSV)

        mock_import.assert_not_awaited()
        assert response.ops_traites == 0
        assert [erreur.op_id for erreur in response.ops_en_erreur] == [OP_OK, OP_KO]
        assert mock_log_import.await_count == 2
        assert all(
            call.kwargs["erreur"] == "RuntimeError: db down"
            for call in mock_log_import.await_args_list
        )

    @patch(f"{MODULE}.log_import_audit")
    @patch(f"{MODULE}.get_op_name_by_id")
    @patch(f"{MODULE}._import_for_op", return_value=None)
    async def test_unknown_op_writes_nothing(
        self, _mock_import, mock_op_name, mock_log_import
    ):
        """GIVEN a file whose OPs are unknown in the database
        WHEN the file is imported
        THEN nothing was written for them and no IMPORT event is written
        """
        mock_op_name.return_value = None

        await import_sites_from_csv(AsyncMock(), CSV)

        mock_log_import.assert_not_awaited()

    @patch(f"{MODULE}.log_import_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=None)
    @patch(f"{MODULE}._import_for_op", side_effect=_import_for_op)
    async def test_without_request_context_the_events_share_a_fresh_id(
        self, _mock_import, _mock_op_name, mock_log_import
    ):
        """GIVEN no request context (CLI, tests)
        WHEN the file is imported
        THEN the events of the file still share one freshly generated UUID
        """
        assert request_id_ctx.get() is None

        await import_sites_from_csv(AsyncMock(), CSV)

        ids = {call.kwargs["import_id"] for call in mock_log_import.await_args_list}
        assert len(ids) == 1
        assert isinstance(ids.pop(), UUID)
