"""Guided prompts of the MCP server: the scenarios the IPPER team runs most.

A prompt encodes the right sequence of tools for a scenario, so the model
follows it instead of improvising. The user launches one from the client
(slash command / prompt menu) with its arguments.
"""

from fastmcp import FastMCP


def register_prompts(mcp: FastMCP) -> None:
    @mcp.prompt(
        name="creer-site",
        description=(
            "Créer un site IPPER à partir d'un lieu (nom d'équipement ou adresse) "
            "sur un organisme public, en suivant les étapes du formulaire."
        ),
    )
    def creer_site(organisme: str, lieu: str) -> str:
        return f"""Crée dans IPPER le site « {lieu} » pour l'organisme « {organisme} », en procédant comme le formulaire de création de site :

1. `rechercher_organisme` avec « {organisme} » pour obtenir son SIREN (`op_id`). S'il y a plusieurs candidats plausibles, demande-moi lequel.
2. Si « {lieu} » n'est pas une adresse postale précise, retrouve d'abord son adresse (recherche web ou site de la collectivité), puis `localiser_parcelles` avec cette adresse et le code INSEE de la commune. Montre-moi le lieu candidat retenu et ses parcelles ; en cas de doute, demande-moi confirmation.
3. `preparer_site` avec le SIREN et les parcelles retenues. Présente-moi les bâtiments RNB trouvés, le regroupement proposé en bâtiments (numéro, RNB, surface au sol) et les adresses candidates. Je peux fusionner, séparer ou écarter des RNB.
4. Prépare le récapitulatif du site : nom, usage principal (choisir parmi la ressource ipper://referentiels/usages, me demander si ambigu), adresse (clé BAN parmi les candidates ou celle de l'étape 2), parcelles, bâtiments avec leur nom et, si je les connais, leurs surfaces et année de construction.
5. Après mon accord explicite, `creer_site`. Donne-moi l'identifiant du site créé et signale ce qui reste à compléter (surfaces manquantes, site non vérifié).

Ne crée rien sans mon accord à l'étape 5."""

    @mcp.prompt(
        name="bilan-op",
        description="Bilan d'un organisme public : patrimoine, usage de la plateforme, complétude des données.",
    )
    def bilan_op(organisme: str) -> str:
        return f"""Fais-moi le bilan de l'organisme public « {organisme} » dans IPPER :

1. `rechercher_organisme` pour obtenir son SIREN (demande-moi en cas d'homonymes), puis `detail_organisme`.
2. `indicateurs_organisme` (surface de plancher, sites, PDL) et `statistiques_organisme` (utilisateurs, dates d'arrivée et d'activité, sites complets / vérifiés / avec PDL, PDL avec consommation, années de consommation véhicules et éclairage public). Si l'organisme n'a aucun compte, dis-le et limite-toi aux indicateurs.
3. `rechercher_utilisateur` avec `opId` pour lister l'équipe (noms, rôles, dernière connexion).

Rédige un bilan en trois parties : patrimoine, usage de la plateforme, qualité des données (ce qui manque pour que les sites soient complets). Chiffres exacts, pas d'estimation ; termes définis dans ipper://glossaire."""

    @mcp.prompt(
        name="comptes-en-attente",
        description=(
            "Passer en revue les comptes en attente de validation et proposer leur activation "
            "(type_compte : tous, public, prive)."
        ),
    )
    def comptes_en_attente(type_compte: str = "tous") -> str:
        filtre = {
            "public": "apiEntrepriseStatut = public_op_external (administrations non référencées) puis known_op (agents d'un organisme référencé)",
            "prive": "apiEntrepriseStatut = private_entity",
        }.get(type_compte.lower(), "sans filtre apiEntrepriseStatut")
        return f"""Passe en revue les comptes en attente de validation dans IPPER (type : {type_compte}) :

1. `rechercher_utilisateur` avec `isPending=true`, {filtre}, `pageSize=50` ; parcours les pages si nécessaire.
2. Pour chaque compte : nom, email, organisme déduit du SIREN (`apiEntrepriseNom` / `apiEntrepriseStatut`), SIRET ProConnect, date de création, rôle présélectionné s'il y en a un. Pour un `known_op`, `detail_organisme` sur le SIREN pour nommer l'organisme.
3. Présente un tableau, puis pour chaque compte propose : activer, demander des précisions, ou laisser en attente, avec la raison (par exemple une entité privée sans mandat d'un OP ne s'active pas sans vérification).
4. N'appelle `activer_utilisateur` que compte par compte, après mon accord explicite pour chacun."""

    @mcp.prompt(
        name="activite-semaine",
        description="Synthèse de l'activité de la plateforme sur les 7 derniers jours.",
    )
    def activite_semaine() -> str:
        return """Fais la synthèse de l'activité d'IPPER sur les 7 derniers jours :

1. `statistiques_activite` avec `dateDebut` = aujourd'hui moins 6 jours et `dateFin` = aujourd'hui (jours civils Europe/Paris).
2. Résume : comptes créés et activés, connexions par jour et utilisateurs les plus actifs, actions par type d'entité et par organisme (top 5), comptes jamais connectés ou sans action depuis 90 jours.
3. Compare avec la semaine précédente (nouvel appel sur les 7 jours d'avant) et signale les évolutions notables.

Format : quelques lignes de synthèse puis un tableau par thème. Chiffres exacts."""
