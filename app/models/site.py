from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.hpe_status import HpeStatusEnum
from app.enums.usage_batiment import UsageBatimentEnum


class Site(Base):
    __tablename__ = "site"
    __table_args__ = {
        "extend_existing": True,
        "comment": (
            "Site du patrimoine d'un organisme public : un ensemble immobilier "
            "(un ou plusieurs bâtiments) sur une ou plusieurs parcelles cadastrales. "
            "Les champs marqués « Calculé » sont recalculés par l'application "
            "à chaque modification des bâtiments, parcelles ou adresses du site."
        ),
    }
    __table_group__ = DiagramGroup.patrimoine
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
        comment="Identifiant technique du site (UUID).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme public qui déclare le site (organisme_public).",
    )
    id_bdnb = Column(
        String(50),
        nullable=True,
        comment=(
            "Identifiant BDNB d'origine du site, servant à la synchronisation "
            "des données. Technique."
        ),
    )
    nom = Column(Text, nullable=False, comment="Nom du site.")
    est_verifie = Column(
        Boolean(),
        default=False,
        nullable=False,
        server_default="FALSE",
        comment=(
            "Vrai quand l'organisme a validé le site. Repasse automatiquement à "
            "faux si le site devient incomplet ou si ses parcelles, bâtiments ou "
            "emprises changent."
        ),
    )
    est_incomplet = Column(
        Boolean(),
        default=True,
        nullable=False,
        server_default="TRUE",
        comment=(
            "Calculé. Vrai s'il manque une donnée obligatoire au site (adresse, "
            "usage, emprise, parcelle) ou à l'un de ses bâtiments (usage, adresse, "
            "surface plancher, chauffé/refroidi, emprise, identifiant RNB)."
        ),
    )
    # Internal fallback, neither exposed nor editable through the API/UI: set
    # directly in the database (see recompute_total_site_surface).
    surface_plancher = Column(
        Float,
        nullable=True,
        default=None,
        comment=(
            "Surface plancher de repli du site, en m². Renseignée directement en "
            "base (ni API ni interface) ; utilisée pour surface_totale quand aucun "
            "bâtiment n'a de surface plancher."
        ),
    )
    surface_totale = Column(
        Float,
        nullable=True,
        default=None,
        comment=(
            "Calculé. Surface du site en m² : somme des surfaces plancher des "
            "bâtiments ; à défaut surface_plancher du site ; 0 si le site n'a "
            "aucun bâtiment ; NULL si aucune surface n'est connue."
        ),
    )
    surfaces_manquantes = Column(
        Integer,
        nullable=True,
        default=None,
        comment=(
            "Calculé. Nombre de bâtiments du site sans surface plancher ; NULL si "
            "le site n'a aucun bâtiment."
        ),
    )
    niveau_hpe = Column(
        String(20),
        nullable=True,
        default=None,
        comment=(
            "Calculé. Niveau de haute performance énergétique du site : le statut "
            "le moins avancé parmi ses bâtiments ; NULL si le site n'a aucun "
            f"bâtiment. Valeurs : {', '.join(e.value for e in HpeStatusEnum)}."
        ),
    )
    usage_principal = Column(
        String(50),
        nullable=True,
        comment=(
            "Usage principal du site (saisi ou importé). "
            f"Valeurs : {', '.join(UsageBatimentEnum)}."
        ),
    )
    emprise = Column(
        Geometry("MULTIPOLYGON", srid=SRID_WGS_84),
        nullable=True,
        comment="Emprise géographique du site (MULTIPOLYGON, WGS 84 / EPSG:4326).",
    )
    adresse_principale_id = Column(
        ForeignKey("adresse.cle_interop_ban", ondelete="RESTRICT"),
        nullable=True,
        index=True,
        comment=(
            "Adresse principale du site : clé d'interopérabilité BAN "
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
    parcelles_import = Column(
        Text,
        nullable=True,
        default=None,
        comment=(
            "Parcelles cadastrales brutes du fichier d'import, non normalisées "
            "(traçabilité). Les parcelles retenues sont dans site_parcelle."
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

    est_non_localise = Column(
        Boolean(),
        default=True,
        nullable=False,
        server_default="TRUE",
        comment=(
            "Calculé. Vrai si aucune parcelle cadastrale n'est rattachée au site "
            "(site_parcelle)."
        ),
    )

    # Climatic adjustment: weather station assigned by the rule of
    # docs/dju-ajustement-climatique.md § 5 (NUM_POSTE), altitude of the
    # representative point of the emprise (IGN), and when both were set.
    # Cached: recomputed by the refresh task when the emprise or the
    # main address changes.
    station_meteo_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment=(
            "Calculé. Station Météo-France (numéro de poste, station_meteo) "
            "utilisée pour l'ajustement climatique des consommations (DJU). "
            "Recalculée quand l'emprise ou l'adresse du site change."
        ),
    )
    altitude_m = Column(
        Integer,
        nullable=True,
        comment=(
            "Calculé. Altitude en mètres du point représentatif de l'emprise "
            "(IGN), utilisée pour choisir la station météo."
        ),
    )
    station_affectee_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure de la dernière affectation de la station et de l'altitude."
        ),
    )
    # Calculé : motif d'absence d'ajustement climatique au dernier recalcul
    # (AjustementAbsenceEnum, the site-level reasons of _motif_absence_du_site),
    # NULL when the site is adjusted or has nothing to correct. Written by
    # compute_site_factors only, so NULL until the first recompute; read by the
    # site list and its filter, the site detail computes it from the loaded site.
    motif_ajustement = Column(
        String(40),
        nullable=True,
        comment=(
            "Calculé. Motif d'absence d'ajustement climatique au dernier recalcul "
            "(site_non_localise, site_sans_station, usage_non_renseigne, "
            "usage_sans_categorie, normale_insuffisante, "
            "site_sans_surface_chauffee), NULL = ajusté ou rien à corriger. "
            "Lu par la liste des sites ; le détail le recalcule à la volée."
        ),
    )

    adresse_principale = relationship("Adresse", back_populates="sites")
    station_meteo = relationship("StationMeteo")
    ajustements_climatiques = relationship(
        "AjustementClimatique", back_populates="site", passive_deletes=True
    )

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

    batiments = relationship(
        "Batiment",
        back_populates="site",
        passive_deletes=True,
        order_by="Batiment.nom.asc(), Batiment.id.asc()",
    )
    distribution_pdls = relationship(
        "DistributionPDL",
        back_populates="site",
        passive_deletes=True,
    )
    site_parcelles = relationship(
        "SiteParcelle", back_populates="site", passive_deletes=True
    )

    @property
    def pdls(self):
        """Distinct PDLs associated with this site through distribution_pdl.

        Whether the PDL is in batiments or sites mode, the per-row site_id
        denormalization makes the lookup trivial: deduplicate the PDLs of
        ``distribution_pdls`` by id. Caller must eager-load ``distribution_pdls``
        and their ``pdl`` relationship.
        """
        seen: dict = {}
        for distribution in self.distribution_pdls:
            pdl = distribution.pdl
            if pdl is not None:
                seen.setdefault(pdl.id, pdl)
        return list(seen.values())

    @property
    def parcelles(self) -> list[str]:
        return [p.reference_cadastrale for p in self.site_parcelles]


class SiteParcelle(Base):
    __tablename__ = "site_parcelle"
    __table_group__ = DiagramGroup.patrimoine
    __table_args__ = {
        "comment": (
            "Parcelles cadastrales sur lesquelles se trouve un site. Un site sans "
            "parcelle est considéré comme non localisé (site.est_non_localise)."
        )
    }

    site_id = Column(
        UUID(as_uuid=True),
        ForeignKey("site.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        index=True,
        comment="Site concerné (site.id).",
    )
    reference_cadastrale = Column(
        String(255),
        primary_key=True,
        nullable=False,
        index=True,
        comment="Référence cadastrale de la parcelle (voir referentiel_parcelle).",
    )

    site = relationship("Site", back_populates="site_parcelles")
