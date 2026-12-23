"""End-to-end smoke test of the file storage and antivirus chain (make antivirus-smoke).

Runs on the host against the local stack (make up + make up-antivirus): a file
is put under quarantaine/ of the bucket, streamed from the bucket to av-scanner,
its report is polled, then the clean file moves to fichiers/. With
--expect-clamd (make antivirus-smoke CLAMD=1) the EICAR test file must also be
reported BAD. Every object it creates is deleted.

The Makefile points S3_ENDPOINT_URL and AV_SCANNER_URL at the published ports;
the other settings come from .env.
"""

import argparse
import asyncio
from pathlib import Path
import sys
import time
import uuid


# Run from the repository root as a plain script (same as scripts/grdf_smoke.py).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.enums.av_scan_statut import AvScanStatutEnum  # noqa: E402
from app.integrations.av_scanner.client import AvScannerClient, AvScanReport  # noqa: E402
from app.integrations.av_scanner.factory import get_av_scanner_client  # noqa: E402
from app.integrations.object_storage.client import (  # noqa: E402
    FICHIERS_PREFIX,
    QUARANTAINE_PREFIX,
    ObjectStorageClient,
)
from app.integrations.object_storage.factory import get_object_storage_client  # noqa: E402


# Standard antivirus test string (harmless, detected by every engine as a virus).
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
POLL_TIMEOUT_SECONDS = 90.0
POLL_INTERVAL_SECONDS = 1.0


def step(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'✅' if ok else '❌'} {label}{f' : {detail}' if detail else ''}")
    if not ok:
        sys.exit(1)


async def scan_from_bucket(
    storage: ObjectStorageClient, scanner: AvScannerClient, key: str
) -> AvScanReport:
    """Stream ``key`` from the bucket to av-scanner and poll until the verdict."""
    scan_id = await scanner.submit_scan(storage.iter_object(key))
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        report = await scanner.get_report(scan_id)
        if report is None:
            step(f"rapport {scan_id}", False, "inconnu d'av-scanner")
        if report.statut.est_termine:
            return report
        await asyncio.sleep(POLL_INTERVAL_SECONDS)
    step(f"rapport {scan_id}", False, f"pas de verdict après {POLL_TIMEOUT_SECONDS} s")
    raise AssertionError("unreachable")


async def main(expect_clamd: bool) -> None:
    run_id = uuid.uuid4().hex[:8]
    async with get_object_storage_client() as storage, get_av_scanner_client() as scanner:
        status = await scanner.get_status()
        step("av-scanner /status", status.est_operationnel, f"{status.statut} v{status.version}")

        clean_key = f"{QUARANTAINE_PREFIX}smoke-{run_id}.txt"
        await storage.put_object(clean_key, b"fichier sain du smoke test", content_type="text/plain")
        info = await storage.head_object(clean_key)
        step("dépôt en quarantaine", info.size > 0, f"s3://{storage.bucket}/{clean_key}")

        report = await scan_from_bucket(storage, scanner, clean_key)
        step("scan du fichier sain", report.statut.est_sain, f"{report.statut} {report.message}")

        kept_key = f"{FICHIERS_PREFIX}smoke-{run_id}.txt"
        await storage.move_object(clean_key, kept_key)
        content = await storage.read_object(kept_key)
        step("sortie de quarantaine", content == b"fichier sain du smoke test", kept_key)
        await storage.delete_object(kept_key)

        if expect_clamd:
            eicar_key = f"{QUARANTAINE_PREFIX}smoke-{run_id}-eicar.txt"
            await storage.put_object(eicar_key, EICAR, content_type="text/plain")
            report = await scan_from_bucket(storage, scanner, eicar_key)
            await storage.delete_object(eicar_key)
            step(
                "scan EICAR (ClamAV)",
                report.statut is AvScanStatutEnum.bad,
                f"{report.statut} {report.message}",
            )

        unknown = await scanner.get_report(str(uuid.uuid4()))
        step("rapport d'un id inconnu", unknown is None, "None (rapport expiré)")
    print("🎉 Chaîne stockage + antivirus opérationnelle")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--expect-clamd",
        action="store_true",
        help="ClamAV is running (make up-antivirus CLAMD=1): EICAR must be reported BAD",
    )
    asyncio.run(main(parser.parse_args().expect_clamd))
