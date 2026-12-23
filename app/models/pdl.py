import uuid

from geoalchemy2 import Geometry
from sqlalchemy import (
    UUID,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum


SUBTABLE_ID_COMMENT = "Identifiant du PDL (pdl.id), même valeur que dans la table pdl."


class PDL(Base):
    __tablename__ = "pdl"
    __table_group__ = DiagramGroup.energie

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique du point de livraison (UUID).",
    )
    # Values of PDLClassEnum / EnergyTypeEnum, validated in Python (no
    # PostgreSQL enum type).
    energy_class = Column(
        String(20),
        nullable=False,
        index=True,
        comment=(
            "Classe du PDL, qui indique la table de détail associée (même id) : "
            "electricite → pdl_electricite, gaz_naturel → pdl_gaznaturel, "
            "rcu_rfu → pdl_rcu_rfu, hors_reseau → pdl_gaz_hors_reseau, "
            "eau → pdl_eau. "
            f"Valeurs : {', '.join(e.value for e in PDLClassEnum)}."
        ),
    )
    type_energie = Column(
        String(32),
        nullable=False,
        index=True,
        comment=(
            "Énergie du PDL (rcu = réseau de chaleur urbain, rfu = réseau de "
            "froid urbain). "
            f"Valeurs : {', '.join(e.value for e in EnergyTypeEnum)}."
        ),
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme public titulaire du PDL (organisme_public.id).",
    )

    # The unique index below scopes the number to its energy class, with one
    # exception the index cannot express: a water meter number is unique across
    # the whole organism, energy classes included. That cross-class rule is
    # enforced by app.services.pdl.get_conflicting_pdl_by_identifier, which
    # every write path must call.
    pdl_identifier = Column(
        String(255),
        nullable=False,
        index=True,
        comment=(
            "Numéro du point de livraison : PRM pour l'électricité, PCE pour le "
            "gaz naturel, numéro de compteur pour l'eau. Unique par organisme et "
            "classe de PDL. Un UUID pour les PDL fictifs créés pour porter les "
            "consommations OPERAT (source = operat)."
        ),
    )
    custom_identifier = Column(
        String(255),
        nullable=True,
        index=True,
        comment="Identifiant interne libre du PDL, propre à l'organisme.",
    )

    # Values of MandateStatusEnum, validated in Python.
    mandat_status = Column(
        String(20),
        nullable=False,
        comment=(
            "Statut du mandat de collecte, posé à la création (pending via "
            "l'application, not_applicable pour l'eau et l'import de sites) et "
            "jamais mis à jour ensuite : le consentement de collecte réel est "
            "dans consentement_collecte. "
            f"Valeurs : {', '.join(e.value for e in MandateStatusEnum)}."
        ),
    )

    position = Column(
        Geometry(geometry_type="POINT", srid=SRID_WGS_84),
        comment=(
            "Position géographique du point de livraison (point WGS 84, "
            "EPSG:4326), facultative."
        ),
    )
    description = Column(
        Text(), comment="Description libre du point de livraison, saisie utilisateur."
    )

    identifiant_contrat = Column(
        String(255),
        nullable=True,
        comment="Identifiant du contrat de fourniture, saisie utilisateur.",
    )
    fournisseur = Column(
        String(255),
        nullable=True,
        comment="Fournisseur d'énergie du contrat (texte libre), saisie utilisateur.",
    )
    # Distributor with which a connection was established (e.g. 'enedis'),
    # NULL = no connection. Computed by the backend verification task
    # (see app.services.pdl_enedis.verify_pdl_distributor), never user-editable.
    distributeur = Column(
        String(32),
        nullable=True,
        index=True,
        comment=(
            "Distributeur auprès duquel le point a été trouvé (enedis, grdf), "
            "posé par la vérification automatique, jamais saisi. NULL si aucun "
            "raccordement n'a été vérifié."
        ),
    )
    # Last definitive SGE answer (point found or rejected). A verification
    # never expires: the sweeps skip stamped PDLs unless forced. Never
    # user-editable.
    distributeur_verifie_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure de la dernière réponse définitive du distributeur "
            "(point trouvé ou rejeté). NULL si le point n'a jamais été vérifié."
        ),
    )
    date_debut_contrat = Column(
        Date,
        nullable=True,
        comment="Date de début du contrat de fourniture, saisie utilisateur.",
    )
    date_fin_contrat = Column(
        Date,
        nullable=True,
        comment="Date de fin du contrat de fourniture, saisie utilisateur.",
    )

    unit = Column(
        String(10),
        nullable=False,
        comment=(
            "Unité dans laquelle sont exprimées les consommations saisies et les "
            "livraisons du PDL (kwh imposé pour l'électricité et les réseaux de "
            "chaleur ou de froid, m3 pour l'eau). "
            f"Valeurs : {', '.join(e.value for e in EnergyStorageUnitEnum)}."
        ),
    )

    # Creation origin of the PDL (SourceDonneeEnum): 'operat' = placeholder
    # PDL created by the data team to hold Operat consumptions;
    # 'utilisateur' (default) = created through the app, whether a real
    # Enedis PDL or a user-made placeholder for invoice-based entries.
    source = Column(
        String(32),
        nullable=False,
        server_default="utilisateur",
        comment=(
            "Origine de la création du PDL : utilisateur (créé dans "
            "l'application) ou operat (PDL fictif créé par l'équipe data pour "
            "porter des consommations OPERAT). "
            f"Valeurs : {', '.join(e.value for e in SourceDonneeEnum)}."
        ),
    )

    # What the consumption is attached to (TypeRattachementPDLEnum, validated
    # in Python): sites and buildings through distribution_pdl, or a public
    # lighting armoire through armoire_id (electricity only, no distribution).
    type_rattachement = Column(
        String(32),
        nullable=False,
        server_default=TypeRattachementPDLEnum.sites_batiments.value,
        index=True,
        comment=(
            "Rattachement de la consommation : sites_batiments (répartie sur des "
            "sites ou bâtiments via distribution_pdl) ou armoire_eclairage "
            "(éclairage public, électricité seulement, rattaché à une armoire "
            "via armoire_id, sans répartition). "
            f"Valeurs : {', '.join(e.value for e in TypeRattachementPDLEnum)}."
        ),
    )
    # Public lighting armoire of an ``armoire_eclairage`` PDL, NULL when none
    # was entered. Unique in V1 (one armoire per PDL).
    armoire_id = Column(
        UUID(as_uuid=True),
        ForeignKey("armoire_eclairage.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        comment=(
            "Armoire d'éclairage public du PDL (armoire_eclairage.id). NULL si "
            "aucune armoire n'est saisie ou si le PDL n'est pas d'éclairage public."
        ),
    )

    op = relationship("OrganismePublic", back_populates="pdls")
    armoire = relationship("ArmoireEclairage", back_populates="pdls")
    distribution = relationship(
        "DistributionPDL",
        back_populates="pdl",
        passive_deletes=True,
        order_by="DistributionPDL.created_at, desc(DistributionPDL.percentage)",
    )
    livraisons = relationship(
        "LivraisonPDL",
        back_populates="pdl",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )
    consommations_pdl = relationship(
        "ConsommationPDL",
        back_populates="pdl",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )
    consommations_eau = relationship(
        "ConsommationEau",
        back_populates="pdl",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )
    grdf_droits = relationship(
        "GrdfDroitAcces",
        back_populates="pdl",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index(
            "pdl_pdl_identifier_energy_class_op_id_key",
            "pdl_identifier",
            "energy_class",
            "op_id",
            unique=True,
        ),
        {
            "comment": (
                "Point de livraison (PDL) d'énergie ou compteur d'eau d'un "
                "organisme public : PRM électricité, PCE gaz naturel, point de "
                "réseau de chaleur ou de froid, installation hors réseau "
                "(fioul, propane, bois…) ou compteur d'eau. Les champs propres à "
                "chaque classe (energy_class) sont dans pdl_electricite, "
                "pdl_gaznaturel, pdl_rcu_rfu, pdl_gaz_hors_reseau et pdl_eau "
                "(même id) ; la répartition sur les sites et bâtiments est dans "
                "distribution_pdl."
            )
        },
    )

    __mapper_args__ = {
        "polymorphic_identity": PDLClassEnum.pdl,
        "polymorphic_on": "energy_class",
    }


