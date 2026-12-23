"""Unit tests for the users YAML collection of app.fixtures.load_users."""

from pathlib import Path

from app.fixtures.load_users import collect_users


def _write_users(path: Path, *emails: str) -> None:
    lines = ["users:"] + [f'  - email: "{email}"' for email in emails]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_collect_users_appends_the_local_file_after_the_tracked_one(tmp_path):
    # GIVEN a tracked users.yaml and a developer's users.local.yaml
    tracked = tmp_path / "users.yaml"
    local = tmp_path / "users.local.yaml"
    _write_users(tracked, "admin@example.org", "reader@example.org")
    _write_users(local, "prenom.nom@votre-organisme.fr")

    # WHEN the users are collected
    users = collect_users(tracked, local)

    # THEN the local accounts come after the tracked ones
    assert [user["email"] for user in users] == [
        "admin@example.org",
        "reader@example.org",
        "prenom.nom@votre-organisme.fr",
    ]


def test_collect_users_without_local_file_returns_the_tracked_users(tmp_path):
    # GIVEN a tracked users.yaml and no users.local.yaml
    tracked = tmp_path / "users.yaml"
    _write_users(tracked, "admin@example.org")

    # WHEN the users are collected
    users = collect_users(tracked, tmp_path / "users.local.yaml")

    # THEN only the tracked accounts are returned
    assert [user["email"] for user in users] == ["admin@example.org"]


def test_collect_users_ignores_an_empty_local_file(tmp_path):
    # GIVEN a users.local.yaml copied but left empty
    tracked = tmp_path / "users.yaml"
    local = tmp_path / "users.local.yaml"
    _write_users(tracked, "admin@example.org")
    local.write_text("", encoding="utf-8")

    # WHEN the users are collected
    users = collect_users(tracked, local)

    # THEN the empty file adds nobody and does not fail
    assert [user["email"] for user in users] == ["admin@example.org"]


def test_tracked_users_yaml_only_holds_fictitious_accounts():
    # GIVEN the users.yaml committed with the code
    # WHEN its accounts are read
    users = collect_users(local_path=Path("/nonexistent/users.local.yaml"))

    # THEN every address is in the reserved example.org domain
    assert users
    assert all(user["email"].endswith("@example.org") for user in users)
