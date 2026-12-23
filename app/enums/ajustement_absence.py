import enum


class AjustementAbsenceEnum(enum.StrEnum):
    """Why a consumption has no climate-adjusted value.

    - pdl_sans_site: the PDL is attached to no site
    - site_non_localise: the site has no emprise nor positioned main address,
      so no weather station can represent it; the user has to locate it
    - site_sans_station: the site is located but got no weather station (no
      commune known, no station for its département, or several candidates
      and no altitude from the IGN)
    - normale_insuffisante: the station has no usable 2001-2020 normal
    - usage_non_renseigne: the site has no usage yet; the user has to fill it
    - usage_sans_categorie: the site's usage maps to no Operat category
      (cemetery, place of worship, water, waste...): the adjustment does
      not apply, nothing to do
    - site_sans_surface_chauffee: every building of the site is declared
      neither heated nor cooled (a flag at no, with or without a floor area),
      or every building with a floor area has a heated and a cooled surface
      of 0; the factor would be 1 everywhere: the adjustment does not apply,
      nothing to do
    - dju_indisponible: no degree-days for the period yet
    - periode_incomplete: the period is not closed or its degree-days are
      incomplete
    - recalcul_en_cours: the site was just modified and its climatic refresh
      is waiting or running; the reason there is no factor yet may be stale,
      read again once the job has run
    """

    pdl_sans_site = "pdl_sans_site"
    site_non_localise = "site_non_localise"
    site_sans_station = "site_sans_station"
    normale_insuffisante = "normale_insuffisante"
    usage_non_renseigne = "usage_non_renseigne"
    usage_sans_categorie = "usage_sans_categorie"
    site_sans_surface_chauffee = "site_sans_surface_chauffee"
    dju_indisponible = "dju_indisponible"
    periode_incomplete = "periode_incomplete"
    recalcul_en_cours = "recalcul_en_cours"