class PDLNetwork(PDL):
    marque_modele = Column(
        String(255),
        nullable=True,
        comment=(
            "Marque et modèle du compteur, saisie utilisateur. Renseigné "
            "seulement pour les PDL réseau (électricité, gaz naturel, réseau de "
            "chaleur ou de froid)."
        ),
    )
    date_mise_en_service = Column(
        Date,
        nullable=True,
        comment=(
            "Date de mise en service du compteur saisie par l'utilisateur (PDL "
            "réseau seulement)."
        ),
    )

    __mapper_args__ = {
        "polymorphic_abstract": True,
    }


class PDLOffNetwork(PDL):
    __tablename__ = "pdl_gaz_hors_reseau"
    __table_args__ = {
        "comment": (
            "Détail des PDL hors réseau (energy_class = hors_reseau) : énergies "
            "stockées sur place et livrées (fioul, propane, bois, granulés…), "
            "suivies par livraison dans livraison_pdl. Une ligne par PDL."
        )
    }
    id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        primary_key=True,
        comment=SUBTABLE_ID_COMMENT,
    )

    volume_de_stockage = Column(
        Float,
        nullable=True,
        comment=(
            "Capacité de stockage de l'installation (cuve, silo…), saisie "
            "utilisateur facultative, sans unité imposée."
        ),
    )

    __mapper_args__ = {"polymorphic_identity": PDLClassEnum.hors_reseau}


