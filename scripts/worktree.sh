#!/usr/bin/env bash
# ===================================================================
# IPPER - One full local stack per branch, through git worktrees
# ===================================================================
# A worktree stack = a linked checkout of ipper-back, a linked checkout of
# ipper-front on the SAME branch name (the review apps pair the two sides
# the same way) and a dedicated .env: its own compose project name
# (ipper-<slug>, hence its own containers and volumes) and shifted ports,
# so it runs next to the main stack.
#
# Usage:
#   scripts/worktree.sh add <branch> [--port-offset N] [--dir PATH] [--no-front] [--no-sync]
#   scripts/worktree.sh env [--port-offset N] [--no-front] [--no-sync]
#       (from inside an existing linked worktree, e.g. one created by
#        `git worktree add` or by Claude Code's EnterWorktree)
#   scripts/worktree.sh remove <branch> [--delete-branch]
#   scripts/worktree.sh list
#
# Defaults: worktrees are created as siblings of the main checkout
# ($WORKTREE_ROOT/ipper-back-<slug> and ipper-front-<slug>), the port offset
# is 10 x (number of existing linked worktrees), bumped until free.

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=scripts/lib/platform.sh
. "$SCRIPT_DIR/lib/platform.sh"
# shellcheck source=scripts/lib/github.sh
. "$SCRIPT_DIR/lib/github.sh"

# When run through `make worktree*`, the calling Makefile exports the stack
# settings of ITS checkout (project name, ports, FRONT_DIR). They must not
# leak into the nested `make -C <worktree>` and `docker compose` calls below,
# which have to read the worktree's own .env.
unset COMPOSE_PROJECT_NAME API_PORT FRONT_PORT DATABASE_HOST_PORT PGADMIN_PORT S3_PORT S3_CONSOLE_PORT AV_SCANNER_PORT FRONT_DIR

MAIN_ROOT="$(main_repo_root)"
WORKTREE_ROOT="${WORKTREE_ROOT:-$(cd "$MAIN_ROOT/.." && pwd)}"
# Main front checkout, resolved by the MAIN Makefile (not a worktree .env).
FRONT_MAIN="$(make -C "$MAIN_ROOT" -s print-front-dir 2>/dev/null || echo "$WORKTREE_ROOT/ipper-front")"
BASE_API_PORT=8000

port_offset=""
custom_dir=""
with_front=true
with_sync=true
delete_branch=false

usage() {
    sed -n '/^# Usage:/,/^# Defaults/p' "$0" | sed 's/^# \{0,1\}//'
}

parse_options() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --port-offset) port_offset="$2"; shift ;;
            --dir) custom_dir="$2"; shift ;;
            --no-front) with_front=false ;;
            --no-sync) with_sync=false ;;
            --delete-branch) delete_branch=true ;;
            -h | --help) usage; exit 0 ;;
            *) print_error "Option inconnue : $1"; usage; exit 1 ;;
        esac
        shift
    done
}

slug_for() {
    "$SCRIPT_DIR/review_app_slug.sh" "$1"
}

# worktree_path_for <repo-dir> <branch>: path of the worktree on that branch.
worktree_path_for() {
    git -C "$1" worktree list --porcelain \
        | awk -v ref="branch refs/heads/$2" '
            /^worktree / { path = substr($0, 10) }
            $0 == ref { print path; exit }'
}

# remove_worktree <repo-dir> <path> <label>: `git worktree remove` refuses a
# tree holding untracked files, even ignored ones (.env, .npmrc, .angular):
# --force is safe when `git status` reports nothing, otherwise ask.
remove_worktree() {
    local repo="$1" path="$2" label="$3" force="--force"
    if [ -n "$(git -C "$path" status --porcelain 2>/dev/null)" ]; then
        print_warning "Modifications non committées dans $path"
        ask_yes_no "Supprimer quand même (--force) ?" false || force=""
    fi
    if git -C "$repo" worktree remove $force "$path"; then
        print_success "Worktree $label supprimé : $path"
    else
        print_error "Suppression du worktree $label refusée : $path"
        return 1
    fi
}

