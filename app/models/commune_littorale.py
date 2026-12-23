"""Communes of the "loi littoral" list, used by the weather station
assignment rule: a site in a maritime commune gets the ``Littoral`` station
of its département when there is one.

Source: list of the ministry of ecological transition (observatoire des
territoires), loaded from ``app/db/data/dju/communes_loi_littoral.xlsx``.
"""

from sqlalchemy import CheckConstraint, Column, String, Text

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class CommuneLittorale(Base):
    """One commune of the loi littoral list.

    Attributes:
        code_insee: INSEE code of the commune (2017 vintage)
        nom_commune: commune name
        classement: Mer, Estuaire or Lac; only Mer and Estuaire count as
            maritime for the station rule
        motif: legal ground of the listing
    """

    __tablename__ = "commune_littorale"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        CheckConstraint(
            "classement IN ('Mer', 'Estuaire', 'Lac')",
            name="classement_valide",
        ),
        {
            "comment": (
                "Communes de la liste officielle « loi littoral » (ministère de "
                "la Transition écologique, version de 2017). Un site d'une "
                "commune maritime reçoit la station météo Littoral de son "
                "département quand elle existe. Une commune nouvelle créée "
                "depuis 2017 n'y figure pas."
            )
        },
    )

    code_insee = Column(
        String(5),
        primary_key=True,
        comment="Code INSEE de la commune (codes en vigueur en 2017).",
    )
    nom_commune = Column(Text, nullable=False, comment="Nom de la commune.")
    classement = Column(
        String(8),
        nullable=False,
        comment=(
            "Type de rivage : Mer, Estuaire ou Lac. Seules Mer et Estuaire "
            "comptent comme commune maritime pour le choix de la station météo."
        ),
    )
    motif = Column(
        Text,
        nullable=True,
        comment="Fondement juridique du classement, tel que donné par la liste.",
    )
