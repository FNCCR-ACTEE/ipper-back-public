#!/usr/bin/env bash
# ===================================================================
# IPPER - .env builder
# ===================================================================
# Builds a .env file from a base template, imports every key of the shared
# local secrets file deployment/env/local.env.enc.yaml decrypted with the FNCCR
# age key (Brevo key with every recipient overridden to dev@ipper.fr, feature
# flags, partner API credentials...), generates SECRET_KEY and resolves
# FRONT_DIR. Without the key the .env keeps the template values: login goes
# through the compose Keycloak (OIDC block of .env.example), the shared
# secrets stay empty. Used interactively by `make setup-env` and
# non-interactively by `make worktree` / `make worktree-env`.
#
# Usage:
#   scripts/setup-env.sh [options]
#     --non-interactive       never prompt
#     --base FILE             template to copy (default: .env.example)
#     --output FILE           file to write (default: .env)
#     --force                 overwrite --output without asking
#     --set KEY=VALUE         force a value (repeatable, applied last)
#     --port-offset N         shift the published ports by N (worktrees)
#     --no-sops               skip the SOPS decryption (template and --set only)
#
# Exit codes: 0 ok, 1 usage or I/O error.

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=scripts/lib/platform.sh
. "$SCRIPT_DIR/lib/platform.sh"
# shellcheck source=scripts/lib/sops.sh
. "$SCRIPT_DIR/lib/sops.sh"

# Every key of the local SOPS file is imported into the .env, so a secret or a
# flag added to that file reaches a fresh .env without touching this script.
# The only exceptions are the values this script computes itself (ports,
# SECRET_KEY, FRONT_DIR...): a stray copy in the SOPS file must never override
# them. Without SOPS every key simply keeps the template default.
LOCAL_SOPS_SKIPPED_KEYS="SECRET_KEY FRONT_DIR FRONT_URL COMPOSE_PROJECT_NAME DATABASE_HOST_PORT API_PORT FRONT_PORT PGADMIN_PORT IDP_PORT S3_PORT S3_CONSOLE_PORT AV_SCANNER_PORT"

# Base ports of the default stack; a port offset is added to each of them.
BASE_DATABASE_HOST_PORT=5432
BASE_API_PORT=8000
BASE_FRONT_PORT=4200
BASE_PGADMIN_PORT=5050
BASE_IDP_PORT=8180
# Ports offsets move in steps of 10: 9000, 9001 and 9005 never meet each other.
BASE_S3_PORT=9000
BASE_S3_CONSOLE_PORT=9001
BASE_AV_SCANNER_PORT=9005

template_file=".env.example"
base_file="$template_file"
output_file=".env"
force=false
use_sops=true
port_offset=""
overrides=()

usage() {
    sed -n '/^# Usage:/,/^# Exit codes/p' "$0" | sed 's/^# \{0,1\}//'
}

parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --non-interactive) NON_INTERACTIVE=1 ;;
            --base) base_file="$2"; shift ;;
            --output) output_file="$2"; shift ;;
            --force) force=true ;;
            --set) overrides+=("$2"); shift ;;
            --port-offset) port_offset="$2"; shift ;;
            --no-sops) use_sops=false ;;
            -h | --help) usage; exit 0 ;;
            *) print_error "Option inconnue : $1"; usage; exit 1 ;;
        esac
        shift
    done
    export NON_INTERACTIVE
}

# override_value <KEY>: prints the value given with --set KEY=..., if any.
override_value() {
    local item
    for item in ${overrides[@]+"${overrides[@]}"}; do
        case "$item" in
            "$1="*) printf '%s' "${item#*=}"; return 0 ;;
        esac
    done
    return 1
}

# copy_base: creates the output file from the template.
copy_base() {
    if [ ! -f "$base_file" ]; then
        print_error "Template introuvable : $base_file"
        return 1
    fi
    if [ -f "$output_file" ] && [ "$force" != true ]; then
        print_warning "$output_file existe déjà"
        if ! ask_yes_no "Voulez-vous le reconfigurer ?" false; then
            print_error "Abandon : $output_file conservé (utilisez --force pour l'écraser)"
            return 1
        fi
    fi
    cp "$base_file" "$output_file"
    print_success "Template copié : $base_file -> $output_file"
}

# fill_missing_template_keys: when the base is an existing .env (make worktree
# copies the main one), append the keys of .env.example it does not have yet,
# with the template line as is. A key added to the template after the main .env
# was built (S3_*, AV_SCANNER_*...) thus reaches every new stack. Keys already
# in the file are never touched; SOPS and --set still come after.
fill_missing_template_keys() {
    local line key added=""
    [ "$base_file" != "$template_file" ] && [ -f "$template_file" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            [A-Z]*=*) key="${line%%=*}" ;;
            *) continue ;;
        esac
        if ! grep -q "^${key}=" "$output_file"; then
            [ -n "$added" ] || printf '\n# Clés ajoutées depuis %s (absentes de %s)\n' \
                "$template_file" "$base_file" >> "$output_file"
            printf '%s\n' "$line" >> "$output_file"
            added="$added $key"
        fi
    done < "$template_file"
    if [ -n "$added" ]; then
        print_success "Clés ajoutées depuis $template_file :$added"
    fi
}