# used_api_ports: API_PORT of every back worktree that has a .env.
used_api_ports() {
    local path
    git -C "$MAIN_ROOT" worktree list --porcelain | awk '/^worktree / { print substr($0, 10) }' \
        | while IFS= read -r path; do
            [ -f "$path/.env" ] && get_env_var API_PORT "$path/.env"
        done
}

# next_port_offset: 10 x number of linked worktrees, bumped until the API
# port is not used by another worktree's .env.
next_port_offset() {
    local count offset used
    count="$(git -C "$MAIN_ROOT" worktree list --porcelain | grep -c '^worktree ' || true)"
    offset=$(( (count - 1) * 10 ))
    [ "$offset" -lt 10 ] && offset=10
    used="$(used_api_ports)"
    while printf '%s\n' "$used" | grep -qx "$((BASE_API_PORT + offset))"; do
        offset=$((offset + 10))
    done
    echo "$offset"
}

# add_worktree <repo-dir> <branch> <target-dir>: existing local branch,
# existing remote branch, or a new branch from origin/develop.
add_worktree() {
    local repo="$1" branch="$2" target="$3"
    git -C "$repo" fetch --quiet origin
    if git -C "$repo" show-ref --verify --quiet "refs/heads/$branch"; then
        git -C "$repo" worktree add "$target" "$branch"
    elif git -C "$repo" show-ref --verify --quiet "refs/remotes/origin/$branch"; then
        git -C "$repo" worktree add --track -b "$branch" "$target" "origin/$branch"
    else
        print_info "Branche $branch inexistante dans $(basename "$repo") : création depuis origin/develop"
        git -C "$repo" worktree add -b "$branch" "$target" origin/develop
    fi
}

# ensure_front_worktree <branch> <slug>: prints the front dir to use.
ensure_front_worktree() {
    local branch="$1" slug="$2" existing target
    if [ "$with_front" != true ]; then
        echo "$FRONT_MAIN"
        return 0
    fi
    if [ ! -d "$FRONT_MAIN/.git" ]; then
        print_warning "Front principal introuvable ($FRONT_MAIN) : le worktree utilisera ce chemin tel quel" >&2
        echo "$FRONT_MAIN"
        return 0
    fi
    existing="$(worktree_path_for "$FRONT_MAIN" "$branch")"
    if [ -n "$existing" ]; then
        print_success "Worktree front existant : $existing" >&2
        echo "$existing"
        return 0
    fi
    target="$WORKTREE_ROOT/ipper-front-$slug"
    print_info "Worktree front : $target" >&2
    add_worktree "$FRONT_MAIN" "$branch" "$target" >&2
    # .npmrc is git-ignored: reuse the main checkout's one, or generate it.
    ensure_front_npmrc "$target" "$FRONT_MAIN" >&2 || true
    echo "$target"
}

# Login of a worktree stack: the Keycloak of the compose stack,
# whatever the main .env says (ProConnect only redirects to port 4200). Same
# values as the OIDC block of .env.example.
DEV_IDP_SETTINGS=(
    "OIDC_PROVIDER_NAME=Keycloak"
    "OIDC_DISCOVERY_URL=http://keycloak:8080/realms/ipper/.well-known/openid-configuration"
    "OIDC_CLIENT_ID=ipper"
    "OIDC_CLIENT_SECRET=ipper-dev-secret" # pragma: allowlist secret
    "OIDC_SCOPES=\"openid given_name usual_name email uid siret\""
    "OIDC_CLAIM_PRENOM=given_name"
    "OIDC_CLAIM_NOM=usual_name"
    "OIDC_CLAIM_SIRET=siret"
    "OIDC_TOKEN_AUTH_METHOD=client_secret_post"
)

