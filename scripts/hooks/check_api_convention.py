#!/usr/bin/env python3
"""
IPPER API Conventions Checker

Vérifie les conventions d'API REST FastAPI selon GUIDELINES.md § 4.

Conventions API IPPER:
+---------------------+---------------------------+-----------------------------------+----------------------------------------+
| Élément             | Convention                | Exemple                           | Notes                                  |
+=====================+===========================+===================================+========================================+
| URL Endpoint        | kebab-case, pluriel       | /api/v1/sites-inventaire          | Sans trailing slash                    |
| URL avec ID         | /{resource_id}            | /users/{user_id}                  | Type UUID                              |
| Query params        | camelCase ⚠️              | ?pageSize=20&opId={uuid}          | Cohérence avec JSON                    |
| JSON request        | camelCase ⚠️              | {"firstName": "Jean"}             | Transformation auto Pydantic           |
| Code Python         | snake_case                | first_name, created_at            | Python interne                         |
| Versioning          | Préfixe /api/v1           | /api/v1/users                     | Obligatoire dans les URLs              |
| Design pattern      | Flat Design               | /sites?opId={uuid} ✅             | Éviter nesting profond                 |
|                     |                           | /ops/{}/sites ❌                  |                                        |
| Fonction liste      | list_{resources}          | list_users()                      | Pluriel                                |
| Fonction détail     | get_{resource}            | get_user()                        | Singulier                              |
| Fonction création   | create_{resource}         | create_user()                     | Singulier                              |
| Fonction replace    | replace_{resource}        | replace_user()                    | PUT - tous champs requis               |
| Fonction update     | update_{resource}         | update_user()                     | PATCH - champs optionnels              |
| Fonction suppression| delete_{resource}         | delete_user()                     | Singulier                              |
+---------------------+---------------------------+-----------------------------------+----------------------------------------+

Usage:
    python scripts/hooks/check_api_conventions.py [files...]

Exit codes:
    0: Tous les checks passent (ou mode warn-only activé)
    1: Violations détectées

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Mode warning seulement (ne bloque pas les commits)
                                   Utile pendant le nettoyage du projet
                                   S'applique à tous les hooks personnalisés IPPER
"""

import ast
import os
import re
import sys
from pathlib import Path
from typing import List, Tuple, Union


# Ressources singleton dont le nom est un pluriel indénombrable : une seule
# valeur par propriétaire, donc update_<...>_preferences est bien un singulier.
UNCOUNTABLE_RESOURCES = {"preferences", "settings"}


class APIConventionsChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions API FastAPI."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []
        self.router_prefix: Union[str, None] = None
        self.function_names: List[Tuple[str, int]] = []

    def visit_Assign(self, node: ast.Assign) -> None:
        """Vérifie les déclarations de router (APIRouter)."""
        # Chercher: router = APIRouter(prefix="/users", ...)
        if isinstance(node.value, ast.Call):
            if self._is_api_router_call(node.value):
                self._check_router_prefix(node.value, node.lineno)

        self.generic_visit(node)

    def _is_api_router_call(self, call: ast.Call) -> bool:
        """Vérifie si c'est un appel à APIRouter()."""
        if isinstance(call.func, ast.Name):
            return call.func.id == "APIRouter"
        return False

    def _check_router_prefix(self, call: ast.Call, lineno: int) -> None:
        """Vérifie le prefix du router."""
        for keyword in call.keywords:
            if keyword.arg == "prefix":
                if isinstance(keyword.value, ast.Constant):
                    prefix = keyword.value.value
                    self.router_prefix = prefix

                    # 1. Doit commencer par / mais ne PAS finir par /
                    if prefix.endswith("/") and prefix != "/":
                        self.errors.append(
                            (
                                lineno,
                                f"Router prefix '{prefix}' : ne doit PAS finir par '/' (ex: '{prefix.rstrip('/')}')",
                            )
                        )

                    # 2. Doit être kebab-case et pluriel (après le dernier /)
                    path_parts = prefix.split("/")
                    resource_name = path_parts[-1] if path_parts else ""

                    if resource_name:
                        # Vérifier kebab-case (lowercase avec tirets)
                        if not re.match(r"^[a-z][a-z0-9-]*$", resource_name):
                            self.errors.append(
                                (
                                    lineno,
                                    f"Router prefix '{prefix}' : la ressource doit être kebab-case "
                                    f"(ex: '{resource_name.lower().replace('_', '-')}')",
                                )
                            )

                        # Vérifier pluriel selon règles IPPER (franglais)
                        # 1. Exceptions: auth, kpis, admin (namespace, pas une ressource)
                        singular_exceptions = {
                            "auth",
                            "kpis",
                            "admin",
                            "dev-data",
                            "config",  # singleton runtime configuration resource
                            "health",  # singleton: état de santé de l'instance
                        }

                        if resource_name not in singular_exceptions:
                            # 2. Ressource composée (avec tiret): accepter 3 formes (sauf singulier-singulier)
                            if "-" in resource_name:
                                parts = resource_name.split("-")

                                # Vérifier qu'au moins UN des mots est au pluriel
                                # ✅ user-roles (singulier-pluriel)
                                # ✅ roles-utilisateur (pluriel-singulier)
                                # ✅ users-roles (pluriel-pluriel)
                                # ❌ user-role (singulier-singulier)

                                has_plural = any(part.endswith("s") for part in parts)

                                if not has_plural:
                                    # Tous les mots sont au singulier → invalide
                                    # Suggestion: pluraliser le premier mot (convention par défaut)
                                    suggestion_parts = [parts[0] + "s"] + parts[1:]
                                    self.errors.append(
                                        (
                                            lineno,
                                            f"Router prefix '{prefix}' : ressource composée, au moins un mot "
                                            f"doit être au pluriel (ex: '/{'-'.join(suggestion_parts)}' ou '/{parts[0]}-{parts[1]}s')",
                                        )
                                    )
                            # 3. Ressource simple: doit être au pluriel
                            elif not resource_name.endswith("s"):
                                self.errors.append(
                                    (
                                        lineno,
                                        f"Router prefix '{prefix}' : la ressource devrait être au pluriel "
                                        f"(ex: '/{resource_name}s')",
                                    )
                                )

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """Visite les fonctions async (routes FastAPI sont async)."""
        self._check_function(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Visite les fonctions synchrones (rare pour FastAPI)."""
        self._check_function(node)

    def _check_function(self, node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> None:
        """Vérifie les noms de fonctions des endpoints (sync ou async)."""
        # Détecter si c'est un endpoint FastAPI (décoré avec @router.get, @router.post, etc.)
        is_endpoint = False
        http_method = None
        path_pattern = None

        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call):
                # Chercher @router.get("/path"), @router.post("/path"), etc.
                if isinstance(decorator.func, ast.Attribute):
                    if (
                        isinstance(decorator.func.value, ast.Name)
                        and decorator.func.value.id == "router"
                    ):
                        http_method = decorator.func.attr  # get, post, patch, put, delete
                        is_endpoint = True

                        # Extraire le path de l'endpoint
                        if decorator.args and isinstance(decorator.args[0], ast.Constant):
                            path_pattern = decorator.args[0].value

        if is_endpoint and http_method:
            self._check_endpoint_function_name(node.name, http_method, path_pattern, node.lineno)
            if path_pattern is not None:  # Check explicitly for None, not just truthiness
                self._check_nested_routes(path_pattern, node.lineno)
            self.function_names.append((node.name, node.lineno))

        self.generic_visit(node)

    def _check_endpoint_function_name(
        self, func_name: str, http_method: str, path_pattern: Union[str, None], lineno: int
    ) -> None:
        """Vérifie la convention de nommage des fonctions d'endpoint."""
        # Conventions:
        # GET liste (empty path ou root) → list_{resources}
        # GET détail (avec {id}) → get_{resource}
        # POST → create_{resource} OU verbe métier (invite, login, logout, refresh, export, batch)
        # PUT → replace_{resource}
        # PATCH → update_{resource}
        # DELETE → delete_{resource}

        # Verbes métier autorisés (plus explicites que les patterns CRUD génériques)
        # Voir GUIDELINES.md § 4 - Exception: Verbes Métier Explicites
        BUSINESS_VERBS = {
            "invite",       # Invitation utilisateur (≠ création simple)
            "login",        # Authentification
            "logout",       # Déconnexion
            "refresh",      # Rafraîchissement token
            "export",       # Export de données
            "batch",        # Opérations en batch
            "attach",       # Attachement relation
            "detach",       # Détachement relation
            "complete",     # Complétion workflow
            "validate",     # Validation métier
            "send",         # Envoi (email, notification)
            "retrieve",     # Récupération spécifique (≠ get standard)
            "accept",       # Acceptation workflow (demande d'accès)
            "refuse",       # Refus workflow (demande d'accès)
            "revoke",       # Révocation workflow (consentement)
        "activate",     # Activation workflow (utilisateur en attente)
            "check",        # Validation locale d'un input (ex: check_identifier)
            "verify",       # Vérification auprès d'un système externe (ex: verify_distributor)
            "arbitrer",     # Arbitrage d'un conflit manuel/API (consommation PDL)
            "import",       # Import de données (symétrique de export)
            "verifier",     # Vérification métier d'un site (Brouillon -> Vérifié)
        }

        # Routes spéciales qui peuvent avoir des noms spécifiques
        SPECIAL_ROUTES = {
            "get_current_user",  # Route auth spéciale, pas une vraie liste
            "get_configuration",  # Config runtime publique, objet unique
            "get_demande_creation_op_state",  # État du référencement de l'OP de l'utilisateur courant, objet unique
            "get_kpis",  # Route KPI agrégée, retourne un objet unique
            "get_consommations_pdl_kpi",  # Route KPI agrégée, retourne un objet unique
            "get_livraisons_pdl_kpi",  # Route KPI agrégée, retourne un objet unique
            "get_consommations_eau_kpi",  # Route KPI agrégée, retourne un objet unique
            "get_sql_stats",  # Route stats SQL agrégées, retourne un objet unique
            "get_data_diff_stats",  # Route admin d'état de file, retourne un objet unique
            "get_schema_diagram",  # Route admin qui streame un diagramme SVG/PNG, pas une liste
            "get_consentement_bandeau",  # Statut du bandeau de consentement pour l'utilisateur courant, objet unique
            "recompute_all_sites",
            "backfill_enedis_consents",  # Route admin d'action background, pas une création
            "sync_adresses",  # Route admin d'action background, pas une création
            "drain_external_data_diff",  # Route admin d'action background, pas une création
            "fill_conso_data",  # Route dev-data d'action background, pas une création
        }

        # Si c'est un verbe métier ou route spéciale → skip validation
        # Verbe métier peut être:
        # - Exact match (login, logout, refresh)
        # - Préfixé avec _ (invite_user, export_sites, batch_attach_user_to_ops)
        if func_name in SPECIAL_ROUTES or func_name in BUSINESS_VERBS or any(func_name.startswith(verb + "_") for verb in BUSINESS_VERBS):
            return

        expected_prefix = None
        resource_form = None  # 'plural' ou 'singular'

        if http_method == "get":
            # Count path parameters (any {param})
            path_params = re.findall(r"\{[^}]+\}", path_pattern) if path_pattern else []

            last_segment = path_pattern.rstrip("/").rsplit("/", 1)[-1] if path_pattern else ""
            # Sous-collection REST : un nom simple au pluriel après un path param
            # (ex: /{site_id}/adresses). Les segments composés (/{id}/fetch-jobs)
            # sont des actions ou des états, pas des collections.
            is_sub_collection = (
                len(path_params) >= 1
                and not last_segment.startswith("{")
                and "-" not in last_segment
                and last_segment.endswith("s")
                and not last_segment.endswith(("us", "ss"))
            )

            if is_sub_collection:
                expected_prefix = "list_"
                resource_form = "plural"
            elif len(path_params) >= 1:
                # Has path parameter(s) → detail endpoint (e.g., {siren}, {id}, {cle_interop})
                expected_prefix = "get_"
                resource_form = "singular"
            else:
                # No path params → list endpoint
                expected_prefix = "list_"
                resource_form = "plural"
        elif http_method == "post":
            expected_prefix = "create_"
            resource_form = "singular"
        elif http_method == "put":
            expected_prefix = "replace_"
            resource_form = "singular"
        elif http_method == "patch":
            expected_prefix = "update_"
            resource_form = "singular"
        elif http_method == "delete":
            expected_prefix = "delete_"
            resource_form = "singular"

        if expected_prefix:
            if not func_name.startswith(expected_prefix):
                suggestion = f"{expected_prefix}{func_name}"
                self.errors.append(
                    (
                        lineno,
                        f"Fonction endpoint '{func_name}' ({http_method.upper()}) : "
                        f"devrait commencer par '{expected_prefix}' (ex: {suggestion})",
                    )
                )

            # Vérifier forme pluriel/singulier du nom de ressource
            # Extraire le nom après le préfixe
            if func_name.startswith(expected_prefix):
                resource_name = func_name[len(expected_prefix):]

                # Pattern _by_<filter>: le mot après _by_ est un paramètre de filtre (singulier)
                # Ex: list_activities_by_entity, list_activities_by_request
                # On ne valide que la partie AVANT _by_ (la ressource principale)
                if "_by_" in resource_name:
                    # Extraire seulement la ressource principale (avant _by_)
                    resource_name = resource_name.split("_by_", 1)[0]

                if resource_form == "plural" and resource_name and not resource_name.endswith("s"):
                    # Exception: namespaces qui ne sont pas des ressources
                    plural_exceptions = {"auth", "data"}
                    if resource_name not in plural_exceptions:
                        self.errors.append(
                            (
                                lineno,
                                f"Fonction liste '{func_name}' : nom de ressource devrait être pluriel "
                                f"(ex: {expected_prefix}{resource_name}s)",
                            )
                        )

                elif (
                    resource_form == "singular"
                    and resource_name.endswith("s")
                    # Singletons au pluriel indénombrable: un seul sac par
                    # utilisateur (update_current_user_preferences)
                    and resource_name.rsplit("_", 1)[-1] not in UNCOUNTABLE_RESOURCES
                ):
                    # Vérifier si c'est un pluriel évident (pas kpis, etc.)
                    # Heuristique simple: si finit par 'es' ou se termine par s après une voyelle
                    # Exception: 'status', 'process'... (latin en -us/-ss) ne sont pas des pluriels
                    likely_plural = not resource_name.endswith(
                        ("us", "ss")
                    ) and (
                        resource_name.endswith("es")
                        or (len(resource_name) > 2 and resource_name[-2] in "aeiouy")
                    )

                    if likely_plural:
                        singular_form = resource_name.rstrip("s")
                        if resource_name.endswith("ies"):
                            singular_form = resource_name[:-3] + "y"

                        self.errors.append(
                            (
                                lineno,
                                f"Fonction détail/création/modification '{func_name}' : "
                                f"nom de ressource devrait être singulier (ex: {expected_prefix}{singular_form})",
                            )
                        )

    def _check_nested_routes(self, path_pattern: str, lineno: int) -> None:
        """Vérifie que les routes suivent le Flat Design (pas de routes nested)."""
        # Compter le nombre de paramètres de path {id}, {user_id}, etc.
        path_params = re.findall(r"\{[^}]+\}", path_pattern)

        if len(path_params) >= 2:
            # Route nested détectée ! (2+ paramètres de path)
            # Extraire les noms des ressources du path
            # Ex: /{op_id}/sites/{site_id} → 'sites'
            # Ex: /ops/{op_id}/sites/{site_id} → 'sites'
            path_segments = [seg for seg in path_pattern.split("/") if seg and not seg.startswith("{")]

            # Identifier la ressource principale (dernier segment ou premier si un seul)
            main_resource = path_segments[-1] if path_segments else "resource"
            parent_param = path_params[0].strip("{}")  # Premier paramètre

            # Convertir snake_case vers camelCase pour le query param
            camel_param = "".join(
                word.capitalize() if i > 0 else word
                for i, word in enumerate(parent_param.split("_"))
            )

            # Suggestion Flat Design
            flat_suggestion = f"/{main_resource}?{camel_param}={{uuid}}"

            self.errors.append(
                (
                    lineno,
                    f"Route nested '{path_pattern}' : viole le pattern Flat Design. "
                    f"Utilisez query params à la place (ex: {flat_suggestion})",
                )
            )


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions API d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # Vérifier uniquement les fichiers de routes
    # app/controllers/*/routes/*.py
    if not ("controllers" in filepath.parts and "routes" in filepath.parts):
        return []  # Skip non-route files

    # Parser le fichier
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = APIConventionsChecker(str(filepath))
        checker.visit(tree)

        for lineno, msg in checker.errors:
            all_errors.append(f"{filepath}:{lineno}: {msg}")

    except SyntaxError:
        # Fichier Python invalide, skip (Ruff le catchera)
        pass
    except Exception as e:
        all_errors.append(f"{filepath}: Erreur parsing: {e}")

    return all_errors


def main() -> int:
    """
    Point d'entrée principal.

    Returns:
        0 si succès, 1 si violations
    """
    # Fichiers à vérifier (depuis args ou stdin git)
    if len(sys.argv) > 1:
        # Collecter les fichiers depuis les arguments
        files = []
        for arg in sys.argv[1:]:
            path = Path(arg)
            if path.is_file() and path.suffix == ".py":
                files.append(path)
            elif path.is_dir():
                # Récursivement trouver tous les .py dans le répertoire
                files.extend(path.rglob("*.py"))
    else:
        # Lire depuis stdin (prek passe les fichiers staged)
        import subprocess  # nosec B404 # Git hook context: subprocess needed for git commands

        result = subprocess.run(  # nosec B603, B607 # Git hook: calling trusted git command with hardcoded args
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True,
            text=True,
        )
        files = [
            Path(f)
            for f in result.stdout.strip().split("\n")
            if f.endswith(".py") and Path(f).exists()
        ]

    if not files:
        print("✅ Aucun fichier de route à vérifier")
        return 0

    # Filtrer: ne garder que les routes dans controllers
    files_to_check = [
        f for f in files
        if "controllers" in f.parts and "routes" in f.parts
    ]

    if not files_to_check:
        print("✅ Aucun fichier de route API à vérifier")
        return 0

    # Vérifier chaque fichier
    all_errors = []
    for filepath in files_to_check:
        errors = check_file(filepath)
        all_errors.extend(errors)

    # Vérifier le mode warn-only
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    # Afficher résultats
    if all_errors:
        if warn_only:
            print("⚠️  WARNINGS - Violations des conventions API IPPER:\n")
        else:
            print("❌ Violations des conventions API IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 4. API REST (Routes)")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions API IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
