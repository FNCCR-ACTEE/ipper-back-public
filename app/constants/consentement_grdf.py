"""GRDF consent texts and the identity of the authorised third party.

The text a holder accepts is versioned: ``consentement_collecte.preuve``
keeps the version id, and the proof document is rendered with the template
of that version (``app/templates``). A template in use is never edited: a
change of wording is a new version with its own file, otherwise a proof
generated later would no longer show what the signer accepted.

``grdf-v1`` is the wording of the consent form of the GRDF ADICT contract
(annexe 3, pages 35-36).
"""

#: Consent text version -> Jinja template, relative to ``app/templates``.
TEXTES_CONSENTEMENT_GRDF: dict[str, str] = {
    "grdf-v1": "consentement_grdf/grdf-v1.html",
}

#: Frame C of the consent form: the beneficiary of the GRDF ADICT contract
#: (first page of the contract) and where the holder writes to exercise
#: their data protection rights.
TIERS_AUTORISE: dict[str, str] = {
    "forme_juridique": "Société par actions simplifiée (SAS)",
    "denomination_sociale": "SASU FNCCR",
    "nom_commercial": "ACTEE - ipper",
    "identifiant": "978 657 120",
    "adresse": "20 boulevard de La Tour-Maubourg",
    "code_postal": "75007",
    "commune": "Paris",
    "contact_postal": "SASU FNCCR - 20 boulevard de La Tour-Maubourg 75007 PARIS",
    "contact_courriel": "contact@ipper.fr",
}

#: Wording of the two boxes ticked in the consent page, by key of the
#: ``champs`` block of the frozen proof.
LIBELLES_CHAMPS_CONSENTEMENT: dict[str, str] = {
    "data_collection_accepted": "Autorisation de la collecte des données",
    "privacy_notice_acknowledged": "Prise de connaissance de la notice d'information",
}
