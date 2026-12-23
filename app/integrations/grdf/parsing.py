"""ADICT answer parsers (pure, no I/O)."""

from collections.abc import Iterable, Iterator
import json
from typing import Any

from app.integrations.grdf.model import StatutRestitution


class ParseError(ValueError):
    """Answer body that cannot be decoded."""


def _normalise(text: str) -> str:
    # The sandbox pads some bodies with non-breaking spaces (U+00A0), which
    # the JSON grammar rejects as whitespace.
    return text.replace("\xa0", " ")


def parse_json(text: str | None) -> Any:
    """Decode an ``application/json`` body (object, list or scalar); empty → ``None``."""
    if text is None or text.strip() == "":
        return None
    try:
        return json.loads(_normalise(text))
    except json.JSONDecodeError as exc:
        raise ParseError(f"JSON invalide : {exc}") from exc


def parse_ndjson_stream(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Decode an ``application/x-ndjson`` body, one JSON object per line.

    Blank lines are skipped. A line that is not a JSON object raises
    :class:`ParseError` with its number and the start of its content.
    """
    for lineno, line in enumerate(lines, start=1):
        stripped = _normalise(line).strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ParseError(
                f"NDJSON invalide ligne {lineno} : {exc} -- {stripped[:200]!r}"
            ) from exc
        if not isinstance(record, dict):
            raise ParseError(
                f"NDJSON invalide ligne {lineno} : objet attendu -- {stripped[:200]!r}"
            )
        yield record


def split_statuts(
    records: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[StatutRestitution]]:
    """Separate the data blocks from the status-only blocks of a stream.

    Two shapes of status block exist. On the data endpoints a period block
    whose ``statut_restitution`` is a non-null object with a ``code``;
    whatever else it carries is dropped (GRDF sets ``consommation`` to
    ``null`` on such blocks, but the status wins). On ``/droits_acces`` the
    stream ends with a trailer ``{"code_statut_traitement", "message_retour_
    traitement"}`` (``0000000000`` on success).
    """
    data: list[dict[str, Any]] = []
    statuts: list[StatutRestitution] = []
    for record in records:
        statut = record.get("statut_restitution")
        if isinstance(statut, dict) and statut.get("code") not in (None, ""):
            statuts.append(StatutRestitution.model_validate(statut))
        elif "code_statut_traitement" in record and "id_pce" not in record:
            statuts.append(
                StatutRestitution(
                    code=record["code_statut_traitement"],
                    message=record.get("message_retour_traitement"),
                )
            )
        else:
            data.append(record)
    return data, statuts


def extract_code_message(body: Any) -> tuple[str | None, str | None]:
    """Read the GRDF code and message of an answer body, whatever its shape.

    Handles ``{"statut_restitution": {"code", "message"}}`` (data endpoints),
    ``{"code_statut_traitement", "message_retour_traitement"}`` (access-right
    endpoints), ``{"code", "message"}`` (bare status) and the OAuth2
    ``{"error", "error_description"}``. Non-dict bodies give ``(None, None)``.
    """
    if not isinstance(body, dict):
        return None, None
    statut = body.get("statut_restitution")
    if isinstance(statut, dict):
        body = statut
    code = (
        body.get("code")
        if body.get("code") is not None
        else body.get("code_statut_traitement", body.get("error"))
    )
    message = (
        body.get("message")
        or body.get("message_retour_traitement")
        or body.get("error_description")
    )
    return (
        str(code) if code not in (None, "") else None,
        str(message) if message not in (None, "") else None,
    )
