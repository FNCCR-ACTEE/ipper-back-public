from enum import Enum


class EnedisMesureTypeEnum(str, Enum):
    """Source of the monthly readings ingested from Enedis SGE.

    - energie: daily ENERGIE points aggregated into calendar months (Linky
      C5 meters);
    - index: monthly consumption derived from cumulative INDEX readings
      (C1-C4 meters read by tele-access, for which SGE serves no ENERGIE).

    Stored in ``pdl_sync_state.readings_source`` (plain VARCHAR with a CHECK
    constraint mirroring these values).
    """

    energie = "energie"
    index = "index"
