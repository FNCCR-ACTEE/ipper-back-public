"""
ContextVars pour la propagation de contexte applicatif.

Ce module centralise les ContextVar qui permettent de propager
des informations de contexte à travers les couches de l'application
sans passer explicitement les paramètres.

ContextVars sont thread-safe et async-safe (isolation par requête).
"""

from contextvars import ContextVar
from uuid import UUID

from app.enums.audit_source import AuditSourceEnum


# UUID unique par requête HTTP
# USED BY: audit logs (http, activity, sql)
# Permet de corréler audit_http_log, audit_activity, audit_sql_log
request_id_ctx: ContextVar[UUID | None] = ContextVar("request_id", default=None)

# UUID de l'utilisateur authentifié
# USED BY: audit logs, services, business logic
# Extrait du JWT pour identifier l'utilisateur qui fait la requête
user_id_ctx: ContextVar[UUID | None] = ContextVar("user_id", default=None)

# Nom lisible de l'utilisateur authentifié (ex: "Hamza DIOUANE" ou email)
# USED BY: audit logs (user_name dénormalisé)
# Extrait des claims JWT (prenom/nom/email) pour figer le nom au moment de
# l'action sans requête DB supplémentaire
user_name_ctx: ContextVar[str | None] = ContextVar("user_name", default=None)

# Canal par lequel l'action est arrivée (ui, mcp, partner, system)
# USED BY: audit logs (audit_activity.source)
# Permet de distinguer une action humaine d'une action passée par un modèle
# (MCP) ou par un partenaire, sans parser user_name
audit_source_ctx: ContextVar[AuditSourceEnum | None] = ContextVar(
    "audit_source", default=None
)
