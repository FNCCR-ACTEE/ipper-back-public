"""Errors of the degree-day refresh."""

from app.ressources.string import DJU_FICHIERS_METEO_FRANCE_EN_ECHEC


class DjuMeteoFranceFilesError(RuntimeError):
    """Some Météo-France files could not be read during a refresh.

    Raised once the whole pass is done, so the job is retried while the
    files that were read keep their rows. ``failed`` maps each file label to
    its error, ``result`` holds the counts of the pass.
    """

    def __init__(self, failed: dict[str, str], result: dict):
        self.failed = failed
        self.result = result
        super().__init__(
            DJU_FICHIERS_METEO_FRANCE_EN_ECHEC.format(
                fichiers=", ".join(
                    f"{label} ({error})" for label, error in failed.items()
                )
            )
        )
