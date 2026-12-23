"""Shared database-session helper for Procrastinate task modules."""

from app.db.database import db


def require_session_factory():
    """Return the async session factory, or fail loudly if the worker is misconfigured.

    Garde-fou (fail-fast). ``db.session_factory`` n'existe qu'une fois
    ``connect_to_postgres()`` appelé — ce que fait ``app.worker.run`` au démarrage
    du process worker. Contrairement aux contrôleurs FastAPI (qui reçoivent leur
    session via ``Depends(get_db)``), le worker n'a pas de scope de requête et
    construit lui-même sa session à partir de cette factory partagée. Si une tâche
    s'exécute alors que l'init DB n'a pas eu lieu, la factory vaut ``None`` :
    on lève ici une erreur explicite plutôt que de laisser un ``NoneType is not
    callable`` obscur remonter depuis ``session_factory()``.
    """
    if db.session_factory is None:
        raise RuntimeError(
            "Database session factory is not initialised in the worker process."
        )
    return db.session_factory