class PDLElectricite(PDLNetwork):
    __tablename__ = "pdl_electricite"
    __table_args__ = {
        "comment": (
            "Détail des PDL électricité (energy_class = electricite) : contrat "
            "et caractéristiques du compteur. Une ligne par PDL."
        )
    }
    id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        primary_key=True,
        comment=SUBTABLE_ID_COMMENT,
    )

    puissance_souscrite = Column(
        Float,
        nullable=True,
        comment="Puissance souscrite du contrat, en kVA, saisie utilisateur.",
    )
    tarif = Column(
        String,
        nullable=True,
        comment=(
            "Tarif du contrat d'électricité (texte libre, par exemple le segment "
            "C5 ou C4), saisie utilisateur."
        ),
    )
    est_communicant = Column(
        Boolean,
        nullable=False,
        default=False,
        comment=(
            "Vrai si le compteur est communicant (télérelevé). Déclaratif à la "
            "saisie, remplacé par la valeur d'Enedis quand la vérification du "
            "point la fournit."
        ),
    )
    description_equipements = Column(
        String(500),
        nullable=True,
        comment="Description libre des équipements alimentés, saisie utilisateur.",
    )

    __mapper_args__ = {"polymorphic_identity": PDLClassEnum.electricite}


class PDLGazNaturel(PDLNetwork):
    __tablename__ = "pdl_gaznaturel"
    id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        primary_key=True,
        comment=SUBTABLE_ID_COMMENT,
    )

    consommation_annuelle_reference = Column(
        Float,
        nullable=True,
        comment=(
            "Consommation annuelle de référence (CAR) du PCE, en kWh. Saisie "
            "utilisateur, puis remplacée par la valeur GRDF quand la "
            "synchronisation la fournit."
        ),
    )
    profil_consommation = Column(
        String,
        nullable=True,
        comment=(
            "Profil de consommation GRDF du PCE. Saisie utilisateur, puis "
            "remplacé par la valeur GRDF quand la synchronisation la fournit."
        ),
    )
    option_tarifaire = Column(
        String,
        nullable=True,
        comment=(
            "Option tarifaire d'acheminement du PCE. Saisie utilisateur, puis "
            "remplacée par la valeur GRDF quand la synchronisation la fournit."
        ),
    )
    est_communicant = Column(
        Boolean,
        nullable=False,
        default=False,
        comment=(
            "Vrai si le compteur est communicant (télérelevé). Déclaratif à la "
            "saisie, remplacé par la valeur déduite de la fréquence de relève "
            "GRDF quand la synchronisation la fournit."
        ),
    )
    # GRDF ADICT technical and contractual data, written by the backend sync
    # (see app.services.pdl_grdf.sync_donnees_contractuelles_techniques),
    # never user-editable. frequence_releve holds a GRDF code
    # (GrdfFrequenceReleveEnum.code_grdf); date_mes is GRDF's commissioning date, kept apart from the
    # user-entered date_mise_en_service.
    frequence_releve = Column(
        String(2),
        nullable=True,
        comment="Fréquence de relève GRDF (6M, 1M, MM, JJ)",
    )
    date_mes = Column(
        Date, nullable=True, comment="Date de mise en service connue de GRDF"
    )
    matricule_compteur = Column(
        String(32),
        nullable=True,
        comment=(
            "Matricule du compteur gaz, synchronisé depuis GRDF (jamais saisi). "
            "NULL tant que GRDF ne l'a pas fourni."
        ),
    )
    # Last successful GRDF answer on the technical or contractual data.
    donnees_ct_synced_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Dernière synchro des données contractuelles et techniques GRDF",
    )

    __table_args__ = (
        CheckConstraint(
            "frequence_releve IN ('6M', '1M', 'MM', 'JJ')",
            name="frequence_releve_valide",
        ),
        {
            "comment": (
                "Détail des PDL gaz naturel (energy_class = gaz_naturel) : "
                "contrat et données techniques, en partie synchronisées depuis "
                "GRDF pour les PCE couverts par un droit d'accès actif. Une ligne "
                "par PDL."
            )
        },
    )

    __mapper_args__ = {"polymorphic_identity": PDLClassEnum.gaz_naturel}


