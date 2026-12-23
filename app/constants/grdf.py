"""GRDF ADICT contractual constants.

Quota: annexe 4 of the ADICT contract, one request per second and 6 000
calls per day for the whole third party, every endpoint included (a 429 is
answered beyond). History depth: the data endpoints refuse a ``date_debut``
older than 5 years for the published consumptions and injections (400
``1000010``) and 3 years for the informative consumptions (400 ``1000030``).
Proofs: annexe 3, at most 3 files of 4 MiB each on
``PUT /droit_acces/{id}/preuves``. Versioned with the code on purpose: a new
contract is a constant change, not a setting.
"""

GRDF_ADICT_RATE_PER_SECOND = 1.0
GRDF_ADICT_CALLS_PER_DAY = 6_000

GRDF_ADICT_HISTORY_YEARS_PUBLIEES = 5
GRDF_ADICT_HISTORY_YEARS_INFORMATIVES = 3

#: Lock of the access rights mirror: shared by the daily task and the admin
#: run (``POST /admin/grdf/sync-droits``) so that the two never overlap.
GRDF_SYNC_DROITS_LOCK = "grdf-sync-droits"
#: Lock of the daily check of the proofs GRDF asks for (IS-2054).
GRDF_PREUVES_CHECK_LOCK = "grdf-preuves-check"

#: ``code_statut_traitement`` of the 409 « Un droit d'accès existe déjà ».
GRDF_CODE_DROIT_EXISTANT = "1000000003"
#: Days a right past its end date may still be listed as live by GRDF before
#: IPPER closes it itself (the moment GRDF ends it is not documented).
GRDF_DROIT_ECHU_GRACE_DAYS = 7
#: Declarations tried under a renewed consent, one per daily sync, while GRDF
#: answers that the right of the previous consent still exists.
GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES = 7

GRDF_ADICT_MAX_PREUVES = 3
GRDF_ADICT_MAX_PREUVE_BYTES = 4 * 1024 * 1024
