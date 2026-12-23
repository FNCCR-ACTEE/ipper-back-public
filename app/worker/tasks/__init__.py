"""Procrastinate task definitions.

Each module registers its tasks on ``procrastinate_app`` via the ``@task``
decorator. The modules are listed in ``App.import_paths`` so the worker imports
them on startup.
"""
