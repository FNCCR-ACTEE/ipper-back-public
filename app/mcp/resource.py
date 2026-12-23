"""Reference resources of the MCP server (``ipper://…``).

Context the model cannot infer from the tools: the vocabulary of IPPER and
the definitions of the indicators, the enumerations the tools expect
(generated from the Python enums, so always current), the role matrix, and
the documented list of the exposed tools. Clients attach a resource to a
conversation on the user's request (``@`` in Claude Code).
"""

from fastmcp import Context, FastMCP

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import GLOBAL_ROLES, PERMISSIONS_BY_ROLE, RoleEnum
from app.enums.type_op import TypeOpEnum
from app.enums.usage_batiment import USAGE_BATIMENT_LABELS, UsageBatimentEnum
from app.mcp.middleware import MCP_WRITE_TAG


GLOSSAIRE = """# Glossaire IPPER

IPPER : Inventaire du Patrimoine, de l'Énergie et de la Rénovation des collectivités.

## Acteurs et comptes
- **Organisme public (OP)** : collectivité ou établissement (commune, EPCI, syndicat, département…), identifié par son **SIREN** (9 chiffres), l'`op_id` des outils. Un OP peut avoir des OP enfants (ex. communes d'un EPCI) : un rôle sur le parent est hérité sur les enfants.
- **Compte membre** : agent connecté via ProConnect. `isPending = true` : compte créé mais en attente de validation par l'équipe IPPER ; `isActive` : compte actif. `apiEntrepriseStatut` donne le type d'organisme déduit du SIREN à l'inscription : `known_op` (OP référencé dans IPPER), `public_op_external` (administration publique non référencée), `private_entity` (entité privée), `not_found` (SIREN inconnu).
- **Rôles** : par OP (`reader`, `editor…`, `admin`) ou globaux sur toute la plateforme (`ipper_editor`, `ipper_admin`, l'équipe IPPER). Voir `ipper://roles`.
- **Demande d'accès** : un membre demande un rôle sur un OP existant ; acceptée ou refusée par un admin.
- **Demande de création d'OP** : un membre demande le référencement d'un OP absent d'IPPER ; traitée par l'équipe IPPER.
- **Déclaration OP enfant** : un OP se déclare rattaché à un OP parent (périmètre) ; l'équipe IPPER vérifie ces déclarations.

## Patrimoine
- **Site** : lieu d'un OP, défini par ses **parcelles cadastrales** (références IDU, ex. `940800000E0037`) et composé de **bâtiments**. Son emprise est l'union de ses parcelles.
- **Bâtiment** : construction d'un site, décrite par un ou plusieurs identifiants **RNB** (Référentiel National des Bâtiments) ; son emprise est l'union de leurs emprises. Attributs : usage principal, année de construction, surfaces de plancher et chauffée, HPE.
- **Usage principal** : typologie d'usage d'un site ou d'un bâtiment. Voir `ipper://referentiels/usages`.
- **Site vérifié** (`estVerifie`) : site dont l'OP a confirmé le périmètre. **Site complet** (`estIncomplet = false`) : site dont les données obligatoires sont renseignées (notamment les surfaces de tous ses bâtiments).
- **Adresse BAN** : adresse normalisée de la Base Adresse Nationale, identifiée par sa clé `cleInteropBan` (ex. `94080_3565_00053_bis`).

## Énergie et eau
- **PDL** (point de livraison) : compteur ou point de comptage rattaché à un site : `electricite` (PDL/PRM Enedis), `gaz_naturel` (PCE GRDF), `rcu_rfu` (réseau de chaleur ou de froid), `hors_reseau` (fioul, bois, GPL… livrés), `eau` (compteur d'eau, unité m³, opérateur facultatif `distributeurEau`, sans contrat, sans consentement ni collecte).
- **Consommation PDL** : valeur mensuelle d'un PDL réseau, saisie à la main ou collectée via l'API du distributeur (consentement requis). **Livraison** : apport d'énergie d'un PDL hors réseau. **Consommation d'eau** : un volume par compteur d'eau et par année civile, en m³, saisi à la main ; elle ne compte dans aucun total d'énergie.
- **Consommations véhicules / éclairage public** : saisies annuelles de l'OP, hors sites.

## Indicateurs
- **Surface de plancher totale** d'un OP : somme des surfaces de plancher de ses bâtiments ; `hasBatimentsSansSurface` signale des bâtiments sans surface.
- **Complétude** (statistiques) : part des sites / bâtiments dont les données obligatoires sont renseignées.
- **Activité** : actions des membres tracées dans le journal d'audit depuis le 2026-03-31 (créations, modifications, suppressions).
"""


