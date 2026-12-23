"""Geographic reference data (RNB, BAN and BDNB addresses, cadastral parcels).

These tables hold a copy of the reference dataset: the app reads the merged
ones (``app/services/referentiel_repository.py``), and the external
``data_diff`` applier writes them
(``app/services/referentiel_write_repository.py``). ``referentiel_adresse_bdnb``
is the other way round — a source the sync job loads and reads, never the app.
They do not inherit ``app.db.base.Base``: see ``ReferentielBase`` for why (no
audit columns, no coupling with the app schema).
"""

from .adresse import ReferentielAdresse as ReferentielAdresse
from .adresse_bdnb import ReferentielAdresseBdnb as ReferentielAdresseBdnb
from .parcelle import ReferentielParcelle as ReferentielParcelle
from .rnb import ReferentielRnb as ReferentielRnb