class PDLRCURFU(PDLNetwork):
    __tablename__ = "pdl_rcu_rfu"
    __table_args__ = {
        "comment": (
            "Détail des PDL raccordés à un réseau de chaleur ou de froid urbain "
            "(energy_class = rcu_rfu). Une ligne par PDL."
        )
    }
    id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        primary_key=True,
        comment=SUBTABLE_ID_COMMENT,
    )

    puissance_souscrite = Column(
        Float,
        nullable=True,
        comment=(
            "Puissance souscrite auprès du réseau, saisie utilisateur, sans "
            "unité imposée."
        ),
    )
    prestataire_reseau = Column(
        String(255),
        nullable=True,
        comment="Exploitant du réseau de chaleur ou de froid, saisie utilisateur.",
    )
    sous_station_associee = Column(
        String(255),
        nullable=True,
        comment="Sous-station du réseau qui dessert le point, saisie utilisateur.",
    )

    __mapper_args__ = {"polymorphic_identity": PDLClassEnum.rcu_rfu}


class PDLEau(PDL):
    """Water meter.

    Water has no distributor connection nor metering API: the unit is always
    m³ and the only facts kept are the meter number, the internal identifier,
    the water operator and the description. Its consumptions are annual and
    live in ``consommation_eau``, never in ``consommation_pdl``.
    """

    __tablename__ = "pdl_eau"
    __table_args__ = {
        "comment": (
            "Détail des compteurs d'eau (energy_class = eau). Leurs "
            "consommations sont annuelles, en m³, dans consommation_eau. Une "
            "ligne par compteur."
        )
    }
    id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        primary_key=True,
        comment=SUBTABLE_ID_COMMENT,
    )

    # Water network operator entered by the user (régie, Veolia, Saur…),
    # free text: water has no supplier of record and no computed distributor.
    distributeur_eau = Column(
        String(255),
        nullable=True,
        comment=(
            "Distributeur d'eau (régie, Veolia, Saur…), texte libre saisi par "
            "l'utilisateur."
        ),
    )

    __mapper_args__ = {"polymorphic_identity": PDLClassEnum.eau}


class DistributionPDL(Base):
    """Unified PDL distribution table.

    A PDL is split into one or more rows. Each row carries a ``site_id``;
    rows with ``batiment_id`` set are in **batiments mode** (the building's
    parent site is denormalized into ``site_id``); rows with ``batiment_id``
    NULL are in **sites mode** (only the site is targeted). All rows of a
    given PDL must share the same mode — enforced by the service layer.
    The composite FK ``(batiment_id, site_id) -> batiment(id, site_id)``
    guarantees that a building always belongs to its declared site.
    """

    __tablename__ = "distribution_pdl"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint("percentage BETWEEN 0 AND 100", name="0_100"),
        ForeignKeyConstraint(
            ["batiment_id", "site_id"],
            ["batiment.id", "batiment.site_id"],
            name="distribution_pdl_batiment_site_fkey",
            ondelete="CASCADE",
        ),
        Index(
            "ix_distribution_pdl_pdl_site_unique",
            "pdl_id",
            "site_id",
            unique=True,
            postgresql_where="batiment_id IS NULL",
        ),
        Index(
            "ix_distribution_pdl_pdl_batiment_unique",
            "pdl_id",
            "batiment_id",
            unique=True,
            postgresql_where="batiment_id IS NOT NULL",
        ),
        {
            "comment": (
                "Répartition de la consommation d'un PDL sur des sites ou des "
                "bâtiments, en pourcentage. Toutes les lignes d'un PDL sont soit "
                "par site (batiment_id NULL), soit par bâtiment (batiment_id "
                "renseigné, site_id = site du bâtiment). Le total des "
                "pourcentages d'un PDL ne dépasse pas 100."
            )
        },
    )

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la ligne de répartition (UUID).",
    )
    pdl_id = Column(
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="PDL réparti (pdl.id).",
    )
    site_id = Column(
        UUID(as_uuid=True),
        ForeignKey("site.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment=(
            "Site concerné (site.id). En répartition par bâtiment, site du bâtiment."
        ),
    )
    batiment_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment=(
            "Bâtiment concerné (batiment.id) en répartition par bâtiment ; NULL "
            "en répartition par site."
        ),
    )
    percentage = Column(
        Float(),
        nullable=False,
        comment=(
            "Part de la consommation du PDL affectée à ce site ou bâtiment, en % "
            "(0 à 100)."
        ),
    )

    pdl = relationship("PDL", back_populates="distribution")
    site = relationship("Site", back_populates="distribution_pdls")
    batiment = relationship(
        "Batiment",
        back_populates="distribution_pdls",
        primaryjoin="DistributionPDL.batiment_id == Batiment.id",
        foreign_keys=[batiment_id],
    )
