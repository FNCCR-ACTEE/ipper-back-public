#!/usr/bin/env bash
# ===================================================================
# IPPER - Complete project setup (make init-from-scratch)
# ===================================================================
# Idempotent onboarding from a fresh clone: prerequisites per platform
# (macOS, Linux, Windows/WSL), GitHub authentication through gh, SOPS
# secrets, uv, prek hooks, front clone, Docker stack, database and the
# fictitious @example.org accounts to log in with (magic link logged by the worker).
#
# Usage:
#   scripts/init-project.sh              full onboarding
#   scripts/init-project.sh --check-only prerequisites only (make doctor)
#
# State between runs: .ipper-init-config (non-secret values only, removed
# at the end of a successful run and by make clean-all).

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

CONFIG_FILE="$PROJECT_ROOT/.ipper-init-config"
export CONFIG_FILE

# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=scripts/lib/platform.sh
. "$SCRIPT_DIR/lib/platform.sh"
# shellcheck source=scripts/lib/prereqs.sh
. "$SCRIPT_DIR/lib/prereqs.sh"
# shellcheck source=scripts/lib/github.sh
. "$SCRIPT_DIR/lib/github.sh"
# shellcheck source=scripts/lib/sops.sh
. "$SCRIPT_DIR/lib/sops.sh"

TOTAL_STEPS=12
USERS_YAML="app/fixtures/data/users.yaml"
USERS_LOCAL_YAML="app/fixtures/data/users.local.yaml"
FRONT_DIR="${FRONT_DIR:-$(make -s print-front-dir 2>/dev/null || echo "$PROJECT_ROOT/../ipper-front")}"
FRONT_PORT="$(get_env_var FRONT_PORT .env 2>/dev/null)"
FRONT_PORT="${FRONT_PORT:-4200}"

# step_header <number> <title>: single source of truth for the numbering.
step_header() {
    echo ""
    print_header "═══ ÉTAPE $1/$TOTAL_STEPS - $2 ═══"
    echo ""
}

# ===================================================================
# WELCOME
# ===================================================================
show_welcome() {
    is_interactive && clear
    echo ""
    print_header "╔══════════════════════════════════════════════════════════════╗"
    print_header "║                    🏢 IPPER PROJECT                          ║"
    print_header "╚══════════════════════════════════════════════════════════════╝"
    echo ""
    echo -e "${CYAN}Inventaire Public du Patrimoine, de l'Énergie et de la Rénovation${NC}"
    echo -e "Application de gestion du patrimoine bâti public pour les collectivités"
    echo -e "Stack : FastAPI + PostgreSQL/PostGIS + Angular 21 (Node 24)"
    echo -e "Dépôts : github.com/$GITHUB_BACK_REPO et github.com/$GITHUB_FRONT_REPO"
    echo ""
    print_header "════════════════════════════════════════════════════════════════"
}

# ===================================================================
# STEP 1 - PREREQUISITES
# ===================================================================
step_prerequisites() {
    step_header 1 "Vérification des prérequis"
    check_prerequisites

    echo ""
    print_warning "🔐 Prérequis VPN ACTEE"
    print_info "La connexion locale passe par le Keycloak du compose (comptes @example.org) ;"
    print_info "le sandbox ProConnect, optionnel, demande le VPN ACTEE (demandez-le à votre référent)."
}

# ===================================================================
# STEP 2 - GIT IDENTITY
# ===================================================================
step_git_identity() {
    step_header 2 "Identité Git"

    local git_email git_name
    git_email="$(git config user.email 2>/dev/null || true)"
    git_name="$(git config user.name 2>/dev/null || true)"

    if [ -z "$git_name" ]; then
        ask_value "Votre nom complet (pour Git)" git_name
        git config --global user.name "$git_name"
    fi
    if [ -z "$git_email" ]; then
        ask_value "Votre email (pour Git)" git_email
        git config --global user.email "$git_email"
    fi

    save_config GIT_NAME "$git_name"
    save_config GIT_EMAIL "$git_email"
    print_success "Git : $git_name <$git_email>"
}

# ===================================================================
# STEP 3 - GITHUB (gh CLI)
# ===================================================================
step_github() {
    step_header 3 "Authentification GitHub (gh)"

    print_info "gh remplace l'ancien token GitLab : clone du front, création de PR,"
    print_info "accès optionnel au registre d'images GHCR. Le token reste dans le trousseau."
    echo ""

    ensure_gh_auth
    ensure_gh_scopes
    ensure_git_protocol
    ensure_org_access
    ghcr_login_optional
}

