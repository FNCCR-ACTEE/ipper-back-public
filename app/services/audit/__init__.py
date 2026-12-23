"""Audit services package.

Exports all audit-related service functions:
- Activity logging helpers: log_create_audit(), log_update_audit(), log_delete_audit()
- Activity services: get_activities(), get_activity_by_id(), etc.
- HTTP services: get_http_logs(), get_http_log_by_id(), etc.
- SQL services: get_sql_logs(), get_sql_log_by_id(), get_sql_stats(), etc.
"""

from app.services.audit.activity import (
    get_activities,
    get_activities_by_entity,
    get_activities_by_request,
    get_activity_by_id,
)
from app.services.audit.helper import (
    log_create_audit,
    log_delete_audit,
    log_update_audit,
)
from app.services.audit.http import (
    delete_old_http_logs,
    get_http_errors,
    get_http_log_by_id,
    get_http_logs,
    get_slow_http_requests,
)
from app.services.audit.sql import (
    delete_old_sql_logs,
    get_slow_queries,
    get_sql_log_by_id,
    get_sql_logs,
    get_sql_logs_by_request,
    get_sql_stats,
)


__all__ = [
    # Activity logging helpers
    "log_create_audit",
    "log_update_audit",
    "log_delete_audit",
    # Activity queries
    "get_activities",
    "get_activity_by_id",
    "get_activities_by_entity",
    "get_activities_by_request",
    # HTTP queries
    "get_http_logs",
    "get_http_log_by_id",
    "get_http_errors",
    "get_slow_http_requests",
    "delete_old_http_logs",
    # SQL queries
    "get_sql_logs",
    "get_sql_log_by_id",
    "get_sql_logs_by_request",
    "get_slow_queries",
    "get_sql_stats",
    "delete_old_sql_logs",
]
