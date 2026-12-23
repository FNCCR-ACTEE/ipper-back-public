"""replace op centroide with bbox

Replace the OP-level centroid geometry with a bounding box stored as an
array of four double-precision values
([min_longitude, min_latitude, max_longitude, max_latitude]). The bbox
is populated by the data team and is used by the front to center the
sites map on the OP.

Revision ID: 2026_08_21_1100
Revises: 2026_08_17_1000
Create Date: 2026-08-21 11:00:00.000000+02:00

"""

from typing import Sequence, Union

from alembic import op
import geoalchemy2
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_21_1100"
down_revision: Union[str, None] = "2026_08_17_1000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("organisme_public", "centroide")
    op.add_column(
        "organisme_public",
        sa.Column("bbox", sa.ARRAY(sa.DOUBLE_PRECISION()), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_organisme_public_bbox_has_4_elements"),
        "organisme_public",
        "bbox IS NULL OR cardinality(bbox) = 4",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_organisme_public_bbox_has_4_elements"),
        "organisme_public",
        type_="check",
    )
    op.drop_column("organisme_public", "bbox")
    op.add_column(
        "organisme_public",
        sa.Column(
            "centroide",
            geoalchemy2.types.Geometry(
                geometry_type="POINT",
                srid=4326,
                dimension=2,
                from_text="ST_GeomFromEWKT",
                name="geometry",
            ),
            nullable=True,
        ),
    )
