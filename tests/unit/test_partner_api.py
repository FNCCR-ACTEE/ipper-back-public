"""Unit tests for the partner API contract.

The partner sub-app is built offline (no database, no network): its OpenAPI
document must carry the contract version, the path version on every route,
operation ids independent of the Python handler names, and the versioning rule
with its version log in the description.
"""

import re

from app.partner_api import (
    PARTNER_API_CHANGELOG,
    PARTNER_API_PATH_VERSION,
    PARTNER_API_VERSION,
    create_partner_app,
)
from scripts.export_partner_openapi import SNAPSHOT_PATH


def _openapi() -> dict:
    return create_partner_app().openapi()


class TestPartnerContractVersion:
    def test_info_version_is_the_contract_version(self):
        """GIVEN the partner app
        WHEN its OpenAPI document is built
        THEN info.version is PARTNER_API_VERSION, a 1.x.y, not the internal
             settings.version (0.0.1)
        """
        version = _openapi()["info"]["version"]

        assert version == PARTNER_API_VERSION
        assert re.fullmatch(r"1\.\d+\.\d+", version)

    def test_every_path_carries_the_path_version(self):
        """GIVEN the partner app
        WHEN its paths are listed
        THEN each one starts with the path version prefix (/v1/)
        """
        paths = _openapi()["paths"]

        assert paths
        assert all(path.startswith(f"/{PARTNER_API_PATH_VERSION}/") for path in paths)

    def test_changelog_head_is_the_current_version(self):
        """GIVEN the version log
        WHEN its entries are read
        THEN the newest one is PARTNER_API_VERSION and no version repeats
        """
        versions = [version for version, _ in PARTNER_API_CHANGELOG]

        assert versions[0] == PARTNER_API_VERSION
        assert len(set(versions)) == len(versions)

    def test_snapshot_file_is_named_after_the_path_version(self):
        """GIVEN the export script
        WHEN its snapshot path is read
        THEN the file name carries the path version (one snapshot per path version)
        """
        assert SNAPSHOT_PATH.name == f"partner-openapi-{PARTNER_API_PATH_VERSION}.json"
        assert SNAPSHOT_PATH.parts[:2] == ("docs", "api")


class TestPartnerOperationIds:
    def test_operation_ids_derive_from_method_and_path(self):
        """GIVEN the partner OpenAPI document
        WHEN every operation id is read
        THEN it is <method>_<path with non-word characters folded to _>, so a
             renamed Python handler cannot change the contract, and ids are unique
        """
        document = _openapi()

        ids = []
        for path, operations in document["paths"].items():
            for method, operation in operations.items():
                expected = f"{method}_{re.sub(r'\W+', '_', path).strip('_')}"
                assert operation["operationId"] == expected
                ids.append(operation["operationId"])
        assert len(set(ids)) == len(ids)
        assert "get_v1_sites_site_id" in ids


class TestPartnerDescription:
    def test_description_states_the_versioning_rule_and_the_log(self):
        """GIVEN the partner OpenAPI document
        WHEN its description is read
        THEN it states the v1 rule, the v2 path for a breaking change and the
             version log with the current version
        """
        description = _openapi()["info"]["description"]

        assert "**Versionnement**" in description
        assert "`/api/partner/v2/`" in description
        assert "ignorer les champs qu'il ne connaît pas" in description
        assert "**Journal des versions**" in description
        assert f"- `{PARTNER_API_VERSION}` — " in description
