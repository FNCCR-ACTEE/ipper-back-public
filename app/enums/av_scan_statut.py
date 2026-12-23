import enum


class AvScanStatutEnum(enum.StrEnum):
    """Status of an av-scanner report (v3.1). The API spells them in upper case
    (``"OK"``, ``"BAD"``...): read them with :meth:`from_api`."""

    ok = "ok"  # Nothing bad found.
    warning = "warning"  # Clean, but a non-vital scanner failed.
    bad = "bad"  # A threat was found.
    queued = "queued"  # Accepted, not started yet.
    pending = "pending"  # Being scanned.
    nofile = "nofile"  # The request carried no file.
    ko = "ko"  # A vital scanner failed: no verdict.
    error = "error"  # A scanner took too long to answer.
    busy = "busy"  # Every scanner is busy: retry later.

    @classmethod
    def from_api(cls, value: str) -> "AvScanStatutEnum | None":
        """Member of an av-scanner status label, ``None`` for an unknown one."""
        try:
            return cls(value.lower())
        except ValueError:
            return None

    @property
    def est_termine(self) -> bool:
        """True once the report carries a final verdict (or a final failure)."""
        return self not in (AvScanStatutEnum.queued, AvScanStatutEnum.pending)

    @property
    def est_sain(self) -> bool:
        """True when the file may leave the quarantine: only a plain OK, a
        WARNING (some scanner failed) is not trusted."""
        return self is AvScanStatutEnum.ok
