"""Factory for ``data_diff`` inbox rows.

Defaults to a valid ``pdl`` update carrying a real-shape payload (hex EWKB
position), so integration tests only override what they exercise.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from factory import LazyFunction

from app.enums.data_diff import DataDiffStatusEnum, DataDiffTypeEnum
from app.models import DataDiff

from tests.factory.base import AsyncSQLAlchemyFactory


#: Real WGS 84 EWKB hex value (the encoding the data team ships).
POINT_HEX = "0101000020E61000001E02632860A01340C4121A0A67FF4640"
#: App primary key of the default target row.
PDL_ID = "000a47f1-674f-5ef8-b74f-dc89457f3459"


def _pdl_payload() -> dict[str, Any]:
    return {
        "key": {"id": PDL_ID},
        "new": {"position": POINT_HEX},
    }


class DataDiffFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = DataDiff

    batch_id = LazyFunction(lambda: datetime.now(UTC))
    diff_id = LazyFunction(uuid4)
    table_name = "pdl"
    diff_type = DataDiffTypeEnum.update.value
    changed_columns = None
    diff_payload = LazyFunction(_pdl_payload)
    status = DataDiffStatusEnum.pending.value
