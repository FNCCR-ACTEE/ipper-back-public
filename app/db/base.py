import datetime

from sqlalchemy import TIMESTAMP, DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.enums.diagram_group import DiagramGroup


# Constraint and index naming convention shared by every declarative base, so
# that Alembic can manage the migrations of both metadata objects.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "%(table_name)s_%(column_0_name)s_key",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    __table_group__: DiagramGroup | None = None

    type_annotation_map = {
        datetime.datetime: TIMESTAMP(timezone=True),
    }

    convention = NAMING_CONVENTION
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        comment="Date et heure de création de la ligne (automatique).",
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        comment="Date et heure de dernière modification de la ligne (automatique).",
    )


class ReferentielBase(DeclarativeBase):
    """Declarative base of the geographic reference tables (``referentiel_*``).

    The ``referentiel_*`` tables hold a copy of the geographic reference data
    (RNB buildings, BAN addresses, cadastral parcels, and the BDNB address
    source the BAN × BDNB merge reads). They are declaratively mapped like the
    app tables, but they do not inherit ``Base``: that base declares the
    ``created_at``/``updated_at`` audit columns (with a ``server_default`` and
    an ``onupdate``) on every table, while these tables carry neither — the
    data they receive has no such column, and a restored dump would drift from
    the model on every autogenerate pass. Their own ``MetaData`` is therefore
    free of the app mixins: they gain no default, no audit column and no FK to
    app tables.

    Alembic still *compares* them: they are not a foreign schema left out of the
    migrations. ``app/migrations/env.py`` passes
    ``[Base.metadata, ReferentielBase.metadata]`` as ``target_metadata`` (a
    sequence is accepted), the MCD hook and the ER diagram read both objects,
    and the naming convention is the same, so their constraints and indexes are
    canonical too (``referentiel_*_pkey``, ``idx_referentiel_*``).

    The dataset as a whole is loaded outside the application: a dump is restored
    into a shadow schema, then renamed into ``public``, and the app never reloads
    it. What the app does write is the data team's events, row by row, through the
    external ``data_diff`` applier.
    """

    __table_group__: DiagramGroup | None = None

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