# write_env <back-dir> <slug> <front-dir> <offset>: dedicated .env, built
# from the main .env (secrets already there) or from .env.example + SOPS.
write_env() {
    local back_dir="$1" slug="$2" front_dir="$3" offset="$4"
    local -a args
    args=(--non-interactive --force --output "$back_dir/.env" --port-offset "$offset"
        --set "COMPOSE_PROJECT_NAME=ipper-$slug" --set "FRONT_DIR=$front_dir"
        --set "MAGIC_LINK_ENABLED=true")
    local setting
    for setting in "${DEV_IDP_SETTINGS[@]}"; do
        args+=(--set "$setting")
    done
    if [ -f "$MAIN_ROOT/.env" ]; then
        args+=(--base "$MAIN_ROOT/.env" --no-sops)
    else
        args+=(--base "$back_dir/.env.example")
    fi
    (cd "$back_dir" && "$SCRIPT_DIR/setup-env.sh" "${args[@]}")
}

sync_venv() {
    [ "$with_sync" = true ] || return 0
    if command -v uv > /dev/null 2>&1; then
        print_info "uv sync --dev dans $1..."
        (cd "$1" && uv sync --dev --quiet) || print_warning "uv sync a échoué : lancez-le à la main"
    fi
}

# A linked worktree shares .git/hooks with the main checkout, whose hooks
# carry a --cd to it: without this, a commit here would lint the main
# checkout's files instead of the ones being committed.
install_hooks() {
    "$SCRIPT_DIR/install-worktree-hooks.sh" "$1" \
        || print_warning "hooks prek non installés : lancez scripts/install-worktree-hooks.sh dans $1"
}

print_next_steps() {
    local back_dir="$1" offset="$2"
    echo ""
    print_success "Stack prête dans $back_dir"
    echo "   cd $back_dir && make up-build && make setup-db"
    echo "   Front : http://localhost:$((4200 + offset))   API : http://localhost:$((BASE_API_PORT + offset))"
    echo "   DB (hôte) : localhost:$((5432 + offset))   IdP : http://localhost:$((8180 + offset)) (comptes @example.org, mot de passe ipper)"
    echo "   Connexion : Keycloak du compose ou lien magique"
    echo "   Console S3 : http://localhost:$((9001 + offset))/rustfs/console/   Antivirus (make up-antivirus) : http://localhost:$((9005 + offset))"
    echo ""
}

cmd_add() {
    local branch="$1"; shift
    parse_options "$@"
    [ -n "$branch" ] || { print_error "Branche requise"; usage; exit 1; }

    local slug back_dir front_dir offset
    slug="$(slug_for "$branch")"
    [ "$slug" != local ] || { print_error "Le slug 'local' est réservé"; exit 1; }
    back_dir="${custom_dir:-$WORKTREE_ROOT/ipper-back-$slug}"

    if [ -n "$(worktree_path_for "$MAIN_ROOT" "$branch")" ]; then
        print_error "Un worktree back existe déjà pour $branch : $(worktree_path_for "$MAIN_ROOT" "$branch")"
        print_info "Pour (re)générer son .env : cd <worktree> && make worktree-env"
        exit 1
    fi
    [ ! -e "$back_dir" ] || { print_error "$back_dir existe déjà"; exit 1; }

    print_header "🌳 Worktree $branch (slug $slug)"
    print_info "Worktree back : $back_dir"
    add_worktree "$MAIN_ROOT" "$branch" "$back_dir"

    front_dir="$(ensure_front_worktree "$branch" "$slug")"
    offset="${port_offset:-$(next_port_offset)}"
    write_env "$back_dir" "$slug" "$front_dir" "$offset"
    sync_venv "$back_dir"
    install_hooks "$back_dir"
    print_next_steps "$back_dir" "$offset"
}

