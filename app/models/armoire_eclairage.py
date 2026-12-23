"""Public lighting armoire (armoire d'éclairage public).

The armoire a public lighting PDL (PDL with ``type_rattachement =
armoire_eclairage``) is attached to, instead of sites and buildings. It holds
the user-given name and the BAN address of the armoire.

The link is carried by ``pdl.armoire_id``: one armoire per PDL in V1 (unique
index), several PDLs per armoire later by dropping that index, without any
data migration. An armoire always carries a name or an address.
"""

import uuid

from sqlalchemy import UUID, CheckConstraint, Column, ForeignKey, String, Text
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class ArmoireEclairage(Base):
    __tablename__ = "armoire_eclairage"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint(
            "nom IS NOT NULL OR adresse_principale_id IS NOT NULL",
            name="nom_ou_adresse",
        ),
        {
            "comment": (
                "Armoire de commande d'éclairage public d'un organisme public. Un "
                "PDL électricité d'éclairage public y est rattaché (pdl.armoire_id) "
                "au lieu de sites et bâtiments. Une armoire a toujours un nom ou "
                "une adresse."
            )
        },
    )

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'armoire (UUID).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme public de l'armoire (organisme_public.id).",
    )
    nom = Column(
        Text,
        nullable=True,
        comment="Nom donné à l'armoire par l'utilisateur. NULL si non saisi.",
    )
    adresse_principale_id = Column(
        ForeignKey("adresse.cle_interop_ban", ondelete="RESTRICT"),
        nullable=True,
        index=True,
        comment=(
            "Adresse BAN de l'armoire (adresse.cle_interop_ban). NULL si non saisie."
        ),
    )

    adresse_principale = relationship("Adresse", back_populates="armoires")
    # passive_deletes: the database nulls pdl.armoire_id (ON DELETE SET NULL)
    pdls = relationship("PDL", back_populates="armoire", passive_deletes=True)

    def __repr__(self) -> str:
        return f"<ArmoireEclairage(id={self.id}, nom={self.nom})>"
