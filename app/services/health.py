"""Health check service.

Runs probes against the database to determine the overall health status of the
application.

The two referentiel probes ask "can I read the reference data?" of the
``referentiel_*`` tables of the main database. The tables must be readable
*and* not empty, but no specific row is required — an environment that runs on
a sample holds no particular building. The probes stay ``vital=False``, so a
missing or unreadable table warns instead of failing the container.

``_referentiel_probe`` keeps the titles and section names the monitoring maps
onto its dashboards, including the ``Support APIs`` section label: what changed
is the store behind the data, not the question the probe asks. The definitions
name the tables they read.
"""

import logging

from sqlalchemy import text

from app.db.database import db, session_scope
from app.services import referentiel_repository


logger = logging.getLogger(__name__)


async def check_database() -> dict:
    """Check that the database is accessible and accepts queries.

    Returns:
        A probe result dict with ``title``, ``definition``, ``status``,
        ``vital``, ``id_section``, ``level`` and optionally ``message``.
    """
    probe = {
        "title": "Acces BDD postgres",
        "definition": "Test acces à la base de donnees applicative",
        "vital": True,
        "id_section": 0,
        "level": 1,
    }
    try:
        if db.engine is None:
            probe["status"] = "KO"
            probe["message"] = "Database engine is not initialized"
            return probe

        async with db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        probe["status"] = "OK"
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        probe["status"] = "KO"
        probe["message"] = str(e)

    return probe


def _referentiel_probe(kind: str) -> dict:
    """Common skeleton of the two referentiel probes.

    The titles are what the monitoring maps onto its dashboards. They are kept
    as they were written when the data came from an external API: renaming a
    probe would break the dashboards, and what changed is the store behind it,
    not the data it covers. The definitions are free text, so they name the
    table each probe reads.
    """
    labels = {
        "rnb": (
            "Acces API referentiels (RNB)",
            "Test la lecture de la table referentiel_rnb",
        ),
        "adresse": (
            "Acces API referentiels (Adresse)",
            "Test la lecture de la table referentiel_adresse",
        ),
    }
    title, definition = labels[kind]
    return {
        "title": title,
        "definition": definition,
        "vital": False,
        "id_section": 1,
        "level": 1,
    }


async def _check_rnb() -> None:
    """Probe ``referentiel_rnb``: the table must be readable and not empty.

    Not a canary lookup: an environment that runs on a sample holds no
    particular building, so no specific row is guaranteed to be there, while
    any row is enough to tell "the tables are reachable and loaded" from "the
    tables cannot be read".

    Raises:
        ReferentielUnavailableError: The table cannot be read (503 -> Warning).
        RuntimeError: The table is empty (an unloaded or wiped dataset).
    """
    async with session_scope() as session:
        loaded = await referentiel_repository.referentiel_has_data(session)
    if not loaded:
        raise RuntimeError("referentiel_rnb is empty")


async def _check_adresse() -> None:
    """Probe ``referentiel_adresse`` (same question as :func:`_check_rnb`)."""
    async with session_scope() as session:
        loaded = await referentiel_repository.referentiel_adresse_has_data(session)
    if not loaded:
        raise RuntimeError("referentiel_adresse is empty")


async def check_rnb_referentiel() -> dict:
    """Check that the RNB reference data is readable.

    A readability-and-not-empty lookup in ``referentiel_rnb``.

    Returns:
        A probe result dict.
    """
    probe = _referentiel_probe("rnb")
    try:
        await _check_rnb()
        probe["status"] = "OK"
    except Exception as e:
        logger.error(f"RNB referentiel health check failed: {e}")
        probe["status"] = "KO"
        probe["message"] = str(e)

    return probe


async def check_adresse_referentiel() -> dict:
    """Check that the address reference data is readable.

    A readability-and-not-empty lookup in ``referentiel_adresse``.

    Returns:
        A probe result dict.
    """
    probe = _referentiel_probe("adresse")
    try:
        await _check_adresse()
        probe["status"] = "OK"
    except Exception as e:
        logger.error(f"Adresse referentiel health check failed: {e}")
        probe["status"] = "KO"
        probe["message"] = str(e)

    return probe


def _compute_global_status(probes: list[dict]) -> str:
    """Compute the global health status from probe results.

    Rules:
    - If all probes are OK → ``"OK"``
    - If any vital probe is KO → ``"KO"``
    - If only non-vital probes are KO → ``"Warning"``
    """
    vital_ok = all(p["status"] == "OK" for p in probes if p["vital"])
    non_vital_ok = all(p["status"] == "OK" for p in probes if not p["vital"])

    if vital_ok and non_vital_ok:
        return "OK"
    if vital_ok and not non_vital_ok:
        return "Warning"
    return "KO"


async def get_health_status() -> dict:
    """Run all health probes and return the aggregated result.

    Returns:
        A dict with ``status``, ``sections`` and ``probes``.
    """
    probes = [
        await check_database(),
        await check_rnb_referentiel(),
        await check_adresse_referentiel(),
    ]

    return {
        "status": _compute_global_status(probes),
        "sections": {
            "0": "Database",
            "1": "Support APIs",
        },
        "probes": probes,
    }
