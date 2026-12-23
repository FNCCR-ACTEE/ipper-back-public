"""Export the partner API contract (its OpenAPI document) to docs/api/.

Usage:
    uv run python scripts/export_partner_openapi.py [--stdout]

The committed file is the published contract of the partner API. The prek hook
``ipper-check-partner-openapi-sync`` (scripts/hooks/check_partner_openapi_sync.py)
fails when it drifts from the code, and the ``partner-api-contract`` CI job runs
oasdiff on it against the base branch to refuse a breaking change. Never edit it
by hand: run ``make partner-openapi`` and commit the result in the pull request
that changes a route, a field or a wording, with the matching bump of
``PARTNER_API_VERSION`` and its line in ``PARTNER_API_CHANGELOG``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


# Ensure the project root is in the Python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Importing the app builds some settings right away (the Procrastinate connector
# of app/worker/app.py reads the Postgres settings): without a .env, as in CI,
# their required variables must exist. Dummies, never used (no connection is
# opened to build the OpenAPI document), and only filled in when absent so the
# unit suite keeps its own values.
IMPORT_ENVIRONMENT = {
    "DATABASE_USER": "snapshot",
    "DATABASE_PASSWORD": "snapshot",  # pragma: allowlist secret
    "DATABASE_HOST": "localhost",
    "DATABASE_PORT": "5432",
    "DATABASE_NAME": "snapshot",
    "SECRET_KEY": "snapshot",  # pragma: allowlist secret
    "OIDC_PROVIDER_NAME": "snapshot",
    "OIDC_DISCOVERY_URL": "https://idp.invalid/.well-known/openid-configuration",
    "OIDC_CLIENT_ID": "snapshot",
    "OIDC_CLIENT_SECRET": "snapshot",  # pragma: allowlist secret
    "MCP_OAUTH_ENABLED": "false",
}
for _variable, _value in IMPORT_ENVIRONMENT.items():
    os.environ.setdefault(_variable, _value)

from app.core.settings import get_settings  # noqa: E402
from app.partner_api import PARTNER_API_PATH_VERSION, create_partner_app  # noqa: E402


SNAPSHOT_PATH = Path("docs/api") / f"partner-openapi-{PARTNER_API_PATH_VERSION}.json"

# The two variables that shape the document: the settings need ENVIRONMENT and
# the description embeds settings.front_url, which differs from one .env to
# another (worktree ports). Both are pinned (a real environment variable wins
# over .env) so the document is identical on every machine and in CI; the front
# URL is the production one.
SNAPSHOT_ENVIRONMENT = {"ENVIRONMENT": "ci", "FRONT_URL": "https://app.ipper.fr"}


def render_partner_openapi() -> str:
    """The partner OpenAPI document as committed: 2-space JSON, UTF-8, final newline."""
    os.environ.update(SNAPSHOT_ENVIRONMENT)
    # The settings are a process-wide cache: drop whatever was built before the pin.
    get_settings.cache_clear()
    document = create_partner_app().openapi()
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    rendered = render_partner_openapi()
    if "--stdout" in args:
        sys.stdout.write(rendered)
        return 0
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(rendered, encoding="utf-8")
    print(f"Partner API contract written to {SNAPSHOT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
