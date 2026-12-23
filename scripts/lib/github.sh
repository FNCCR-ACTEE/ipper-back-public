#!/usr/bin/env bash
# ===================================================================
# IPPER - GitHub CLI helpers
# ===================================================================
# Sourced by scripts/init-project.sh. Everything that used to need a GitLab
# personal access token (front clone, registry login, merge request) goes
# through `gh`, whose token lives in the system keyring: no secret is ever
# written to disk by the onboarding scripts.

if [ -n "${IPPER_GITHUB_SH_LOADED:-}" ]; then
    return 0
fi
IPPER_GITHUB_SH_LOADED=1

IPPER_GITHUB_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$IPPER_GITHUB_LIB_DIR/common.sh"

GITHUB_HOST="github.com"
GITHUB_ORG="FNCCR-ACTEE"
# shellcheck disable=SC2034  # used by scripts/init-project.sh
GITHUB_BACK_REPO="$GITHUB_ORG/ipper-back"
GITHUB_FRONT_REPO="$GITHUB_ORG/ipper-front"
# repo: clone, push, PR. read:packages: pull the deployment images from GHCR.
# workflow: push changes under .github/workflows.
GITHUB_SCOPES="repo,read:packages,workflow"

# gh_logged_in: an active github.com account exists in gh.
gh_logged_in() {
    gh auth status -h "$GITHUB_HOST" > /dev/null 2>&1
}

# gh_scopes: scopes of the ACTIVE token (robust when several accounts are
# logged in), read from the X-OAuth-Scopes header of the API.
gh_scopes() {
    gh api -i user 2>/dev/null \
        | awk -F': ' 'tolower($1) == "x-oauth-scopes" { print $2 }' \
        | tr -d '\r'
}

# gh_has_scope <scope>
gh_has_scope() {
    gh_scopes | tr ',' '\n' | sed 's/^ *//; s/ *$//' | grep -qx "$1"
}

# gh_login_user: login of the active account.
gh_login_user() {
    gh api user --jq .login 2>/dev/null
}

# ensure_gh_auth: logs in when needed (interactive device/browser flow).
ensure_gh_auth() {
    if gh_logged_in; then
        print_success "gh connecté : $(gh_login_user)"
        return 0
    fi
    if ! is_interactive; then
        print_error "gh n'est pas connecté : lancez 'gh auth login -h $GITHUB_HOST -s $GITHUB_SCOPES'"
        return 1
    fi
    print_info "Connexion à GitHub via gh (navigateur ou code à saisir)..."
    gh auth login -h "$GITHUB_HOST" -s "$GITHUB_SCOPES" || {
        print_error "Connexion gh échouée"
        return 1
    }
    print_success "gh connecté : $(gh_login_user)"
}

# ensure_gh_scopes: repo is mandatory, read:packages only warns (GHCR is optional).
ensure_gh_scopes() {
    if ! gh_has_scope repo; then
        print_warning "Le token gh n'a pas le scope 'repo' (clone, push, PR)"
        if is_interactive && ask_yes_no "Ajouter le scope repo maintenant (gh auth refresh) ?" true; then
            gh auth refresh -h "$GITHUB_HOST" -s repo || return 1
        else
            print_error "Scope repo requis : gh auth refresh -h $GITHUB_HOST -s repo"
            return 1
        fi
    fi
    if ! gh_has_scope read:packages; then
        print_warning "Le token gh n'a pas le scope 'read:packages' : requis pour installer les paquets"
        print_warning "npm @fnccr-actee du front (.npmrc) et pour les images GHCR"
        if is_interactive && ask_yes_no "Ajouter le scope read:packages maintenant (gh auth refresh) ?" true; then
            gh auth refresh -h "$GITHUB_HOST" -s read:packages || print_warning "Refresh échoué : gh auth refresh -s read:packages"
        fi
    fi
    print_success "Scopes gh : $(gh_scopes)"
}

# ensure_front_npmrc <front-dir> [source-front-dir]
# The front needs a git-ignored .npmrc holding a GitHub Packages token for
# the @fnccr-actee scope (Dockerfile.local copies it before npm ci). Reuse
# the one of another checkout when given, otherwise fill .npmrc-example
# with the gh token (read:packages scope).
ensure_front_npmrc() {
    local front_dir="$1" source_dir="${2:-}" token
    if [ -f "$front_dir/.npmrc" ]; then
        print_success ".npmrc présent dans $front_dir"
        return 0
    fi
    if [ -n "$source_dir" ] && [ -f "$source_dir/.npmrc" ]; then
        cp "$source_dir/.npmrc" "$front_dir/.npmrc"
        chmod 600 "$front_dir/.npmrc"
        print_success ".npmrc copié depuis $source_dir"
        return 0
    fi
    if [ ! -f "$front_dir/.npmrc-example" ]; then
        print_warning ".npmrc-example introuvable dans $front_dir : créez .npmrc à la main"
        return 1
    fi
    if ! gh_has_scope read:packages; then
        print_warning "Impossible de générer .npmrc : scope gh read:packages absent (gh auth refresh -s read:packages)"
        return 1
    fi
    token="$(gh auth token)"
    NPM_TOKEN="$token" awk '{ gsub(/\$\{NODE_AUTH_TOKEN\}/, ENVIRON["NPM_TOKEN"]); print }' \
        "$front_dir/.npmrc-example" > "$front_dir/.npmrc"
    chmod 600 "$front_dir/.npmrc"
    print_success ".npmrc généré dans $front_dir avec le token gh (registre npm.pkg.github.com)"
}

# ensure_git_protocol: with HTTPS, let gh feed git its credentials so that
# `git push` works without a stored token.
ensure_git_protocol() {
    local protocol
    protocol="$(gh config get git_protocol -h "$GITHUB_HOST" 2>/dev/null || gh config get git_protocol 2>/dev/null)"
    case "$protocol" in
        https | "")
            if gh auth setup-git -h "$GITHUB_HOST" > /dev/null 2>&1; then
                print_success "git configuré pour utiliser le token gh (HTTPS)"
            else
                print_warning "gh auth setup-git a échoué : les push HTTPS demanderont un token"
            fi
            ;;
        ssh)
            print_success "Protocole git : SSH (clé SSH GitHub requise)"
            ;;
    esac
}

# ensure_org_access: the token must see the private repositories.
ensure_org_access() {
    if gh repo view "$GITHUB_FRONT_REPO" --json name > /dev/null 2>&1; then
        print_success "Accès à l'organisation $GITHUB_ORG vérifié"
        return 0
    fi
    print_error "Le compte gh actif ($(gh_login_user)) ne voit pas $GITHUB_FRONT_REPO"
    print_info "Demandez une invitation dans l'organisation $GITHUB_ORG, ou changez de compte : gh auth switch"
    return 1
}

# ghcr_login_optional: not needed for the local stack (built from source).
ghcr_login_optional() {
    if ! gh_has_scope read:packages; then
        print_info "Connexion GHCR ignorée (scope read:packages absent) : optionnelle en local"
        return 0
    fi
    if ! ask_yes_no "Se connecter à ghcr.io pour tirer les images de déploiement (optionnel) ?" false; then
        return 0
    fi
    if gh auth token | docker login ghcr.io -u "$(gh_login_user)" --password-stdin > /dev/null 2>&1; then
        print_success "Connecté à ghcr.io"
    else
        print_warning "Connexion ghcr.io échouée : réessayez plus tard avec 'make login'"
    fi
}

# gh_clone_front <dir>
gh_clone_front() {
    gh repo clone "$GITHUB_FRONT_REPO" "$1"
}
