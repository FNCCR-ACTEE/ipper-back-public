import asyncio
from contextvars import ContextVar
import inspect

from factory import Factory
from factory.alchemy import (
    SESSION_PERSISTENCE_COMMIT,
    SESSION_PERSISTENCE_FLUSH,
    SQLAlchemyOptions,
)


# Context variable to store the current session for async factory operations
_current_session: ContextVar = ContextVar("_current_session", default=None)


class AsyncSQLAlchemyFactory(Factory):
    """
    Async friendly version of factory.alchemy.SQLAlchemyFactory
    """

    _options_class = SQLAlchemyOptions
    _session = None  # Initialize class attribute to prevent AttributeError

    class Meta:
        abstract = True

    ###
    # async public API
    ###
    @classmethod
    async def create(cls, session, **kwargs):
        # Set session in context variable so SubFactories can access it
        token = _current_session.set(session)

        try:
            instance = await super().create(**kwargs)
            # one commit per build to avoid sharing the same connection
            await session.commit()
            return instance
        finally:
            # Reset context variable
            _current_session.reset(token)

    ###
    # async private API
    ###
    @classmethod
    def _generate(cls, strategy, params):
        # Original params are used in _get_or_create if it cannot build an
        # object initially due to an IntegrityError being raised
        cls._original_params = params
        return super()._generate(strategy, params)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        session_factory = cls._meta.sqlalchemy_session_factory
        if session_factory:
            cls._meta.sqlalchemy_session = session_factory()

        # Try to get session from: class attribute, context variable, or meta session
        session = cls._session or _current_session.get() or cls._meta.sqlalchemy_session

        if session is None:
            raise RuntimeError("No session provided.")

        if cls._meta.sqlalchemy_get_or_create:
            raise RuntimeError(
                "sqlalchemy_get_or_create is not supported by AsyncSQLAlchemyFactory."
            )

        async def maker_coroutine():
            for key, value in kwargs.items():
                # when using SubFactory, you'll have a Task in the corresponding kwarg
                # await tasks to pass model instances instead
                if inspect.isawaitable(value):
                    kwargs[key] = await value
            return await cls._save(model_class, session, *args, **kwargs)

        # A Task can be awaited multiple times, unlike a coroutine.
        # useful when a factory and a subfactory must share a same object
        return asyncio.create_task(maker_coroutine())

    @classmethod
    async def _save(cls, model_class, session, *args, **kwargs):
        session_persistence = cls._meta.sqlalchemy_session_persistence

        obj = model_class(*args, **kwargs)
        session.add(obj)
        if session_persistence == SESSION_PERSISTENCE_FLUSH:
            await session.flush()
        elif session_persistence == SESSION_PERSISTENCE_COMMIT:
            await session.commit()
        return obj

    @staticmethod
    async def extract_id_async(obj_or_task, id_field="id"):
        """Extract ID from object or Task, handling async tasks."""
        # If it's a Task, await it first
        if isinstance(obj_or_task, asyncio.Task):
            obj = await obj_or_task
            return getattr(obj, id_field) if hasattr(obj, id_field) else obj
        # If it's already an object with ID
        elif hasattr(obj_or_task, id_field):
            return getattr(obj_or_task, id_field)
        # Otherwise assume it's already an ID
        else:
            return obj_or_task
