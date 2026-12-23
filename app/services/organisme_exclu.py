"""Exclusion list of the organisations that have no access to IPPER.

State services and state operators are stopped at login. The two lists of
``app/db/data/organisme_exclu`` are loaded into ``organisme_exclu`` by
``app.cli.load_organisme_exclu``; loading is an upsert, rerun it when a
list changes.
"""

import csv
import logging
from pathlib import Path
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.organisme_exclu_categorie import OrganismeExcluCategorieEnum
from app.models import OrganismeExclu
from app.services import organisme_public as organisme_public_service
from app.services.dju_referentiel import upsert_rows


logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "db" / "data" / "organisme_exclu"
SERVICES_ETAT_CSV = DATA_DIR / "services_etat.csv"
OPERATEURS_ETAT_CSV = DATA_DIR / "operateurs_etat.csv"

SIREN_LENGTH = 9
_SIREN_RE = re.compile(r"\d{9}")


def read_exclusion_csv(
    path: Path,
    siren_column: str,
    nom_column: str,
    categorie: OrganismeExcluCategorieEnum,
) -> list[dict]:
    """Rows of one list, with the SIREN stripped and validated.

    Raises:
        ValueError: on a SIREN that is not 9 digits or listed twice.
    """
    rows: dict[str, dict] = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for line in csv.DictReader(file):
            siren = (line[siren_column] or "").strip()
            if not _SIREN_RE.fullmatch(siren):
                raise ValueError(f"{path.name}: invalid SIREN {siren!r}")
            if siren in rows:
                raise ValueError(f"{path.name}: SIREN {siren} listed twice")
            rows[siren] = {
                "siren": siren,
                "nom": (line[nom_column] or "").strip() or None,
                "categorie": categorie.value,
            }
    return list(rows.values())


async def load_csv_files(
    session: AsyncSession,
    services_path: Path = SERVICES_ETAT_CSV,
    operateurs_path: Path = OPERATEURS_ETAT_CSV,
) -> dict[str, int]:
    """Upsert both lists; flushes, never commits.

    Raises:
        ValueError: on an invalid SIREN or a SIREN present in both lists.
    """
    services = read_exclusion_csv(
        services_path,
        "siren",
        "denominationUniteLegale",
        OrganismeExcluCategorieEnum.service_etat,
    )
    operateurs = read_exclusion_csv(
        operateurs_path,
        "Siren",
        "Désignation PLF",
        OrganismeExcluCategorieEnum.operateur_etat,
    )
    common = {row["siren"] for row in services} & {row["siren"] for row in operateurs}
    if common:
        raise ValueError(f"SIREN present in both lists: {sorted(common)}")
    await upsert_rows(session, OrganismeExclu, services + operateurs, ["siren"])
    await session.flush()
    return {"services_etat": len(services), "operateurs_etat": len(operateurs)}


async def get_organisme_exclu(
    db: AsyncSession, siret: str | None
) -> OrganismeExclu | None:
    """The exclusion entry of the SIREN behind a SIRET (or SIREN), if any."""
    if not siret or len(siret) < SIREN_LENGTH:
        return None
    return await db.get(OrganismeExclu, siret[:SIREN_LENGTH])


async def resolve_nom_organisme_exclu(exclu: OrganismeExclu) -> str | None:
    """Name shown to the user: external lookup first, the list's name otherwise.

    Same source as the other account-creation paths (API Recherche
    Entreprises); a failure of that API never blocks the answer.
    """
    try:
        external = await organisme_public_service.lookup_siren_external(exclu.siren)
    except Exception:
        logger.warning(
            "External lookup failed for excluded SIREN %s; using the list's name",
            exclu.siren,
            exc_info=True,
        )
        external = None
    if external is not None and external.nom_complet:
        return external.nom_complet
    return exclu.nom
