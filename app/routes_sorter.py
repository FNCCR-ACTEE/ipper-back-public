import logging

from fastapi.routing import APIRouter


logger = logging.getLogger(__name__)


ORDER = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def get_base_path(path: str) -> str:
    """Extract base path: /users/123 -> /users"""
    parts = path.strip("/").split("/")
    return f"/{parts[0]}" if parts else "/"


def reorder_routes(router: APIRouter, order: list[str] = ORDER):
    """
    Sort routes preserving group order and method HTTP order within each group.

    Example:
        Declaration order: POST /sites, GET /pdls, POST /pdls, DELETE /pdls, GET /users
        Result: POST /sites, GET /pdls, POST /pdls, DELETE /pdls, GET /users
        (group /pdls sorted by method)
    """

    # Create a mapping base_path -> first declaration index
    base_path_first_index = {}
    for idx, route in enumerate(router.routes):
        path = getattr(route, "path", "")
        base_path = get_base_path(path)
        if base_path not in base_path_first_index:
            base_path_first_index[base_path] = idx

    # Sort function: (group order, method index, path)
    def get_sort_key(route):
        methods = getattr(route, "methods", [])
        path = getattr(route, "path", "")
        base_path = get_base_path(path)

        # Index of the first path in this group (to preserve global order)
        group_order = base_path_first_index.get(base_path, 0)

        # Index of the HTTP method
        method_index = min(
            [order.index(m) for m in methods if m in order], default=len(order)
        )

        # Sort key: (group, method, path)
        return (group_order, method_index, path)

    sorted_routes = sorted(router.routes, key=get_sort_key)
    router.routes = sorted_routes

    return router
