"""The realm of the development identity provider follows ``users.yaml``.

Every fictitious account loaded in the database must be able to log in on the
Keycloak of the compose stack with the same names and SIRET, and the realm
must hold no account the database does not know.
"""

import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[3]
USERS_FILE = ROOT / "app" / "fixtures" / "data" / "users.yaml"
REALM_FILE = ROOT / "app" / "config" / "keycloak" / "ipper-realm.json"


def _users_by_email() -> dict[str, dict]:
    users = yaml.safe_load(USERS_FILE.read_text(encoding="utf-8"))["users"]
    return {user["email"]: user["personal_info"] for user in users}


def _realm() -> dict:
    return json.loads(REALM_FILE.read_text(encoding="utf-8"))


def test_the_realm_holds_exactly_the_accounts_of_users_yaml():
    # GIVEN the tracked fixtures and the realm of the development provider
    expected = _users_by_email()

    # WHEN listing the accounts of the realm
    realm_emails = {user["email"] for user in _realm()["users"]}

    # THEN both hold the same e-mails
    assert realm_emails == set(expected)


def test_each_realm_account_carries_the_names_and_siret_of_users_yaml():
    # GIVEN the accounts of users.yaml
    expected = _users_by_email()

    for user in _realm()["users"]:
        # WHEN reading a realm account
        info = expected[user["email"]]

        # THEN it is enabled, verified, and carries the same identity
        assert user["enabled"] and user["emailVerified"], user["email"]
        assert user["firstName"] == info["prenom"], user["email"]
        assert user["lastName"] == info["nom"], user["email"]
        assert user["attributes"]["siret"] == [info["siret"]], user["email"]


def test_the_realm_client_accepts_every_local_port():
    # GIVEN the IPPER client of the realm
    client = next(c for c in _realm()["clients"] if c["clientId"] == "ipper")

    # WHEN reading its redirect URIs
    # THEN the front and the MCP callback of any worktree port are accepted
    assert "http://localhost*" in client["redirectUris"]
