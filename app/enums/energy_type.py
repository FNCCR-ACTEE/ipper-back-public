import enum


class EnergyTypeEnum(enum.StrEnum):
    electricite = "electricite"
    gaz_naturel = "gaz_naturel"
    rcu = "rcu"
    rfu = "rfu"
    plaquettes_industrie = "plaquettes_industrie"
    plaquettes_forestieres = "plaquettes_forestieres"
    pellets = "pellets"
    bois_buches = "bois_buches"
    gaz_naturel_liquefie = "gaz_naturel_liquefie"
    propane = "propane"
    butane = "butane"
    fioul_domestique = "fioul_domestique"
    charbon_agglomeres_briquettes = "charbon_agglomeres_briquettes"
    autres_combustibles_fossiles = "autres_combustibles_fossiles"
    eau = "eau"

    @property
    def label(self) -> str:
        """Name shown to the user, same wording as the front referential
        (``typeEnergie.json``)."""
        return {
            "electricite": "Électricité",
            "gaz_naturel": "Gaz naturel",
            "rcu": "Réseau de chaleur urbain",
            "rfu": "Réseau de froid urbain",
            "plaquettes_industrie": "Bois - plaquettes d'industrie",
            "plaquettes_forestieres": "Bois - plaquettes forestières",
            "pellets": "Bois - Granulés (pellets) ou briquettes",
            "bois_buches": "Bois - Bûches",
            "gaz_naturel_liquefie": "Gaz naturel liquéfié",
            "propane": "Gaz propane",
            "butane": "Gaz butane",
            "fioul_domestique": "Fioul domestique",
            "charbon_agglomeres_briquettes": "Charbon - Agglomérés et briquettes",
            "autres_combustibles_fossiles": "Autres combustibles fossiles",
            "eau": "Eau",
        }[self.value]
