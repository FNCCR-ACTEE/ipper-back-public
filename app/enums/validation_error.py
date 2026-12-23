"""Stable codes of the field-level validation errors (HTTP 422).

Each code is exposed in the ``type`` of a ``detail[]`` entry as
``value_error.<code>``, next to the ``loc`` of the offending request field.
A client maps an error to its input field and to its own message from those two
values only: rewording a message, or renaming the exception class that raised
it, never breaks that mapping.
"""

import enum


class ValidationErrorCodeEnum(enum.StrEnum):
    """One code per validation rule of a write payload."""

    adresse_not_found = "adresse_not_found"
    annee_deja_saisie = "annee_deja_saisie"
    annee_en_double = "annee_en_double"
    annee_future = "annee_future"
    batiment_not_on_site = "batiment_not_on_site"
    duplicate_batiment_id = "duplicate_batiment_id"
    emprise_rnbs_mismatch = "emprise_rnbs_mismatch"
    multiple_adresse_types = "multiple_adresse_types"
    none_forbidden = "none_forbidden"
    parcelle_not_found = "parcelle_not_found"
    siren_format = "siren_format"
    siren_not_found = "siren_not_found"
    surface_chauffee_gt_surface_plancher = "surface_chauffee_gt_surface_plancher"
    surface_plancher_lt_surface_chauffee = "surface_plancher_lt_surface_chauffee"
    surface_plancher_lt_surface_refroidie = "surface_plancher_lt_surface_refroidie"
    surface_refroidie_gt_surface_plancher = "surface_refroidie_gt_surface_plancher"