cmd_env() {
    parse_options "$@"
    local here branch slug front_dir offset
    here="$(repo_root)"
    if ! is_linked_worktree; then
        print_error "Vous êtes dans le checkout principal : utilisez 'make worktree BRANCH=...' ou 'make setup-env'"
        exit 1
    fi
    branch="$(git -C "$here" branch --show-current)"
    [ -n "$branch" ] || { print_error "HEAD détaché : créez une branche d'abord"; exit 1; }
    slug="$(slug_for "$branch")"

    print_header "🌳 .env du worktree $here (branche $branch, slug $slug)"
    front_dir="$(ensure_front_worktree "$branch" "$slug")"
    if [ -f "$here/.env" ] && [ -z "$port_offset" ]; then
        # Keep the ports of an existing .env so a rerun does not move the stack.
        offset="$(( $(get_env_var API_PORT "$here/.env" | sed 's/[^0-9]//g') - BASE_API_PORT ))"
        [ "$offset" -ge 0 ] 2>/dev/null || offset="$(next_port_offset)"
    else
        offset="${port_offset:-$(next_port_offset)}"
    fi
    write_env "$here" "$slug" "$front_dir" "$offset"
    sync_venv "$here"
    install_hooks "$here"
    print_next_steps "$here" "$offset"
}

cmd_remove() {
    local branch="$1"; shift
    parse_options "$@"
    [ -n "$branch" ] || { print_error "Branche requise"; usage; exit 1; }

    local back_dir front_dir project
    back_dir="$(worktree_path_for "$MAIN_ROOT" "$branch")"
    if [ -z "$back_dir" ]; then
        print_warning "Aucun worktree back pour $branch"
    else
        if [ -f "$back_dir/.env" ]; then
            # Scoped to the worktree's compose project: read it from ITS .env.
            project="$(get_env_var COMPOSE_PROJECT_NAME "$back_dir/.env")"
            print_info "Arrêt de la stack ${project:-?} (conteneurs, volumes et images construites)..."
            # Every optional profile is listed so their containers go too.
            (cd "$back_dir" && docker compose --profile tools --profile antivirus --profile antivirus-clamd \
                down --remove-orphans --volumes --rmi local) \
                || print_warning "docker compose down a échoué : vérifiez 'docker ps'"
        fi
        remove_worktree "$MAIN_ROOT" "$back_dir" back
    fi

    if [ -d "$FRONT_MAIN/.git" ]; then
        front_dir="$(worktree_path_for "$FRONT_MAIN" "$branch")"
        if [ -n "$front_dir" ] && [ "$front_dir" != "$FRONT_MAIN" ]; then
            remove_worktree "$FRONT_MAIN" "$front_dir" front
        fi
        git -C "$FRONT_MAIN" worktree prune
    fi
    git -C "$MAIN_ROOT" worktree prune

    if [ "$delete_branch" = true ]; then
        git -C "$MAIN_ROOT" branch -D "$branch" 2>/dev/null && print_success "Branche back supprimée : $branch"
        [ -d "$FRONT_MAIN/.git" ] && git -C "$FRONT_MAIN" branch -D "$branch" 2>/dev/null && print_success "Branche front supprimée : $branch"
    fi
    return 0
}

cmd_list() {
    local path branch api front
    print_header "🌳 Worktrees ipper-back"
    git -C "$MAIN_ROOT" worktree list --porcelain | awk '
        /^worktree / { path = substr($0, 10) }
        /^branch / { print path "\t" substr($0, 19) }
        /^detached/ { print path "\t(detached)" }' \
        | while IFS="$(printf '\t')" read -r path branch; do
            api="$(get_env_var API_PORT "$path/.env")"
            front="$(get_env_var FRONT_PORT "$path/.env")"
            printf '  %-60s %-40s api:%-5s front:%s\n' "$path" "$branch" "${api:-8000}" "${front:-4200}"
        done
    if [ -d "$FRONT_MAIN/.git" ]; then
        echo ""
        print_header "🌳 Worktrees ipper-front"
        git -C "$FRONT_MAIN" worktree list
    fi
}

main() {
    local command="${1:-}"
    shift || true
    case "$command" in
        add) cmd_add "$@" ;;
        env) cmd_env "$@" ;;
        remove) cmd_remove "$@" ;;
        list) cmd_list ;;
        -h | --help | "") usage; exit 0 ;;
        *) print_error "Commande inconnue : $command"; usage; exit 1 ;;
    esac
}

main "$@"
