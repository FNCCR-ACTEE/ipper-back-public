"""Generate an ER diagram from SQLAlchemy models using Graphviz.

This module provides `generate_schema()` which returns a `graphviz.Digraph`
that can be rendered to SVG, PNG, or other formats.

Prerequisites:
    System Graphviz binary must be installed:
    brew install graphviz  # macOS
    apt-get install graphviz  # Debian/Ubuntu
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
import html
from typing import Any

from geoalchemy2.types import Geometry as GeoGeometry
import graphviz
from sqlalchemy import Enum, Float, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.types import TIMESTAMP, Boolean, Date, DateTime, Integer, Text

from app.db.base import Base, ReferentielBase
from app.enums.diagram_group import DiagramGroup
import app.models  # noqa: F401 - triggers model registration


# The app schema and the geographic reference tables (``referentiel_*``) live
# on two metadata objects: see app/db/base.py for why. The diagram shows both,
# so the reference tables are not invisible to the team.
METADATA_COLLECTIONS: tuple[Any, ...] = (Base.metadata, ReferentielBase.metadata)
REGISTRIES: tuple[Any, ...] = (Base.registry, ReferentielBase.registry)

SKIP_TABLES: set[str] = {
    "spatial_ref_sys",
    "alembic_version",
}

GROUP_COLORS: dict[DiagramGroup, str] = {
    DiagramGroup.patrimoine: "#2ecc71",
    DiagramGroup.energie: "#e74c3c",
    DiagramGroup.utilisateur: "#3498db",
    DiagramGroup.organisation: "#f39c12",
    DiagramGroup.audit: "#9b59b6",
    DiagramGroup.referentiel: "#1abc9c",
}

DEFAULT_COLOR = "#ff00ff"


class _DiagramStyle:
    """Inline HTML style constants for Graphviz labels."""

    HEADER_FONT_COLOR = "white"
    HEADER_FONT_SIZE = "11"
    COLUMN_NAME_COLOR = "#2c3e50"
    COLUMN_FK_COLOR = "#1a5276"
    TYPE_COLOR = "#7f8c8d"
    TYPE_FONT_SIZE = "9"
    KEY_COLOR = "#e67e22"
    KEY_FONT_SIZE = "8"
    NULL_COLOR = "#95a5a6"
    NULL_FONT_SIZE = "8"
    PK_ROW_BG = "#f9f9f9"
    EDGE_COLOR = "#7f8c8d"
    EDGE_INHERITANCE_COLOR = "#8e44ad"
    ENUM_HEADER_BG = "#34495e"


def _iter_tables() -> Iterator[Any]:
    """Yield every mapped table, of the app schema and of the referentiels."""
    for metadata in METADATA_COLLECTIONS:
        yield from metadata.sorted_tables


def _get_table_group(table: Any) -> DiagramGroup | None:
    """Get the table group for a table from its mapped model class."""
    for registry in REGISTRIES:
        for mapper in registry.mappers:
            cls = mapper.class_
            if hasattr(cls, "__tablename__") and cls.__tablename__ == table.name:
                return getattr(cls, "__table_group__", None)
    return None


def _sa_type_to_display_str(col_type: Any) -> str:
    """Convert a SQLAlchemy column type to a human-readable display string."""
    if isinstance(col_type, GeoGeometry):
        geom_type = getattr(col_type, "geometry_type", "GEOMETRY")
        srid = getattr(col_type, "srid", -1)
        return f"geometry({geom_type}, {srid})"

    if isinstance(col_type, UUID):
        return "uuid"

    if isinstance(col_type, Enum):
        return col_type.name

    if isinstance(col_type, JSONB):
        return "jsonb"

    if isinstance(col_type, Float):
        return "float"

    if isinstance(col_type, Numeric):
        if col_type.precision is not None and col_type.scale is not None:
            return f"numeric({col_type.precision},{col_type.scale})"
        return "numeric"

    if isinstance(col_type, Integer):
        return "integer"

    if isinstance(col_type, Boolean):
        return "boolean"

    if isinstance(col_type, Date):
        return "date"

    if isinstance(col_type, (DateTime, TIMESTAMP)):
        tz = getattr(col_type, "timezone", False)
        return "timestamptz" if tz else "timestamp"

    if isinstance(col_type, Text):
        return "text"

    if isinstance(col_type, String):
        length = col_type.length
        if length:
            return f"varchar({length})"
        return "varchar"

    return str(col_type).lower()


def _get_composite_pk_columns(table: Any) -> set[str]:
    """Return column names that are part of a composite PK."""
    pk_cols = list(table.primary_key.columns)
    if len(pk_cols) > 1:
        return {c.name for c in pk_cols}
    return set()


def _is_one_to_one_fk(fk_constraint: Any, table: Any) -> bool:
    """Check if a FK is a one-to-one inheritance pattern (FK from PK to PK)."""
    fk_cols = {c.name for c in fk_constraint.columns}
    pk_cols = {c.name for c in table.primary_key.columns}
    if fk_cols != pk_cols or len(fk_cols) != 1:
        return False
    for fk_element in fk_constraint.elements:
        target_col = fk_element.column
        if target_col.primary_key:
            return True
    return False


def _collect_enums() -> dict[str, list[str]]:
    """Extract all enum types and their values from the metadata."""
    seen: dict[str, list[str]] = {}
    enum_order: list[str] = []

    for table in _iter_tables():
        if table.name in SKIP_TABLES:
            continue
        for col in table.columns:
            if isinstance(col.type, Enum) and col.type.name not in seen:
                seen[col.type.name] = list(col.type.enums)
                enum_order.append(col.type.name)

    return {name: seen[name] for name in enum_order}


def _esc(text: str) -> str:
    """HTML-escape a string for use in Graphviz HTML labels."""
    return html.escape(str(text))


def _build_table_node(dot: graphviz.Digraph, table: Any, color: str) -> None:
    """Add a table as an HTML-label node to the graph."""
    composite_pk = _get_composite_pk_columns(table)
    s = _DiagramStyle

    fk_columns: set[str] = set()
    for col in table.columns:
        if col.foreign_keys:
            fk_columns.add(col.name)

    rows: list[str] = []

    rows.append(
        f'<TR><TD COLSPAN="4" BGCOLOR="{color}" ALIGN="CENTER">'
        f'<FONT COLOR="{s.HEADER_FONT_COLOR}" POINT-SIZE="{s.HEADER_FONT_SIZE}">'
        f"<B>{_esc(table.name)}</B></FONT></TD></TR>"
    )

    for col in table.columns:
        type_str = _esc(_sa_type_to_display_str(col.type))

        keys: list[str] = []
        if col.primary_key and col.name not in composite_pk:
            keys.append("PK")
        elif col.name in composite_pk:
            keys.append("PK")
        if col.name in fk_columns:
            keys.append("FK")
        key_str = ",".join(keys)

        null_str = "" if col.nullable else "NN"

        name_color = (
            s.COLUMN_FK_COLOR if col.name in fk_columns else s.COLUMN_NAME_COLOR
        )
        bg = f' BGCOLOR="{s.PK_ROW_BG}"' if col.primary_key else ""

        key_cell = key_str if key_str else " "
        null_cell = null_str if null_str else " "

        rows.append(
            f"<TR>"
            f'<TD ALIGN="LEFT" PORT="{_esc(col.name)}"{bg}>'
            f'<FONT COLOR="{name_color}"> {_esc(col.name)} </FONT></TD>'
            f'<TD ALIGN="LEFT"{bg}>'
            f'<FONT COLOR="{s.TYPE_COLOR}" POINT-SIZE="{s.TYPE_FONT_SIZE}">{type_str}</FONT></TD>'
            f'<TD ALIGN="CENTER"{bg}>'
            f'<FONT COLOR="{s.KEY_COLOR}" POINT-SIZE="{s.KEY_FONT_SIZE}">{key_cell}</FONT></TD>'
            f'<TD ALIGN="CENTER"{bg}>'
            f'<FONT COLOR="{s.NULL_COLOR}" POINT-SIZE="{s.NULL_FONT_SIZE}">{null_cell}</FONT></TD>'
            f"</TR>"
        )

    label = (
        '<<TABLE BORDER="1" CELLBORDER="0" CELLSPACING="0" CELLPADDING="4">'
        + "".join(rows)
        + "</TABLE>>"
    )

    dot.node(table.name, label=label)


def _build_edges(dot: graphviz.Digraph) -> None:
    """Add FK relationship edges to the graph."""
    s = _DiagramStyle

    for table in _iter_tables():
        if table.name in SKIP_TABLES:
            continue

        for fk_constraint in table.foreign_key_constraints:
            is_one_to_one = _is_one_to_one_fk(fk_constraint, table)
            src_cols = [c.name for c in fk_constraint.columns]

            for element in fk_constraint.elements:
                target_table = element.column.table.name
                target_col = element.column.name
                src_col = src_cols[list(fk_constraint.elements).index(element)]

                if is_one_to_one:
                    attrs = {
                        "arrowhead": "none",
                        "arrowtail": "none",
                        "style": "dashed",
                        "label": " 1:1 ",
                        "color": s.EDGE_INHERITANCE_COLOR,
                    }
                else:
                    attrs = {
                        "arrowhead": "crow",
                        "arrowtail": "none",
                        "dir": "both",
                        "style": "solid",
                        "color": s.EDGE_COLOR,
                    }

                ondelete = fk_constraint.ondelete
                if ondelete:
                    existing_label = attrs.get("label", "")
                    attrs["label"] = f"{existing_label} [{ondelete.lower()}] "

                dot.edge(
                    f"{table.name}:{src_col}",
                    f"{target_table}:{target_col}",
                    **attrs,
                )


def _build_enum_legend(dot: graphviz.Digraph) -> None:
    """Add a legend node listing all enum types and their values."""
    s = _DiagramStyle
    enums = _collect_enums()
    if not enums:
        return

    rows: list[str] = []
    rows.append(
        f'<TR><TD COLSPAN="2" BGCOLOR="{s.ENUM_HEADER_BG}" ALIGN="CENTER">'
        f'<FONT COLOR="{s.HEADER_FONT_COLOR}" POINT-SIZE="{s.HEADER_FONT_SIZE}">'
        f"<B>Enums</B></FONT></TD></TR>"
    )

    for name, values in enums.items():
        display_values = values[:8]
        values_str = ", ".join(_esc(v) for v in display_values)
        if len(values) > 8:
            values_str += f", ... (+{len(values) - 8})"
        rows.append(
            f"<TR>"
            f'<TD ALIGN="LEFT"><FONT POINT-SIZE="{s.TYPE_FONT_SIZE}">'
            f"<B>{_esc(name)}</B></FONT></TD>"
            f'<TD ALIGN="LEFT"><FONT COLOR="{s.TYPE_COLOR}" POINT-SIZE="{s.KEY_FONT_SIZE}">'
            f"{values_str}</FONT></TD>"
            f"</TR>"
        )

    label = (
        '<<TABLE BORDER="1" CELLBORDER="0" CELLSPACING="0" CELLPADDING="4">'
        + "".join(rows)
        + "</TABLE>>"
    )

    dot.node("__enums__", label=label)


def _build_color_legend(
    dot: graphviz.Digraph,
    table_groups: dict[str, DiagramGroup | None],
) -> None:
    """Add a color legend node showing domain groupings."""
    s = _DiagramStyle

    group_to_tables: dict[DiagramGroup, list[str]] = defaultdict(list)
    for table_name, group in table_groups.items():
        if group is not None:
            group_to_tables[group].append(table_name)

    rows: list[str] = []
    rows.append(
        f'<TR><TD COLSPAN="2" BGCOLOR="{s.ENUM_HEADER_BG}" ALIGN="CENTER">'
        f'<FONT COLOR="{s.HEADER_FONT_COLOR}" POINT-SIZE="{s.HEADER_FONT_SIZE}">'
        f"<B>Domains</B></FONT></TD></TR>"
    )

    for group, tables in sorted(
        group_to_tables.items(), key=lambda x: len(x[1]), reverse=True
    ):
        color = GROUP_COLORS.get(group, DEFAULT_COLOR)
        tables_str = ", ".join(sorted(tables))
        rows.append(
            f"<TR>"
            f'<TD BGCOLOR="{color}" WIDTH="20"> </TD>'
            f'<TD ALIGN="LEFT"><FONT POINT-SIZE="{s.KEY_FONT_SIZE}">'
            f"<B>{_esc(group.value)}</B>: {_esc(tables_str)}</FONT></TD>"
            f"</TR>"
        )

    label = (
        '<<TABLE BORDER="1" CELLBORDER="0" CELLSPACING="0" CELLPADDING="4">'
        + "".join(rows)
        + "</TABLE>>"
    )

    dot.node("__color_legend__", label=label)


def generate_schema() -> graphviz.Digraph:
    """Build the full ER diagram as a Graphviz Digraph.

    Returns a graphviz.Digraph that can be rendered with:
    - dot.pipe(format="svg") for bytes
    - dot.render(path, format="svg") for file output
    """
    dot = graphviz.Digraph(
        name="IPPER_Schema",
        engine="dot",
        graph_attr={
            "rankdir": "LR",
            "fontname": "Helvetica",
            "fontsize": "14",
            "label": "IPPER Database Schema\nAuto-generated from SQLAlchemy models",
            "labelloc": "t",
            "pad": "0.5",
            "nodesep": "0.6",
            "ranksep": "1.5",
            "splines": "polyline",
            "bgcolor": "white",
            "dpi": "150",
        },
        node_attr={
            "shape": "plaintext",
            "fontname": "Helvetica",
            "fontsize": "10",
        },
        edge_attr={
            "fontname": "Helvetica",
            "fontsize": "8",
        },
    )

    table_groups: dict[str, DiagramGroup | None] = {}

    for table in _iter_tables():
        if table.name in SKIP_TABLES:
            continue
        group = _get_table_group(table)
        color = GROUP_COLORS.get(group, DEFAULT_COLOR) if group else DEFAULT_COLOR
        table_groups[table.name] = group
        _build_table_node(dot, table, color)

    _build_edges(dot)
    _build_enum_legend(dot)
    _build_color_legend(dot, table_groups)

    return dot
