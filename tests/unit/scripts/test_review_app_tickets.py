"""Tests for scripts/review_app_tickets.sh, the Jira ticket extraction shared
by the review app deployment (resolve_images.sh) and the review apps index."""

from pathlib import Path
import subprocess


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "review_app_tickets.sh"


def tickets(branch: str, *texts: str) -> list[str]:
    """WHEN the script runs on a branch name and optional pull request texts."""
    result = subprocess.run(
        [str(SCRIPT), branch, *texts],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        check=True,
    )
    return result.stdout.split()


def test_branch_with_two_tickets():
    """GIVEN a branch carrying the front ticket behind initials and the back
    ticket spelled out
    THEN both tickets are found, the explicit one first."""
    assert tickets("feat-sbr-1232-is-1032-hpe-facultatif") == ["IS-1032", "IS-1232"]


def test_branch_with_explicit_ticket_only():
    """GIVEN the usual <prefix>/is-<n>-<description> branch
    THEN the ticket is found once (it matches both patterns)."""
    assert tickets("feat/is-1067-init-from-scratch-github") == ["IS-1067"]


def test_branch_with_initials_ticket():
    """GIVEN a branch in the <prefix>-<initials>-<n>-<description> form
    THEN the number following the initials is the ticket."""
    assert tickets("feature-gba-1815-tableau-de-bord") == ["IS-1815"]


def test_pull_request_texts_win_over_the_branch():
    """GIVEN a two-ticket branch and a pull request body naming one ticket
    THEN only the ticket of the pull request is kept: the branch name is
    shared by both repositories, the pull request says which side this is."""
    assert tickets(
        "feat-sbr-1232-is-1032-hpe-facultatif",
        "feat: HPE facultatif",
        "Closes [📌](https://fnccr.atlassian.net/browse/IS-1232)",
    ) == ["IS-1232"]


def test_pull_request_texts_without_ticket_fall_back_to_the_branch():
    """GIVEN pull request texts with no ticket
    THEN the branch name is used."""
    assert tickets("fix/is-1902-export-csv", "fix: export csv", "Ticket JIRA :") == ["IS-1902"]


def test_plain_numbers_are_not_tickets():
    """GIVEN texts with numbers that are not IS-<n> mentions
    THEN nothing is found."""
    assert tickets("chore/deps", "Bump to 2024", "Fixes 1234 and version 18-3.6") == []


def test_duplicates_and_case():
    """GIVEN the same ticket in several places and in upper case
    THEN each ticket is printed once, in the order found."""
    assert tickets(
        "fix/IS-1902-export", "fix(IS-1902): export csv", "Closes IS-1902 and is_1903"
    ) == ["IS-1902", "IS-1903"]
