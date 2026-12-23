"""Data-diff appliers.

The ``data_diff`` table is an inbox written by the data team; two appliers
consume it, each on its own family of tables:

- ``queue``: the shared SQL helpers (claim, terminal marks, stats);
- ``external``: applies the data team's own tables (``adresse``, ``rnb``,
  ``parcelle``) to the merged ``referentiel_*`` tables of the main database.

The internal applier (app tables) is a separate workstream and shares
``queue`` only.
"""
