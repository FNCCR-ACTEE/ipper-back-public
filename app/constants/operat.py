"""Operat climatic adjustment constants: category coefficients and the
IPPER usage → Operat category mapping.

Coefficients: annexe II of the decree of 1 August 2025 (NOR ATDL2430864A),
same values as the decree of 5 July 2024. They estimate the heating (resp.
cooling) share of the yearly consumption of a category when it is unknown:
``part = min(1, coefficient × DJ normale annuelle)``, in /°C/j.

Mapping: proposal of 2026-10-14, settled with the ADEME in two rounds. On
2026-12-09: the coefficients only exist for the Operat activity categories,
an activity outside the tertiary decree has none (places of worship are
excluded by article R.174-22, industrial activities are not tertiary),
non-food retail has the office values. On 2026-12-14, a more precise
reading: housing takes the highest coefficients, the ones of education (the
accommodation category carries the same values), fire stations are ordinary
administrative buildings with the office values. Armed forces in the office
category is an IPPER choice, not an ADEME rule. An usage mapped to ``None``
gets no adjustment at all. Versioned with the code on purpose: a new decree
or a new decision is a constant change, not a migration, followed by a
recompute of the factors.
"""

from typing import NamedTuple

from app.enums.categorie_operat import CategorieOperatEnum
from app.enums.usage_batiment import UsageBatimentEnum


VERSION_COEFFICIENTS = "ATDL2430864A-2025-08-01"


class CoefficientsOperat(NamedTuple):
    """Heating and cooling coefficients of a category (/°C/j)."""

    chauffage: float
    refroidissement: float


COEFFICIENTS_OPERAT: dict[CategorieOperatEnum, CoefficientsOperat] = {
    CategorieOperatEnum.bureaux_services_publics: CoefficientsOperat(
        0.000247, 0.000198
    ),
    CategorieOperatEnum.enseignement: CoefficientsOperat(0.000314, 0.0000535),
    CategorieOperatEnum.petite_enfance: CoefficientsOperat(0.000314, 0.0000535),
    CategorieOperatEnum.hebergement: CoefficientsOperat(0.000314, 0.0000535),
    CategorieOperatEnum.sport_couvert: CoefficientsOperat(0.000314, 0.000198),
    CategorieOperatEnum.piscine: CoefficientsOperat(0.000314, 0.0),
    CategorieOperatEnum.culture_spectacles: CoefficientsOperat(0.000247, 0.000198),
    CategorieOperatEnum.loisirs: CoefficientsOperat(0.000247, 0.000198),
    CategorieOperatEnum.centre_hospitalier: CoefficientsOperat(0.000247, 0.0000535),
    CategorieOperatEnum.medico_social: CoefficientsOperat(0.000247, 0.0000535),
    CategorieOperatEnum.restauration: CoefficientsOperat(0.000141, 0.0000535),
    CategorieOperatEnum.entrepot_temperature_ambiante: CoefficientsOperat(
        0.000141, 0.0
    ),
    CategorieOperatEnum.data_center: CoefficientsOperat(0.0, 0.00068),
}

CATEGORIE_OPERAT_PAR_USAGE: dict[UsageBatimentEnum, CategorieOperatEnum | None] = {
    UsageBatimentEnum.administratif: CategorieOperatEnum.bureaux_services_publics,
    UsageBatimentEnum.mairie: CategorieOperatEnum.bureaux_services_publics,
    # IPPER choice, not an ADEME rule: mostly offices, the office values
    # apply (ADEME asked to state it as our choice, 2026-12-14)
    UsageBatimentEnum.forces_armees: CategorieOperatEnum.bureaux_services_publics,
    # Ordinary administrative buildings (ADEME, 2026-12-14)
    UsageBatimentEnum.secours_pompiers: CategorieOperatEnum.bureaux_services_publics,
    # Non-food retail, specialised stores and malls have the office values;
    # food retail has its own, but IPPER has no food / non-food criterion
    UsageBatimentEnum.commerce: CategorieOperatEnum.bureaux_services_publics,
    UsageBatimentEnum.petite_enfance: CategorieOperatEnum.petite_enfance,
    # Highest coefficients, the ones of education (ADEME, 2026-12-14); the
    # accommodation category has the same values and is the closest activity
    UsageBatimentEnum.logement_habitation: CategorieOperatEnum.hebergement,
    UsageBatimentEnum.ecole: CategorieOperatEnum.enseignement,
    UsageBatimentEnum.college: CategorieOperatEnum.enseignement,
    UsageBatimentEnum.lycee: CategorieOperatEnum.enseignement,
    UsageBatimentEnum.universite_enseignement_superieur: CategorieOperatEnum.enseignement,
    UsageBatimentEnum.autre_etablissement_scolaire: CategorieOperatEnum.enseignement,
    UsageBatimentEnum.equipement_sportif: CategorieOperatEnum.sport_couvert,
    UsageBatimentEnum.piscine: CategorieOperatEnum.piscine,
    UsageBatimentEnum.bibliotheque_mediatheque: CategorieOperatEnum.culture_spectacles,
    UsageBatimentEnum.equipement_culturel: CategorieOperatEnum.culture_spectacles,
    UsageBatimentEnum.salle_fetes_polyvalente: CategorieOperatEnum.culture_spectacles,
    UsageBatimentEnum.equipement_loisirs: CategorieOperatEnum.loisirs,
    UsageBatimentEnum.etablissements_sanitaires: CategorieOperatEnum.centre_hospitalier,
    UsageBatimentEnum.medico_social: CategorieOperatEnum.medico_social,
    UsageBatimentEnum.restauration_collective: CategorieOperatEnum.restauration,
    UsageBatimentEnum.salles_serveurs_centres_exploitation_informatique: (
        CategorieOperatEnum.data_center
    ),
    # Outside the tertiary decree: no coefficient, no adjustment
    UsageBatimentEnum.batiments_usine: None,  # industrial
    UsageBatimentEnum.alimentation_eau: None,  # industrial
    UsageBatimentEnum.traitement_eaux_residuaires: None,  # industrial
    UsageBatimentEnum.gestion_dechets: None,  # industrial
    UsageBatimentEnum.cultuel: None,  # places of worship, R.174-22
    UsageBatimentEnum.cimetiere: None,  # unheated
    UsageBatimentEnum.autres: None,  # no target category
}


def coefficients_for_usage(usage: str | None) -> CoefficientsOperat | None:
    """Coefficients of an IPPER usage, ``None`` when the usage has no
    Operat category (unknown usage included)."""
    if usage is None:
        return None
    try:
        categorie = CATEGORIE_OPERAT_PAR_USAGE[UsageBatimentEnum(usage)]
    except ValueError:
        return None
    if categorie is None:
        return None
    return COEFFICIENTS_OPERAT[categorie]