# fill_local_secrets: SOPS when the age key is there; --set has the last word.
fill_local_secrets() {
    local key value local_env line imported="" skipped=""

    if [ "$use_sops" = true ]; then
        if local_env="$(sops_local_env_file)" && sops_available; then
            print_info "Déchiffrement des secrets locaux depuis $local_env"
            while IFS= read -r line; do
                key="${line%%=*}"
                value="${line#*=}"
                case "$key" in
                    '' | '#'* | sops*) continue ;;
                esac
                case " $LOCAL_SOPS_SKIPPED_KEYS " in
                    *" $key "*) skipped="$skipped $key"; continue ;;
                esac
                set_env_var "$key" "$value" "$output_file"
                imported="$imported $key"
            done < <(sops_decrypt_dotenv "$local_env")
            print_success "Secrets importés depuis SOPS :${imported}"
            if [ -n "$skipped" ]; then
                print_warning "Clés ignorées (calculées par ce script) :${skipped}"
            fi
        elif [ -n "$local_env" ] || sops_local_env_file > /dev/null 2>&1; then
            if ! command -v sops > /dev/null 2>&1; then
                print_warning "sops n'est pas installé : secrets partagés laissés vides (connexion par le Keycloak du compose)"
            else
                print_warning "Clé age introuvable ($SOPS_KEY_FILE_NAME) : secrets partagés laissés vides (connexion par le Keycloak du compose)"
                if is_interactive; then
                    print_sops_key_help
                fi
            fi
        else
            print_warning "$SOPS_LOCAL_ENV_RELATIVE absent du dépôt : secrets partagés laissés vides"
        fi
    fi
}

# resolve_front_dir: `make -s print-front-dir` when a Makefile is around,
# otherwise the sibling of the main checkout.
resolve_front_dir() {
    local from_make
    if [ -f Makefile ] && from_make="$(make -s print-front-dir 2>/dev/null)" && [ -n "$from_make" ]; then
        echo "$from_make"
    else
        echo "$(cd "$(main_repo_root)/.." && pwd)/ipper-front"
    fi
}

apply_port_offset() {
    local n="$1"
    case "$n" in
        '' | *[!0-9]*) print_error "--port-offset attend un entier positif"; return 1 ;;
    esac
    set_env_var DATABASE_HOST_PORT "$((BASE_DATABASE_HOST_PORT + n))" "$output_file"
    set_env_var API_PORT "$((BASE_API_PORT + n))" "$output_file"
    set_env_var FRONT_PORT "$((BASE_FRONT_PORT + n))" "$output_file"
    set_env_var PGADMIN_PORT "$((BASE_PGADMIN_PORT + n))" "$output_file"
    set_env_var IDP_PORT "$((BASE_IDP_PORT + n))" "$output_file"
    set_env_var S3_PORT "$((BASE_S3_PORT + n))" "$output_file"
    set_env_var S3_CONSOLE_PORT "$((BASE_S3_CONSOLE_PORT + n))" "$output_file"
    set_env_var AV_SCANNER_PORT "$((BASE_AV_SCANNER_PORT + n))" "$output_file"
    set_env_var FRONT_URL "http://localhost:$((BASE_FRONT_PORT + n))" "$output_file"
    print_success "Ports décalés de +$n (API $((BASE_API_PORT + n)), front $((BASE_FRONT_PORT + n)), DB $((BASE_DATABASE_HOST_PORT + n)), IdP $((BASE_IDP_PORT + n)))"
}

apply_overrides() {
    local item
    for item in ${overrides[@]+"${overrides[@]}"}; do
        case "$item" in
            *=*) set_env_var "${item%%=*}" "${item#*=}" "$output_file" ;;
            *) print_error "--set attend KEY=VALUE, reçu : $item"; return 1 ;;
        esac
    done
}

main() {
    parse_args "$@"

    echo ""
    print_header "🔐 IPPER - Configuration du fichier $output_file"
    echo ""

    copy_base
    fill_missing_template_keys
    fill_local_secrets

    set_env_var SECRET_KEY "$(gen_secret)" "$output_file"
    print_success "SECRET_KEY généré"

    if ! override_value FRONT_DIR > /dev/null; then
        set_env_var FRONT_DIR "$(resolve_front_dir)" "$output_file"
    fi

    if [ -n "$port_offset" ]; then
        apply_port_offset "$port_offset"
    fi

    apply_overrides

    echo ""
    print_success "🎉 $output_file prêt"
    print_info "Prochaine étape : make up-build && make setup-db"
    echo ""
}

trap 'echo ""; print_warning "Configuration annulée par l'\''utilisateur"; exit 1' INT

main "$@"