# ===================================================================
# STEP 4 - UPSIGNON AND SOPS KEY
# ===================================================================
step_upsignon() {
    step_header 4 "Secrets partagés (UpSignOn, SOPS)"

    echo "UpSignOn est le coffre de secrets de l'équipe IPPER. Il contient la clé age"
    echo "partagée FNCCR ($SOPS_KEY_FILE_NAME). Sans elle, la stack démarre et la connexion locale"
    echo "passe par le Keycloak du compose ; seuls les secrets partagés (Brevo...) restent vides."
    print_info "📘 Onboarding (Notion) :"
    echo "   https://www.notion.so/Onboarding-2a99b50da0a4802c8eb0de4db4e64a4d#2a99b50da0a48054a788f4bd20d47f34"

    if find_age_key_file > /dev/null; then
        print_success "Clé age trouvée : $(find_age_key_file)"
        return 0
    fi

    print_sops_key_help
    while true; do
        pause_for_enter "Placez $SOPS_KEY_FILE_NAME à l'un de ces deux endroits, puis Entrée pour continuer..."
        if find_age_key_file > /dev/null; then
            print_success "Clé age trouvée : $(find_age_key_file)"
            return 0
        fi
        print_warning "Toujours aucune clé age"
        if ! ask_yes_no "Réessayer ? (Non = continuer sans les secrets partagés)" true; then
            return 0
        fi
    done
}

# ===================================================================
# STEP 5 - .env
# ===================================================================
step_environment() {
    step_header 5 "Fichier .env"

    if [ -f .env ]; then
        local provider_name
        provider_name="$(get_env_var OIDC_PROVIDER_NAME .env)"
        if [ -n "$provider_name" ]; then
            print_success ".env déjà configuré (fournisseur d'identité : $provider_name)"
            if ! ask_yes_no "Le reconstruire quand même ?" false; then
                return 0
            fi
        fi
        "$SCRIPT_DIR/setup-env.sh" --force
        return 0
    fi
    "$SCRIPT_DIR/setup-env.sh"
}

# ===================================================================
# STEP 6 - PYTHON DEPENDENCIES (uv)
# ===================================================================
step_backend_deps() {
    step_header 6 "Dépendances Python (uv)"

    print_info "uv sync --dev (Python 3.14 provisionné par uv si besoin)..."
    uv sync --dev
    print_success "Dépendances backend installées"
}

# ===================================================================
# STEP 7 - PREK HOOKS
# ===================================================================
step_prek_hooks() {
    step_header 7 "Hooks git (prek)"
    make install-prek
}

# ===================================================================
# STEP 8 - FRONTEND
# ===================================================================
step_frontend() {
    step_header 8 "Dépôt frontend ($FRONT_DIR)"

    if [ -d "$FRONT_DIR/.git" ]; then
        print_success "ipper-front déjà présent"
        print_info "Mise à jour (git pull origin develop)..."
        git -C "$FRONT_DIR" pull --ff-only origin develop || print_warning "Mise à jour du front impossible (modifications locales ?)"
    else
        print_info "Clonage de $GITHUB_FRONT_REPO..."
        gh_clone_front "$FRONT_DIR"
        print_success "Frontend cloné dans $FRONT_DIR"
    fi
    ensure_front_npmrc "$FRONT_DIR" || print_warning "Sans .npmrc, le build du front (npm ci) échouera"
    print_info "Le front tourne dans Docker (Dockerfile.local) : aucun npm install nécessaire ici."
}

# ===================================================================
# STEP 9 - DOCKER STACK
# ===================================================================
step_docker_stack() {
    step_header 9 "Stack Docker"

    print_info "Nettoyage de la stack de ce projet (conteneurs et volumes)..."
    # Scoped to this compose project: other stacks (worktrees) are untouched.
    docker compose down --remove-orphans --volumes
    print_info "Build et démarrage..."
    make up-build
    print_info "Attente du démarrage..."
    sleep 10
    print_success "Services démarrés"
}

# ===================================================================
# STEP 10 - DATABASE
# ===================================================================
step_database() {
    step_header 10 "Base de données"

    make setup-db || print_warning "Échec setup DB : relancez 'make setup-db' après diagnostic (make flogs-back)"
    echo ""
    docker compose ps
}

