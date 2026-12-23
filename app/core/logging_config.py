import logging.config
import os


def setup_logging():
    """Configure le système de logging."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(base_dir, "../config/logging.conf")

    if os.path.exists(config_path):
        logging.config.fileConfig(
            config_path,
            defaults={"logfilename": "/var/log/mylog.log"},
            disable_existing_loggers=False,
        )
    else:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        )
        logging.warning(
            f"Fichier de configuration de logging non trouvé : {config_path}"
        )
