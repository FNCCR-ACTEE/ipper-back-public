"""Unit tests of the audit events written by the delivery service.

Creating, replacing and modifying a delivery writes an audit row under its
PDL, the way deleting one already did; a modification without any change
writes nothing.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import ENTITY_LIVRAISON_PDL, ENTITY_PDL
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.models.livraison_pdl import LivraisonPDL
from app.schemas.livraison_pdl import LivraisonCreate, LivraisonReplace, LivraisonUpdate
from app.services import livraison_pdl as livraison_module
from app.services.livraison_pdl import (
    _log_livraisons_created,
    create_livraison,
    replace_livraison,
    update_livraison,
)


MODULE = "app.services.livraison_pdl"
OP_ID = "123456789"
OP_NAME = "Mairie de Test"


def _pdl(identifier: str = "FIOUL1") -> MagicMock:
    pdl = MagicMock()
    pdl.id = uuid4()
    pdl.op_id = OP_ID
    pdl.pdl_identifier = identifier
    pdl.unit = "litre"
    pdl.type_energie = EnergyTypeEnum.fioul_domestique
    return pdl


def _livraison(pdl_id, **overrides) -> LivraisonPDL:
    values = {
        "id": uuid4(),
        "pdl_id": pdl_id,
        "date_livraison": date(2025, 1, 15),
        "quantite_livree": 1000.0,
        "unit": "litre",
        "cout": 1200.0,
        "stock_avant_livraison": None,
        "source": "manuelle",
    }
    values.update(overrides)
    return LivraisonPDL(**values)


def _result(pdl) -> MagicMock:
    result = MagicMock()
    result.scalar_one.return_value = pdl
    return result


@pytest.fixture(autouse=True)
def _no_climat_refresh(monkeypatch):
    monkeypatch.setattr(
        livraison_module, "queue_pdl_sites_climat_refresh", AsyncMock(return_value=0)
    )


@pytest.fixture
def db() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def current_user() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(), prenom="Jean", nom="Dupont", email="jean.dupont@example.org"
    )


@pytest.mark.asyncio
class TestCreateLivraisonAudit:
    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    @patch(f"{MODULE}.get_pdl_for_livraison")
    async def test_creation_is_audited_under_the_pdl(
        self, mock_get_pdl, _mock_op_name, mock_log_create, db, current_user
    ):
        """GIVEN an off-network PDL of an OP
        WHEN a delivery is entered on it
        THEN one CREATE event named after the delivery date is written under
        the PDL, on the PDL's OP, with the entered values
        """
        pdl = _pdl()
        mock_get_pdl.return_value = pdl
        data = LivraisonCreate(
            pdl_id=pdl.id,
            date_livraison=date(2025, 3, 7),
            quantite_livree=500.0,
            unit=EnergyStorageUnitEnum.litre,
        )

        livraison = await create_livraison(db, data, current_user)

        mock_log_create.assert_awaited_once()
        kwargs = mock_log_create.await_args.kwargs
        assert kwargs["entity_type"] == ENTITY_LIVRAISON_PDL
        assert kwargs["entity_id"] == livraison.id
        assert kwargs["entity_name"] == "07/03/2025"
        assert kwargs["parent_entity_type"] == ENTITY_PDL
        assert kwargs["parent_entity_id"] == pdl.id
        assert kwargs["parent_entity_name"] == "FIOUL1"
        assert kwargs["op_id"] == OP_ID
        assert kwargs["op_name"] == OP_NAME
        assert kwargs["new_values"]["quantite_livree"] == 500.0
        assert kwargs["new_values"]["unit"] == "litre"

    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    async def test_bulk_entry_writes_one_event_per_delivery(
        self, mock_op_name, mock_log_create, db
    ):
        """GIVEN two deliveries created by one bulk entry
        WHEN their audit events are written
        THEN one CREATE event per delivery is written and the OP name is
        resolved once
        """
        pdl = _pdl()
        created = [
            _livraison(pdl.id),
            _livraison(pdl.id, date_livraison=date(2025, 2, 1)),
        ]

        await _log_livraisons_created(db, pdl, created)

        assert mock_log_create.await_count == 2
        names = [call.kwargs["entity_name"] for call in mock_log_create.await_args_list]
        assert names == ["15/01/2025", "01/02/2025"]
        mock_op_name.assert_awaited_once_with(db, OP_ID)

    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_op_name_by_id")
    async def test_bulk_entry_without_creation_writes_nothing(
        self, mock_op_name, mock_log_create, db
    ):
        """GIVEN a bulk entry that created no delivery
        WHEN its audit events are written
        THEN nothing is written and nothing is looked up
        """
        await _log_livraisons_created(db, _pdl(), [])

        mock_log_create.assert_not_awaited()
        mock_op_name.assert_not_awaited()


@pytest.mark.asyncio
class TestUpdateLivraisonAudit:
    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    @patch(f"{MODULE}.get_livraison_by_id")
    async def test_changed_quantity_is_audited(
        self, mock_get_livraison, _mock_op_name, mock_log_update, db
    ):
        """GIVEN a delivery of 1000 L
        WHEN its quantity is patched to 1500 L
        THEN one UPDATE event under the PDL records the quantity before and after
        """
        pdl = _pdl()
        livraison = _livraison(pdl.id)
        mock_get_livraison.return_value = livraison
        db.execute.return_value = _result(pdl)

        await update_livraison(
            db, livraison.id, LivraisonUpdate(quantite_livree=1500.0)
        )

        mock_log_update.assert_awaited_once()
        kwargs = mock_log_update.await_args.kwargs
        assert kwargs["entity_type"] == ENTITY_LIVRAISON_PDL
        assert kwargs["entity_id"] == livraison.id
        assert kwargs["entity_name"] == "15/01/2025"
        assert kwargs["parent_entity_id"] == pdl.id
        assert kwargs["op_id"] == OP_ID
        assert kwargs["old_values"] == {"quantite_livree": 1000.0}
        assert kwargs["new_values"] == {"quantite_livree": 1500.0}

    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.get_op_name_by_id")
    @patch(f"{MODULE}.get_livraison_by_id")
    async def test_patch_without_change_writes_nothing(
        self, mock_get_livraison, mock_op_name, mock_log_update, db
    ):
        """GIVEN a delivery of 1000 L
        WHEN it is patched with the same quantity
        THEN the row is saved as is and no audit event is written
        """
        pdl = _pdl()
        livraison = _livraison(pdl.id)
        mock_get_livraison.return_value = livraison
        db.execute.return_value = _result(pdl)

        await update_livraison(
            db, livraison.id, LivraisonUpdate(quantite_livree=1000.0)
        )

        mock_log_update.assert_not_awaited()
        mock_op_name.assert_not_awaited()


@pytest.mark.asyncio
class TestReplaceLivraisonAudit:
    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    @patch(f"{MODULE}.get_pdl_for_livraison")
    @patch(f"{MODULE}.get_livraison_pdl_and_op_id")
    async def test_replacement_is_audited_under_the_new_pdl(
        self, mock_loaded, mock_get_pdl, _mock_op_name, mock_log_update, db
    ):
        """GIVEN a delivery moved to another PDL of the same OP with a new date
        WHEN it is replaced
        THEN one UPDATE event under the new PDL, named after the new date,
        records exactly the fields that changed
        """
        ancien_pdl, nouveau_pdl = _pdl("FIOUL1"), _pdl("FIOUL2")
        livraison = _livraison(ancien_pdl.id)
        mock_loaded.return_value = (livraison, OP_ID)
        mock_get_pdl.return_value = nouveau_pdl
        data = LivraisonReplace(
            pdl_id=nouveau_pdl.id,
            date_livraison=date(2025, 2, 1),
            quantite_livree=1000.0,
            unit=EnergyStorageUnitEnum.litre,
            cout=1200.0,
        )

        await replace_livraison(db, livraison.id, data)

        mock_log_update.assert_awaited_once()
        kwargs = mock_log_update.await_args.kwargs
        assert kwargs["entity_name"] == "01/02/2025"
        assert kwargs["parent_entity_id"] == nouveau_pdl.id
        assert kwargs["parent_entity_name"] == "FIOUL2"
        assert set(kwargs["old_values"]) == {"pdl_id", "date_livraison"}
        assert kwargs["old_values"]["pdl_id"] == str(ancien_pdl.id)
        assert kwargs["new_values"]["pdl_id"] == str(nouveau_pdl.id)

    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.get_op_name_by_id")
    @patch(f"{MODULE}.get_pdl_for_livraison")
    @patch(f"{MODULE}.get_livraison_pdl_and_op_id")
    async def test_identical_replacement_writes_nothing(
        self, mock_loaded, mock_get_pdl, mock_op_name, mock_log_update, db
    ):
        """GIVEN a delivery
        WHEN it is replaced by the same values
        THEN no audit event is written
        """
        pdl = _pdl()
        livraison = _livraison(pdl.id)
        mock_loaded.return_value = (livraison, OP_ID)
        mock_get_pdl.return_value = pdl
        data = LivraisonReplace(
            pdl_id=pdl.id,
            date_livraison=date(2025, 1, 15),
            quantite_livree=1000.0,
            unit=EnergyStorageUnitEnum.litre,
            cout=1200.0,
        )

        await replace_livraison(db, livraison.id, data)

        mock_log_update.assert_not_awaited()
        mock_op_name.assert_not_awaited()