def _markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def register_resources(mcp: FastMCP) -> None:
    @mcp.resource(
        "ipper://glossaire",
        name="glossaire",
        title="Glossaire IPPER",
        description="Vocabulaire d'IPPER et définitions des indicateurs renvoyés par les outils.",
        mime_type="text/markdown",
    )
    def glossaire() -> str:
        return GLOSSAIRE

    @mcp.resource(
        "ipper://referentiels/usages",
        name="usages",
        title="Usages principaux des sites et bâtiments",
        description="Valeurs acceptées pour usagePrincipal, avec leur libellé.",
        mime_type="text/markdown",
    )
    def usages() -> str:
        rows = [
            [usage.value, USAGE_BATIMENT_LABELS.get(usage, "")]
            for usage in UsageBatimentEnum
        ]
        return "# Usages principaux (`usagePrincipal`)\n\n" + _markdown_table(
            ["Valeur", "Libellé"], rows
        )

    @mcp.resource(
        "ipper://referentiels/types-op",
        name="types_op",
        title="Types d'organismes publics",
        description="Valeurs de typeOp des organismes publics.",
        mime_type="text/markdown",
    )
    def types_op() -> str:
        return "# Types d'organismes publics (`typeOp`)\n\n" + "\n".join(
            f"- `{type_op.value}`" for type_op in TypeOpEnum
        )

    @mcp.resource(
        "ipper://roles",
        name="roles",
        title="Rôles et permissions",
        description="Matrice des permissions par rôle et par module ; rôles globaux de l'équipe IPPER.",
        mime_type="text/markdown",
    )
    def roles() -> str:
        headers = ["Rôle"] + [module.value for module in ModuleEnum]
        rows = []
        for role in RoleEnum:
            permissions = PERMISSIONS_BY_ROLE.get(role, {})
            rows.append(
                [role.value]
                + [
                    "".join(
                        p.value[0]
                        for p in PermissionEnum
                        if p in permissions.get(module, set())
                    )
                    or "-"
                    for module in ModuleEnum
                ]
            )
        return (
            "# Rôles et permissions\n\n"
            "r = read, w = write, d = delete. Rôles globaux (toute la plateforme) : "
            + ", ".join(f"`{role.value}`" for role in sorted(GLOBAL_ROLES))
            + ". Les autres rôles sont attribués par organisme public et hérités "
            "sur ses OP enfants.\n\n" + _markdown_table(headers, rows)
        )

    @mcp.resource(
        "ipper://outils",
        name="outils",
        title="Outils du serveur MCP IPPER",
        description="Liste documentée des outils exposés, avec leur nature (lecture ou écriture).",
        mime_type="text/markdown",
    )
    async def outils(ctx: Context) -> str:
        tools = sorted(await ctx.fastmcp.list_tools(), key=lambda t: t.name)
        rows = [
            [
                f"`{tool.name}`",
                "écriture" if MCP_WRITE_TAG in tool.tags else "lecture",
                (tool.description or "").split("\n")[0],
            ]
            for tool in tools
        ]
        return (
            "# Outils du serveur MCP IPPER\n\n"
            "Les outils d'écriture n'apparaissent que si l'environnement les expose "
            "(`MCP_WRITE_MODE`) et peuvent exiger une confirmation du membre.\n\n"
            + _markdown_table(["Outil", "Nature", "Description"], rows)
        )
