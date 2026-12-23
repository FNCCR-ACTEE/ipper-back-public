import enum


class LoginMethodeEnum(enum.StrEnum):
    """How a user authenticated (``new_values.methode`` of a LOGIN audit event).

    - oidc: the OpenID Connect provider of the environment, named in
      ``new_values.fournisseur`` (ProConnect, Keycloak...)
    - magic_link: the one-time link received by e-mail
    """

    oidc = "oidc"
    magic_link = "magic_link"
