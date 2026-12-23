import enum


class TypeOpEnum(enum.StrEnum):
    commune = "commune"
    cc = "cc"
    cu = "cu"
    ca = "ca"
    metro = "metro"
    epci_sfp = "epci_sfp"
    departement = "departement"
    region = "region"
    etat = "etat"
    agence_etat = "agence_etat"
    ept = "ept"
    smf = "smf"
    autre = "autre"
    syndicat_intercommunal_autre = "syndicat_intercommunal_autre"
    syndicat_intercommunal_a_vocation = "syndicat_intercommunal_a_vocation"
    syndicat_intercommunal_a_vocation_multiple = (
        "syndicat_intercommunal_a_vocation_multiple"
    )
    collectivite_territoriale_specifique = "collectivite_territoriale_specifique"
    syndicat_mixte = "syndicat_mixte"
    intercommunalite = "intercommunalite"
    smo = "smo"
    collectivite_de_paris = "collectivite_de_paris"
    sivu = "sivu"
    met69 = "met69"
    sivom = "sivom"
    petr = "petr"
