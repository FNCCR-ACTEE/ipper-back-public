from importlib import import_module
import logging
from os import listdir

from alembic import context
import geoalchemy2
from sqlalchemy import ARRAY, String, engine_from_config, pool

from app.core.settings import get_postgres_settings, get_settings
from app.db.alembic_filters import include_object
from app.db.base import Base, ReferentielBase


# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.


logging.basicConfig()
logging.getLogger("alembic").setLevel(logging.INFO)
logger = logging.getLogger(__name__)
config = context.config

postgres_settings = get_postgres_settings()
env_name = get_settings().environment
logger.info(f"Using environment: {env_name}")


for filename in listdir("app/models"):
    name = filename.replace(".py", "")
    import_module(f"app.models.{name}", "*")

# Escape % → %% to prevent configparser interpolation errors on
# percent-encoded characters in the URL (e.g. %40 for "@")
config.set_main_option(
    "sqlalchemy.url", postgres_settings.database_url.replace("%", "%%")
)
# Two metadata objects: the app schema (``Base``) and the geographic reference
# tables (``ReferentielBase``, see app/db/base.py for why they are separate).
# Alembic accepts a sequence of metadata and compares both.
target_metadata = [Base.metadata, ReferentielBase.metadata]


def render_item(type_, obj, autogen_context):
    """
    Assure que les types GeoAlchemy2 sont bien inclus dans les migrations.
    """
    if isinstance(obj, geoalchemy2.types.Geometry):
        autogen_context.imports.add("import geoalchemy2")
    return False


def custom_compare_type(
    context, inspected_column, metadata_column, inspected_type, metadata_type
):
    """
    Fonction personnalisée pour détecter les changements de type de colonne.
    Retourne :
    - True : si les types sont différents (changement détecté)
    - False : si les types sont identiques (pas de changement)
    - None : si on laisse Alembic faire la comparaison normale
    """
    if isinstance(inspected_type, String) and isinstance(metadata_type, String):
        # Vérifier si un VARCHAR(n) est devenu VARCHAR ou TEXT
        if inspected_type.length != metadata_type.length:
            return True  # Indiquer que le type a changé

    if isinstance(inspected_type, ARRAY) and isinstance(metadata_type, ARRAY):
        # Vérifier si le type interne du tableau a changé
        if type(inspected_type.item_type) is not type(metadata_type.item_type):
            return True  # Type différent dans ARRAY

    return None


def run_migrations_offline() -> None:
    """Exécute les migrations en mode 'hors ligne'.

    Cette configuration initialise le contexte uniquement avec une URL,
    sans créer de moteur de base de données (Engine), bien qu'un Engine
    puisse être utilisé ici aussi. En évitant la création du moteur,
    il n'est même pas nécessaire d'avoir un DBAPI disponible.

    Les appels à context.execute() ici écrivent directement la commande SQL
    dans la sortie du script.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        render_item=render_item,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=custom_compare_type,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Exécute les migrations en mode 'en ligne'.

    Dans ce scénario, nous devons créer un moteur de base de données (Engine)
    et associer une connexion avec le contexte d'exécution.
    """

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            render_item=render_item,
            compare_type=custom_compare_type,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