# ===================================================================
# STEP 11 - TEST ACCOUNTS
# ===================================================================
step_test_accounts() {
    step_header 11 "Comptes de test"

    print_info "La base contient des comptes fictifs, un par rôle ($USERS_YAML) :"
    echo "   • ipper-admin@example.org, ipper-editor@example.org (rôles globaux)"
    echo "   • admin@example.org, editor@example.org, reader@example.org… (Vincennes)"
    echo "   • nouveau@example.org, prive@example.org, prive-editor@example.org (parcours d'arrivée)"
    print_info "Connexion par lien magique : en local, le lien s'affiche dans"
    print_info "les logs du worker (make flogs-worker), aucun e-mail n'est envoyé."
    if [ -f "$USERS_LOCAL_YAML" ]; then
        print_success "$USERS_LOCAL_YAML présent : vos comptes sont chargés en plus"
    else
        print_info "Pour garder votre compte réel : copiez"
        print_info "$USERS_LOCAL_YAML.example en $USERS_LOCAL_YAML (non suivi) puis make update-users"
    fi
}

# ===================================================================
# STEP 12 - CONNECTION TEST
# ===================================================================
step_connection_test() {
    step_header 12 "Test de connexion"

    echo "  • Frontend : http://localhost:$FRONT_PORT"
    echo "  • API (same-origin) : http://localhost:$FRONT_PORT/api/docs"
    echo ""
    print_info "Connectez-vous avec un compte @example.org, mot de passe « ipper » (Keycloak du"
    print_info "compose), ou par lien magique (make flogs-worker)."

    if ask_yes_no "La connexion fonctionne-t-elle ?" true; then
        print_success "Configuration validée"
        return 0
    fi

    echo ""
    print_warning "Erreurs courantes :"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    print_error "Lien magique absent des logs du worker"
    echo "   1. Worker démarré ? docker compose ps worker"
    echo "   2. MAGIC_LINK_ENABLED=true et ENVIRONMENT=local dans .env ?"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    print_error "401 (IdentityProviderTokenRequestError) : le fournisseur refuse le code"
    echo "   1. Keycloak démarré ? docker compose ps keycloak"
    echo "   2. Bloc OIDC_* de .env identique à .env.example ?"
    echo "   💡 Reconstruire : make setup-env SETUP_ENV_ARGS=--force"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    print_error "403 (UserNotFoundError) : utilisateur absent de la base IPPER"
    echo "   1. E-mail exact dans $USERS_LOCAL_YAML (ou compte @example.org) ?"
    echo "   2. make update-users après modification"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    print_info "Logs : make flogs-back / make flogs-worker / make flogs-front ; redémarrage : make restart-back"
    return 1
}

# ===================================================================
# COMPLETION
# ===================================================================
show_completion() {
    local validated="$1"
    echo ""
    if [ "$validated" = true ]; then
        print_header "╔══════════════════════════════════════════════════════════════╗"
        print_header "║           🎉 INSTALLATION TERMINÉE AVEC SUCCÈS !             ║"
        print_header "╚══════════════════════════════════════════════════════════════╝"
    else
        print_header "╔══════════════════════════════════════════════════════════════╗"
        print_header "║           ⚠️  INSTALLATION PARTIELLEMENT TERMINÉE            ║"
        print_header "╚══════════════════════════════════════════════════════════════╝"
        print_warning "Connexion non validée : voir les erreurs courantes ci-dessus"
        print_info ".ipper-init-config est conservé pour relancer le script plus vite"
    fi
    echo ""
    print_success "Accès :"
    echo "   • Frontend : http://localhost:$FRONT_PORT"
    echo "   • API : http://localhost:$FRONT_PORT/api/docs"
    echo "   • pgAdmin : make up-pgadmin"
    echo ""
    print_success "Commandes utiles :"
    echo "   • make help / make doctor"
    echo "   • make flogs-back, make flogs-front"
    echo "   • make worktree BRANCH=feat/is-123-x   (stack parallèle pour une branche)"
    echo ""
}

# ===================================================================
# MAIN
# ===================================================================
main() {
    case "${1:-}" in
        --check-only)
            print_header "🩺 IPPER - Vérification des prérequis"
            echo ""
            check_prerequisites || exit 1
            echo ""
            report_age_key
            exit 0
            ;;
        -h | --help)
            sed -n '/^# Usage:/,/^# State/p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        "") ;;
        *)
            print_error "Option inconnue : $1"
            exit 1
            ;;
    esac

    show_welcome
    init_config_file

    step_prerequisites
    step_git_identity
    step_github
    step_upsignon
    step_environment
    step_backend_deps
    step_prek_hooks
    step_frontend
    step_docker_stack
    step_database
    step_test_accounts

    local validated=false
    if step_connection_test; then
        validated=true
        rm -f "$CONFIG_FILE"
    fi
    show_completion "$validated"
}

trap 'echo ""; print_warning "Installation interrompue par l'\''utilisateur"; exit 1' INT

main "$@"
