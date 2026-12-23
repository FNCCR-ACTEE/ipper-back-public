"""The single-address-type rule of every site and batiment schema.

A site or a batiment has one address at a time: saving a BAN address clears the
manual one and the other way around, so a payload carrying both is refused with
an error located on ``adresseManuelle``.

The rule reads ``adresse_principale`` from the values already validated, which
means it only holds while that field is declared before ``adresse_manuelle``.
The tests below pin both the declaration order and the located error of every
schema that carries the rule: the API creation and update schemas, the ones of
the ``PATCH /sites/{id}`` target list, and the MCP ones.
"""

from pydantic import BaseModel, ValidationError
import pytest

from app.schemas.batiment import BatimentCreate, BatimentFieldsBase, BatimentUpdate
from app.schemas.site import (
    SiteBatimentCreateItem,
    SiteBatimentUpdateItem,
    SiteCreate,
    SiteCreateBase,
    SiteUpdate,
    SiteUpdateBase,
)
from app.schemas.site_preparation import (
    BatimentMcpCreate,
    BatimentMcpUpdate,
    SiteMcpCreate,
    SiteMcpUpdate,
)


EMPRISE = {
    "type": "MultiPolygon",
    "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
}
"""A valid GeoJSON emprise of the two creation schemas that require one."""

CLE_INTEROP_BAN = "94033_6216_00009"

MINIMAL_PAYLOADS: dict[type[BaseModel], dict] = {
    SiteCreate: {
        "opId": "219400801",
        "nom": "Site",
        "usagePrincipal": "ecole",
        "parcelles": ["94080000AB0123"],
    },
    SiteUpdate: {},
    SiteBatimentCreateItem: {"nom": "Bâtiment", "emprise": EMPRISE, "rnbs": ["RNB001"]},
    SiteBatimentUpdateItem: {"id": "7c9e6679-7425-40de-944b-e07fc1f90ae7"},
    BatimentCreate: {"nom": "Bâtiment", "emprise": EMPRISE, "rnbs": ["RNB001"]},
    BatimentUpdate: {},
    SiteMcpCreate: {
        "opId": "219400801",
        "nom": "Site",
        "usagePrincipal": "ecole",
        "parcelles": ["94080000AB0123"],
    },
    SiteMcpUpdate: {},
    BatimentMcpCreate: {"nom": "Bâtiment", "rnbIds": ["EZ47J89JZ577"]},
    BatimentMcpUpdate: {},
}
"""Smallest payload accepted by each schema carrying the address rule."""

SCHEMAS = [pytest.param(schema, id=schema.__name__) for schema in MINIMAL_PAYLOADS]

RULE_BASES = (SiteCreateBase, SiteUpdateBase, BatimentFieldsBase)
"""Bases declaring both address fields and the single-address-type validator."""


def _inheritors(base: type[BaseModel]):
    """Every schema deriving from ``base``, at any depth."""
    for child in base.__subclasses__():
        yield child
        yield from _inheritors(child)


def test_every_schema_carrying_the_rule_is_covered():
    """GIVEN the schemas inheriting the shared address fields
    WHEN they are enumerated
    THEN each one has a payload here: a schema added later cannot carry the
         rule untested
    """
    carriers = {schema for base in RULE_BASES for schema in _inheritors(base)}

    assert carriers == set(MINIMAL_PAYLOADS)


@pytest.mark.parametrize("schema", SCHEMAS)
def test_adresse_principale_is_declared_before_adresse_manuelle(schema):
    """GIVEN a schema carrying the single-address-type rule
    WHEN its fields are read
    THEN adresse_principale comes before adresse_manuelle: the rule reads it
         from the values already validated, and Pydantic validates in
         declaration order
    """
    fields = list(schema.model_fields)

    assert fields.index("adresse_principale") < fields.index("adresse_manuelle")


@pytest.mark.parametrize("schema", SCHEMAS)
def test_both_address_kinds_name_the_manual_address(schema):
    """GIVEN a payload carrying a BAN address and a manual address
    WHEN it is validated
    THEN the error is located on adresseManuelle, not on the whole body
    """
    payload = MINIMAL_PAYLOADS[schema] | {
        "adressePrincipale": CLE_INTEROP_BAN,
        "adresseManuelle": "Lieu-dit Les Granges",
    }

    with pytest.raises(ValidationError) as exc_info:
        schema.model_validate(payload)

    errors = exc_info.value.errors()
    assert len(errors) == 1, errors
    assert errors[0]["type"] == "value_error.multiple_adresse_types"
    assert errors[0]["loc"] == ("adresseManuelle",)


@pytest.mark.parametrize("schema", SCHEMAS)
@pytest.mark.parametrize(
    "adresse",
    [
        pytest.param({"adressePrincipale": CLE_INTEROP_BAN}, id="ban"),
        pytest.param({"adresseManuelle": "Lieu-dit Les Granges"}, id="manuelle"),
    ],
)
def test_a_single_address_kind_is_accepted(schema, adresse):
    """GIVEN a payload carrying one address kind only
    WHEN it is validated
    THEN it is accepted
    """
    assert schema.model_validate(MINIMAL_PAYLOADS[schema] | adresse) is not None
