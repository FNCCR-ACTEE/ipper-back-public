"""Pydantic models of the GRDF ADICT requests and answers.

Typed on the swagger PROD v1.9 and on the sandbox dataset (JDD BAS v1.4), which
is richer than the swagger for the contractual and technical data. Identifiers
are required, every other field is optional: GRDF leaves most of them ``null``
depending on the meter frequency and the data perimeter. Unknown fields are
ignored. ``Vrai``/``Faux`` strings are read as booleans.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
import re
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from app.constants.pattern import GRDF_PCE_PATTERN


_PCE_RE = re.compile(GRDF_PCE_PATTERN)

#: Maximum number of PCE in one ``POST /droits_acces`` filter.
MAX_PCE_PER_CONSULTATION = 1000


def _vrai_faux_to_bool(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("vrai", "true", "1"):
        return True
    if text in ("faux", "false", "0"):
        return False
    raise ValueError(f"Booléen GRDF attendu ('Vrai' ou 'Faux'), reçu {value!r}.")


def _to_str(value: Any) -> Any:
    # GRDF sometimes emits its codes as numbers.
    return str(value) if isinstance(value, int) else value


VraiFaux = Annotated[bool | None, BeforeValidator(_vrai_faux_to_bool)]
CodeStr = Annotated[str, BeforeValidator(_to_str)]


class RoleTiers(StrEnum):
    """Role of the third party requesting an access right on a PCE."""

    AUTORISE_CONTRAT_FOURNITURE = "AUTORISE_CONTRAT_FOURNITURE"
    DETENTEUR_CONTRAT_FOURNITURE = "DETENTEUR_CONTRAT_FOURNITURE"
    AUTORISE_CONTRAT_INJECTION = "AUTORISE_CONTRAT_INJECTION"
    DETENTEUR_CONTRAT_INJECTION = "DETENTEUR_CONTRAT_INJECTION"


class _GrdfModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


# -- requests ---------------------------------------------------------------


@dataclass(frozen=True)
class PreuveFichier:
    """One proof file sent with ``PUT /droit_acces/{id}/preuves``."""

    filename: str
    content: bytes
    content_type: str = "application/pdf"


class Token(_GrdfModel):
    """Answer of the OAuth2 token endpoint."""

    access_token: str
    expires_in: int = Field(default=4 * 3600, description="Lifetime in seconds")
    token_type: str = "Bearer"
    scope: str | None = None


class PeriodeQuery(BaseModel):
    """Period parameters of the consumption / injection endpoints.

    Exactly one of the two forms is accepted:
    - ``periode``: ``2019``, ``2019-01`` or ``2019-W03``
    - ``date_debut`` + ``date_fin`` (``YYYY-MM-DD``)
    """

    model_config = ConfigDict(frozen=True)

    periode: str | None = None
    date_debut: date | None = None
    date_fin: date | None = None

    @model_validator(mode="after")
    def _exactly_one_form(self) -> Self:
        has_periode = self.periode is not None
        has_dates = self.date_debut is not None or self.date_fin is not None
        if has_periode and has_dates:
            raise ValueError(
                "Utiliser soit 'periode', soit 'date_debut'/'date_fin', pas les deux."
            )
        if not has_periode and not has_dates:
            raise ValueError("Renseigner 'periode' ou 'date_debut'/'date_fin'.")
        if has_dates and (self.date_debut is None or self.date_fin is None):
            raise ValueError(
                "'date_debut' et 'date_fin' doivent être fournis ensemble."
            )
        if has_dates and self.date_debut > self.date_fin:  # type: ignore[operator]
            raise ValueError("'date_debut' doit précéder 'date_fin'.")
        return self

    def to_params(self) -> dict[str, str]:
        """Query string parameters of the request."""
        if self.periode is not None:
            return {"periode": self.periode}
        return {
            "date_debut": self.date_debut.isoformat(),  # type: ignore[union-attr]
            "date_fin": self.date_fin.isoformat(),  # type: ignore[union-attr]
        }

    def __str__(self) -> str:
        return " ".join(f"{k}={v}" for k, v in self.to_params().items())


class DemandeDroitAcces(BaseModel):
    """Body of ``PUT /pce/{pce}/droit_acces`` (swagger ``demander_acces_in``).

    Exactly one of ``nom_titulaire`` (natural person) or ``raison_sociale``
    (legal entity) must be set. ``code_postal`` is the one of the PCE. The
    consumption perimeter dates are expected for the supply roles, the
    injection ones for the injection roles (GRDF validates them).
    """

    model_config = ConfigDict(frozen=True)

    role_tiers: RoleTiers
    nom_titulaire: str | None = None
    raison_sociale: str | None = None
    code_postal: str
    courriel_titulaire: str
    numero_telephone_mobile_titulaire: str | None = None
    date_debut_droit_acces: date
    date_fin_droit_acces: date
    perim_donnees_conso_debut: date | None = None
    perim_donnees_conso_fin: date | None = None
    perim_donnees_inj_debut: date | None = None
    perim_donnees_inj_fin: date | None = None
    perim_donnees_contractuelles: bool = True
    perim_donnees_techniques: bool = True
    perim_donnees_informatives: bool = False
    perim_donnees_publiees: bool = True

    @model_validator(mode="after")
    def _one_titulaire(self) -> Self:
        if bool(self.nom_titulaire) == bool(self.raison_sociale):
            raise ValueError(
                "Renseigner exactement un de 'nom_titulaire' ou 'raison_sociale'."
            )
        if self.date_debut_droit_acces > self.date_fin_droit_acces:
            raise ValueError(
                "'date_debut_droit_acces' doit précéder 'date_fin_droit_acces'."
            )
        return self

    @field_serializer(
        "perim_donnees_contractuelles",
        "perim_donnees_techniques",
        "perim_donnees_informatives",
        "perim_donnees_publiees",
    )
    def _serialize_perim(self, value: bool) -> str:
        return "Vrai" if value else "Faux"

    def to_payload(self) -> dict[str, Any]:
        """JSON body expected by GRDF (unset fields omitted, dates ISO)."""
        return self.model_dump(mode="json", exclude_none=True)


class ListeAccesIn(BaseModel):
    """Filter of ``POST /droits_acces`` (swagger ``liste_acces_in``).

    Every field is optional and cumulative; ``id_pce`` holds at most
    ``MAX_PCE_PER_CONSULTATION`` identifiers.
    """

    model_config = ConfigDict(frozen=True)

    id_pce: list[str] | None = Field(default=None, max_length=MAX_PCE_PER_CONSULTATION)
    role_tiers: RoleTiers | None = None
    etat_droit_acces: str | None = None
    statut_controle_preuve: str | None = None

    @field_validator("id_pce")
    @classmethod
    def _valid_pce(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        invalid = [pce for pce in value if not _PCE_RE.match(pce)]
        if invalid:
            raise ValueError(f"Identifiants PCE invalides : {invalid[:5]!r}.")
        return value

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


# -- access rights ----------------------------------------------------------


class StatutTraitement(_GrdfModel):
    """Answer of the access-right write endpoints (PATCH revocation, PUT proofs)."""

    code_statut_traitement: CodeStr
    message_retour_traitement: str | None = None


class DemandeDroitAccesResult(StatutTraitement):
    """Answer of ``PUT /pce/{pce}/droit_acces`` (201, swagger ``demander_acces_out``)."""

    id_pce: str | None = None
    role_tiers: str | None = None
    id_droit_acces: str | None = None
    etat_droit_acces: str | None = None
    date_creation_droit_acces: datetime | None = None
    date_debut_droit_acces: date | None = None
    date_fin_droit_acces: date | None = None
    nom_titulaire: str | None = None
    raison_sociale_du_titulaire: str | None = None
    courriel_titulaire: str | None = None
    numero_telephone_mobile_titulaire: str | None = None
    code_postal: str | None = None
    perim_donnees_conso_debut: date | None = None
    perim_donnees_conso_fin: date | None = None
    perim_donnees_inj_debut: date | None = None
    perim_donnees_inj_fin: date | None = None
    perim_donnees_contractuelles: VraiFaux = None
    perim_donnees_techniques: VraiFaux = None
    perim_donnees_informatives: VraiFaux = None
    perim_donnees_publiees: VraiFaux = None
    parcours: str | None = None


class DroitAcces(_GrdfModel):
    """One access right as listed by ``GET``/``POST /droits_acces`` (swagger
    ``liste_acces_out``, 30 fields)."""

    id_droit_acces: str
    id_pce: str
    role_tiers: str | None = None
    raison_sociale_du_tiers: str | None = None
    nom_titulaire: str | None = None
    raison_sociale_du_titulaire: str | None = None
    courriel_titulaire: str | None = None
    numero_telephone_mobile_titulaire: str | None = None
    code_postal: str | None = None
    date_debut_droit_acces: date | None = None
    date_fin_droit_acces: date | None = None
    perim_donnees_conso_debut: date | None = None
    perim_donnees_conso_fin: date | None = None
    perim_donnees_inj_debut: date | None = None
    perim_donnees_inj_fin: date | None = None
    perim_donnees_contractuelles: VraiFaux = None
    perim_donnees_techniques: VraiFaux = None
    perim_donnees_informatives: VraiFaux = None
    perim_donnees_publiees: VraiFaux = None
    date_creation: datetime | None = None
    etat_droit_acces: str | None = None
    date_revocation: datetime | None = None
    source_revocation: str | None = None
    date_passage_a_obsolete: datetime | None = None
    source_passage_a_obsolete: str | None = None
    date_passage_a_refuse: datetime | None = None
    source_passage_a_refuse: str | None = None
    parcours: str | None = None
    statut_controle_preuve: str | None = None
    date_limite_transmission_preuve: date | None = None


# -- consumption / injection streams ----------------------------------------


class StatutRestitution(_GrdfModel):
    """Status block of a data answer: ``null`` on success, else a GRDF code
    (7 digits) and its message."""

    code: CodeStr
    message: str | None = None


class PceRef(_GrdfModel):
    id_pce: str


class Periode(_GrdfModel):
    valeur: str | None = None
    date_debut: date | None = None
    date_fin: date | None = None


class IndexValeur(_GrdfModel):
    valeur_index: float | None = None
    horodate_index: datetime | None = Field(default=None, alias="horodate_Index")


class Releve(_GrdfModel):
    """Start or end reading of a period block (``releve_debut``/``releve_fin``)."""

    date_releve: datetime | None = None
    raison_releve: str | None = None
    libelle_raison_releve: str | None = None
    qualite_releve: str | None = None
    statut_releve: str | None = None
    index_brut_debut: IndexValeur | None = None
    index_converti_debut: IndexValeur | None = None
    index_brut_fin: IndexValeur | None = None
    index_converti_fin: IndexValeur | None = None


class CoeffCalcul(_GrdfModel):
    coeff_pta: float | None = None
    valeur_pcs: float | None = None
    coeff_conversion: float | None = None


class _Mesure(_GrdfModel):
    flag_retour_zero: VraiFaux = None
    volume_brut: float | None = None
    coeff_calcul: CoeffCalcul | None = None
    volume_converti: float | None = None
    energie: float | None = Field(default=None, description="kWh")
    sens_flux_gaz: str | None = None
    journee_gaziere: date | None = None


class Consommation(_Mesure):
    """``consommation`` block of the published / informative consumption streams."""

    date_debut_consommation: datetime | None = None
    date_fin_consommation: datetime | None = None
    type_qualif_conso: str | None = None
    statut_conso: str | None = None
    type_conso: str | None = None


class Injection(_Mesure):
    """``injection`` block of the published injection stream."""

    date_debut_injection: datetime | None = None
    date_fin_injection: datetime | None = None
    type_qualif_injection: str | None = None
    statut_injection: str | None = None
    type_injection: str | None = None


class BordereauPublication(_GrdfModel):
    date_debut_bordereau: datetime | None = None
    date_fin_bordereau: datetime | None = None
    nb_jour_gazier: int | None = None


class ReleveConso(_GrdfModel):
    """One NDJSON line (period block) of the consumption / injection endpoints.

    The client only returns blocks carrying data: a block whose
    ``statut_restitution`` is set is either dropped (no data on the period)
    or turned into a typed exception.
    """

    pce: PceRef
    periode: Periode | None = None
    releve_debut: Releve | None = None
    releve_fin: Releve | None = None
    consommation: Consommation | None = None
    injection: Injection | None = None
    bordereau_publication: BordereauPublication | None = None
    statut_restitution: StatutRestitution | None = None

    @property
    def mesure(self) -> Consommation | Injection | None:
        """Whichever of ``consommation`` / ``injection`` the block carries."""
        return self.consommation if self.consommation is not None else self.injection


# -- contractual / technical data -------------------------------------------


class Car(_GrdfModel):
    car_actuelle: float | None = None
    car_future: float | None = None


class Cja(_GrdfModel):
    cja: float | None = None
    cja_journaliere: float | None = None
    cja_mensuelle: float | None = None


class Profil(_GrdfModel):
    date_debut_profil_type_actuel: date | None = None
    date_fin_profil_type_actuel: date | None = None
    profil_type_actuel: str | None = None
    profil_type_futur: str | None = None


class Modulation(_GrdfModel):
    modulation_n_1: float | None = None
    modulation_n_2: float | None = None
    modulation_n_3: float | None = None
    assiette: float | None = None


class DonneesContractuelles(_GrdfModel):
    date_mes: date | None = None
    tarif_acheminement: str | None = None
    date_publication: date | None = None
    consommation_journaliere_plafond: float | None = None
    car: Car | None = None
    cja: Cja | None = None
    profil: Profil | None = None
    modulation: Modulation | None = None


class DonneesContractuellesResponse(_GrdfModel):
    """Answer of ``GET /pce/{pce}/donnees_contractuelles``."""

    pce: PceRef
    donnees_contractuelles: DonneesContractuelles | None = None
    statut_restitution: StatutRestitution | None = None


class SituationCompteur(_GrdfModel):
    numero_rue: str | None = None
    nom_rue: str | None = None
    complement_adresse: str | None = None
    code_postal: str | None = None
    commune: str | None = None


class CaracteristiquesCompteur(_GrdfModel):
    frequence: str | None = Field(default=None, description="JJ, MM, 1M or 6M")
    client_sensible_mig: str | None = None
    code_calibre: str | None = None
    code_debit: str | None = None
    code_debit_normalise: str | None = None
    pression_livraison: str | None = None
    matricule_compteur: str | None = None


class Pitd(_GrdfModel):
    identifiant_pitd: str | None = None
    libelle_pitd: str | None = None


class RegimePropriete(_GrdfModel):
    regime_propriete_compteur: str | None = None
    regime_propriete_convertisseur: str | None = None
    regime_propriete_poste: str | None = None
    regime_propriete_enregistreur: str | None = None


class DonneesTechniques(_GrdfModel):
    situation_compteur: SituationCompteur | None = None
    caracteristiques_compteur: CaracteristiquesCompteur | None = None
    pitd: Pitd | None = None
    regime_propriete: RegimePropriete | None = None


class DonneesTechniquesResponse(_GrdfModel):
    """Answer of ``GET /pce/{pce}/donnees_techniques``."""

    pce: PceRef
    donnees_techniques: DonneesTechniques | None = None
    statut_restitution: StatutRestitution | None = None
