from enum import Enum


class ApiEntrepriseStatutEnum(str, Enum):
    """SIREN resolution status from the API Recherche Entreprises cascade.

    - known_op: SIREN matches an organisme_public in the IPPER database
    - public_op_external: unknown OP, external API says public administration
    - private_entity: unknown OP, external API says private entity
    - not_found: SIREN unknown to the external API
    """

    known_op = "known_op"
    public_op_external = "public_op_external"
    private_entity = "private_entity"
    not_found = "not_found"
