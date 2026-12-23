import enum


class ModuleEnum(str, enum.Enum):
    """Application modules for permission scoping.

    Each module represents a functional area of the application.
    Permissions are granted per-role per-module.
    """

    sites_batiments = "sites_batiments"
    energies_pdl = "energies_pdl"
    eclairage_public = "eclairage_public"
    flotte_vehicules = "flotte_vehicules"
    gestion_equipe = "gestion_equipe"
    gestion_mandats = "gestion_mandats"
    administration = "administration"
    stats = "stats"
