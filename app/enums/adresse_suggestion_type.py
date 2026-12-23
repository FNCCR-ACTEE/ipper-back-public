import enum


class AdresseSuggestionTypeEnum(enum.StrEnum):
    """Type of an address suggestion returned for a rnbId/reference/emprise.

    - ``rattachee_rnb``: the address is declared for one of the RNB buildings
      of the request (``rnb_id`` is the building it is attached to);
    - ``proximite_parcelle``: the address lies inside the query geometry or
      within ``rayonM`` of it, without being attached to a building.

    The two types are complementary: an address attached to a building is
    never returned a second time as a nearby one.

    Members are declared **in display order** (``rattachee_rnb`` first): the
    suggestion service derives its sort key from that order.
    """

    rattachee_rnb = "rattachee_rnb"
    proximite_parcelle = "proximite_parcelle"
