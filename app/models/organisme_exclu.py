"""Organisations that have no access to IPPER: state services and state
operators, which follow their real estate in the Référentiel Technique of the
Direction de l'immobilier de l'État.

Source: the two SIREN lists of ``app/db/data/organisme_exclu``, loaded by
``app.cli.load_organisme_exclu``.
"""

from sqlalchemy import Column, String, Text

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.organisme_exclu_categorie import OrganismeExcluCategorieEnum


class OrganismeExclu(Base):
    """One organisation of the exclusion list.

    Attributes:
        siren: SIREN of the organisation
        nom: name given by the source list, fallback when the external
            lookup of the name fails
        categorie: list the SIREN comes from (OrganismeExcluCategorieEnum)
    """

    __tablename__ = "organisme_exclu"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = {
        "comment": (
            "Organismes exclus d'IPPER : services de l'État et opérateurs de "
            "l'État, qui suivent leur patrimoine dans le Référentiel Technique "
            "de la Direction de l'immobilier de l'État. Un utilisateur dont le "
            "SIRET correspond à l'un de ces SIREN est bloqué à la connexion. "
            "Chargée depuis deux listes de SIREN livrées avec l'application."
        )
    }

    siren = Column(
        String(9),
        primary_key=True,
        comment="SIREN de l'organisme exclu (9 chiffres).",
    )
    nom = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'organisme tel que donné par la liste source ; affiché à "
            "l'utilisateur bloqué quand la recherche du nom par l'API Recherche "
            "Entreprises échoue."
        ),
    )
    categorie = Column(
        String(16),
        nullable=False,
        comment=(
            "Liste dont provient le SIREN : service_etat (services de l'État) ou "
            "operateur_etat (opérateurs de l'État). "
            f"Valeurs : {', '.join(e.value for e in OrganismeExcluCategorieEnum)}."
        ),
    )
