from enum import Enum


class ConsentementProviderEnum(str, Enum):
    """Data-collection provider tied to a consent.

    - enedis: French electricity distribution network operator
    - grdf: French natural-gas distribution network operator

    Validity is enforced at the Python layer (Pydantic schemas, service
    signatures, FastAPI path-param). The DB column is a plain VARCHAR with
    no CHECK constraint, matching the project pattern for PermissionEnum
    and ModuleEnum.
    """

    enedis = "enedis"
    grdf = "grdf"

    @property
    def label(self) -> str:
        """Human-readable provider name (e.g. for audit descriptions)."""
        return {"enedis": "Enedis", "grdf": "GRDF"}[self.value]
