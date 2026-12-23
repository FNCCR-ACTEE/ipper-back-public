"""CSV / Excel formula injection defenses (OWASP CSV Injection).

Two complementary layers protect the application from formula injection
attacks (https://owasp.org/www-community/attacks/CSV_Injection):

- ``validate_no_formula``: a Pydantic-friendly BeforeValidator that raises
  :class:`app.exceptions.validation.CsvFormulaInjectionError` when a
  user-controlled string starts with a character that Excel / LibreOffice
  / Numbers may interpret as a formula trigger. Used at the input layer
  to reject malicious payloads with HTTP 422.

- ``escape_excel_formula``: a value transformer used by the XLSX export
  pipeline. When the value is a string whose first character is a formula
  trigger, it is prefixed with a single quote (``'``). The single quote is
  the documented Excel "text indicator" prefix that disables formula
  interpretation. Non-string values (``None``, ``int``, ``float``, ...) are
  returned unchanged so that numeric dtypes and ``NaN`` semantics are
  preserved when writing the workbook.

Defense in depth: the output layer runs unconditionally on every cell so
that any malicious value already stored in the database (e.g. written by
a raw SQL path that bypasses the schemas) is still neutralized at render time.

Only the first character of the string is inspected. This matches Excel's
behaviour: formula parsing keys on the cell's leading character. Embedded
new lines (legitimately used in the exported "RNBs" and "Liste des
occupants" columns) are intentionally preserved.
"""

from app.exceptions.validation import CsvFormulaInjectionError


FORMULA_TRIGGERS: frozenset[str] = frozenset({"=", "+", "-", "@"})
WHITESPACE_TRIGGERS: frozenset[str] = frozenset({"\t", "\r", "\n"})
DANGEROUS_LEADING: frozenset[str] = FORMULA_TRIGGERS | WHITESPACE_TRIGGERS


def validate_no_formula(value: str | None) -> str | None:
    """Reject strings that start with a formula trigger.

    Intended use: ``Annotated[str, BeforeValidator(validate_no_formula)]``.

    Args:
        value: The candidate value. ``None`` and non-string values are
            returned unchanged so the validator stays a no-op when combined
            with optional fields or numeric coercions.

    Returns:
        The original value when it is safe.

    Raises:
        CsvFormulaInjectionError: When the value is a non-empty string
            whose first character is one of ``=``, ``+``, ``-``, ``@``,
            tab, CR or LF. The exception subclasses :class:`ValueError`
            so Pydantic wraps it into a ``ValidationError`` (HTTP 422).
    """
    if value is None or not isinstance(value, str) or value == "":
        return value
    if value[0] in DANGEROUS_LEADING:
        raise CsvFormulaInjectionError()
    return value


def escape_excel_formula(value: object) -> object:
    """Neutralize a value before writing it to an Excel cell.

    Args:
        value: The cell value. Non-string values are returned unchanged so
            that numeric, boolean, ``None`` and datetime types keep their
            native dtype in the resulting DataFrame.

    Returns:
        The original value, or a string prefixed with a single quote when
        the value would otherwise be interpreted by Excel as a formula.
    """
    if not isinstance(value, str) or value == "":
        return value
    if value[0] in DANGEROUS_LEADING:
        return "'" + value
    return value
