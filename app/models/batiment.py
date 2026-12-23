import uuid

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import column_property, relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.hpe_status import HpeStatusEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.enums.usage_batiment import UsageBatimentEnum

# Import direct (et non une référence par chaîne) : ``column_property`` a besoin
# des colonnes du modèle. Pas de cycle : organisme_public n'importe aucun modèle.
from app.models.organisme_public import OrganismePublic


class BatimentRNB(Base):
    __tablename__ = "batiment_rnb"
    __table_group__ = DiagramGroup.patrimoine
    __table_args__ = {
        "comment": (
            "Identifiants RNB (Référentiel national des bâtiments) rattachés à un "
            "bâtiment. Un bâtiment peut correspondre à plusieurs identifiants RNB."
        )
    }

    batiment_id = Column(
        UUID(as_uuid=True),
        ForeignKey("batiment.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        index=True,
        comment="Bâtiment concerné (batiment.id).",
    )
    rnb_id = Column(
        String(15),
        primary_key=True,
        nullable=False,
        index=True,
        comment="Identifiant RNB du bâtiment (voir referentiel_rnb).",
    )

    batiment = relationship("Batiment", back_populates="batiment_rnbs")


class Batiment(Base):
    __tablename__ = "batiment"
    __table_group__ = DiagramGroup.patrimoine
    __table_args__ = (
        CheckConstraint(
            "niveau_hpe IN ('non_renseigne', 'non_atteint', 'en_cours', 'atteint')",
            name="check_niveau_hpe_valid",
        ),
        CheckConstraint(
            "surface_plancher > 0",
            name="ck_batiment_surface_plancher_positive",
        ),
        CheckConstraint(
            "surface_chauffee IS NULL OR surface_chauffee >= 0",
            name="ck_batiment_surface_chauffee_positive",
        ),
        CheckConstraint(
            "surface_refroidie IS NULL OR surface_refroidie >= 0",
            name="ck_batiment_surface_refroidie_positive",
        ),
        # Required as a target for the composite FK from distribution_pdl
        # (batiment_id, site_id) -> batiment (id, site_id).
        UniqueConstraint("id", "site_id", name="uq_batiment_id_site_id"),
        {
            "comment": (
                "Bâtiment d'un site du patrimoine (site_id) : usage, occupation, "
                "surfaces et statut de haute performance énergétique (HPE). Les "
                "valeurs du site (surface_totale, niveau_hpe…) sont calculées à "
                "partir de ses bâtiments."
            )
        },
    )
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique du bâtiment (UUID).",
    )
    site_id = Column(
        UUID(as_uuid=True),
        ForeignKey("site.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Site auquel appartient le bâtiment (site.id).",
    )
    id_bdnb = Column(
        String(50),
        nullable=True,
        comment=(
            "Identifiant BDNB d'origine du bâtiment, servant à la synchronisation "
            "des données. Technique."
        ),
    )
    id_metier = Column(
        Text,
        nullable=True,
        server_default=None,
        comment="Identifiant métier libre du bâtiment, propre à l'organisme.",
    )
    nom = Column(Text, nullable=False, comment="Nom du bâtiment.")
    usage_principal = Column(
        String(50),
        nullable=True,
        comment=(
            f"Usage principal du bâtiment. Valeurs : {', '.join(UsageBatimentEnum)}."
        ),
    )
    annee_construction = Column(
        Integer, nullable=True, comment="Année de construction du bâtiment."
    )
    siren_proprietaire = Column(
        Text,
        nullable=True,
        comment=(
            "SIREN du propriétaire du bâtiment, vérifié à la saisie dans "
            "organisme_public ou, à défaut, auprès de l'API Recherche Entreprises. "
            "Le propriétaire n'est pas forcément un organisme public IPPER : pas de "
            "clé étrangère, utiliser une jointure externe (LEFT JOIN) vers "
            "organisme_public."
        ),
    )
    siren_occupant = Column(
        Text,
        nullable=True,
        comment=(
            "SIREN de l'occupant principal du bâtiment, vérifié à la saisie dans "
            "organisme_public ou, à défaut, auprès de l'API Recherche Entreprises. "
            "L'occupant n'est pas forcément un organisme public IPPER : pas de clé "
            "étrangère, utiliser une jointure externe (LEFT JOIN) vers "
            "organisme_public."
        ),
    )
    est_occupation_totale = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le bâtiment est occupé à 100 % par son propriétaire ; NULL si "
            "non renseigné."
        ),
    )
    # NULL = surface non renseignée (0 is normalized to NULL at input)
    surface_plancher = Column(
        Float,
        nullable=True,
        default=None,
        comment=(
            "Surface plancher totale du bâtiment, en m². NULL si non renseignée "
            "(une saisie à 0 est ramenée à NULL)."
        ),
    )
    # Origin of surface_plancher. NULL when there is no surface: a source
    # would otherwise describe a value that does not exist.
    source_surface_plancher = Column(
        String(32),
        nullable=True,
        comment=(
            "Origine de surface_plancher : utilisateur (saisie ou import dans "
            "l'application), urbs (jeu URBS, majorité du parc), operat ou bdnb "
            "(posées par l'équipe data). NULL quand il n'y a pas de surface. "
            f"Valeurs : {', '.join(e.value for e in SourceDonneeEnum)}."
        ),
    )
    surface_chauffee = Column(
        Float,
        nullable=True,
        default=None,
        comment="Surface chauffée du bâtiment, en m². NULL si non renseignée.",
    )
    surface_refroidie = Column(
        Float,
        nullable=True,
        default=None,
        comment=(
            "Surface refroidie du bâtiment, en m². NULL si non renseignée : "
            "l'ajustement climatique prend alors la surface chauffée."
        ),
    )
    # NULL = non renseigné, the default whatever the entry point (form,
    # import, API); false is a deliberate "not heated nor cooled"
    est_chauffe_refroidi = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le bâtiment est chauffé et/ou refroidi, faux s'il ne l'est "
            "pas (choix explicite) ; NULL si non renseigné (valeur par défaut)."
        ),
    )
    emprise = Column(
        Geometry("MULTIPOLYGON", srid=SRID_WGS_84),
        nullable=True,
        comment=(
            "Emprise géographique du bâtiment (MULTIPOLYGON, WGS 84 / EPSG:4326)."
        ),
    )
    adresse_principale_id = Column(
        ForeignKey("adresse.cle_interop_ban", ondelete="RESTRICT"),
        nullable=True,
        index=True,
        comment=(
            "Adresse principale du bâtiment : clé d'interopérabilité BAN "
            "(adresse.cle_interop_ban). Exclusive avec adresse_manuelle."
        ),
    )

    # Raw, non-normalized fields coming from imports
    adresse_label_import = Column(
        Text,
        nullable=True,
        default=None,
        comment="Adresse brute du fichier d'import, non normalisée (traçabilité).",
    )
    code_postal_import = Column(
        Text,
        nullable=True,
        default=None,
        comment="Code postal brut du fichier d'import, non normalisé (traçabilité).",
    )
    nom_commune_import = Column(
        Text,
        nullable=True,
        default=None,
        comment="Commune brute du fichier d'import, non normalisée (traçabilité).",
    )
    rnbs_import = Column(
        Text,
        nullable=True,
        default=None,
        comment=(
            "Identifiants RNB bruts du fichier d'import, non normalisés "
            "(traçabilité). Les identifiants retenus sont dans batiment_rnb."
        ),
    )

    # Free-text address typed by the user when no BAN address fits. Mutually
    # exclusive with adresse_principale_id (enforced by the service layer).
    adresse_manuelle = Column(
        Text,
        nullable=True,
        default=None,
        comment=(
            "Adresse libre saisie quand aucune adresse BAN ne convient. Exclusive "
            "avec adresse_principale_id."
        ),
    )

    site = relationship("Site", back_populates="batiments")

    @property
    def adresse_import(self):
        if not any(
            [
                self.adresse_label_import,
                self.code_postal_import,
                self.nom_commune_import,
            ]
        ):
            return None
        return {
            "label": self.adresse_label_import,
            "code_postal": self.code_postal_import,
            "nom_commune": self.nom_commune_import,
        }

    batiment_rnbs = relationship(
        "BatimentRNB", back_populates="batiment", passive_deletes=True
    )

    @property
    def rnbs(self) -> list[str]:
        return [r.rnb_id for r in self.batiment_rnbs]

    adresse_principale = relationship("Adresse", back_populates="batiments")

    # Raison sociale = ``organisme_public.nom`` du SIREN correspondant.
    # Dénormalisation *à la lecture*, calculée dans le SELECT lui-même par deux
    # sous-requêtes scalaires sur la PK du référentiel : pas de FK (un SIREN peut
    # être valide via le référentiel externe sans ligne organisme_public), pas de
    # jointure sur ``organisme_public`` (donc ni multiplication de lignes, ni
    # rapatriement de la géométrie de l'OP, qui peut peser plusieurs Mo).
    # Coût mesuré : deux sondes d'index PK par ligne, soit environ deux fois le
    # coût d'une jointure — négligeable, et sans commune mesure avec le
    # rapatriement de la géométrie. Ne pas revenir à une jointure sur
    # organisme_public sans restreindre les colonnes chargées (load_only).
    # SQLAlchemy invalide ces attributs à chaque flush de l'objet : après un
    # changement de SIREN, la lecture suivante renvoie le nouveau nom, jamais une
    # valeur figée en identity map. Conséquence : tout objet qui vient d'être
    # flushé doit être relu (re-requête ou refresh) avant sérialisation, sinon la
    # lecture déclenche un SELECT implicite (interdit en session async).
    # NULL si aucun SIREN ou si le SIREN est inconnu du référentiel (aucun appel
    # externe n'est fait à la lecture).
    raison_sociale_proprietaire = column_property(
        select(OrganismePublic.nom)
        .where(OrganismePublic.id == siren_proprietaire)
        .correlate_except(OrganismePublic)
        .scalar_subquery()
    )
    raison_sociale_occupant = column_property(
        select(OrganismePublic.nom)
        .where(OrganismePublic.id == siren_occupant)
        .correlate_except(OrganismePublic)
        .scalar_subquery()
    )

    distribution_pdls = relationship(
        "DistributionPDL",
        back_populates="batiment",
        passive_deletes=True,
        primaryjoin="DistributionPDL.batiment_id == Batiment.id",
        foreign_keys="DistributionPDL.batiment_id",
    )

    # Champs HPE (Haute Performance Énergétique)
    niveau_hpe = Column(
        String(20),
        nullable=False,
        default="non_renseigne",
        comment=(
            "Statut de haute performance énergétique (HPE) du bâtiment. "
            f"Valeurs : {', '.join(e.value for e in HpeStatusEnum)}."
        ),
    )
    reference_audit = Column(
        String(20),
        nullable=True,
        comment="Référence de l'audit énergétique (statut HPE en_cours).",
    )
    date_realisation_audit = Column(
        Date,
        nullable=True,
        comment="Date de réalisation de l'audit énergétique (statut HPE en_cours).",
    )
    date_envisagee_atteinte_hpe = Column(
        Date,
        nullable=True,
        comment="Date prévue d'atteinte du niveau HPE (statut HPE en_cours).",
    )
    date_atteinte_hpe = Column(
        Date,
        nullable=True,
        comment="Date d'atteinte du niveau HPE (statut HPE atteint).",
    )
