#!/usr/bin/env bash
# ===================================================================
# IPPER - Shared helpers for the onboarding and tooling scripts
# ===================================================================
# Sourced by scripts/*.sh, never executed directly. Must stay compatible
# with bash 3.2 (macOS default): no associative arrays, no mapfile, no
# ${var,,}. User-facing messages are in French, like the rest of the
# scripts; comments are in English.
#
# Environment:
#   NON_INTERACTIVE=1   answer every question with its default and never
#                       wait for Enter (used by make worktree and by CI)
#   NO_COLOR=1          disable ANSI colours
#   CONFIG_FILE         path of the .ipper-init-config state file

# Guard against double sourcing (the libs source each other).
if [ -n "${IPPER_COMMON_SH_LOADED:-}" ]; then
    return 0
fi
IPPER_COMMON_SH_LOADED=1

# -------------------------------------------------------------------
# Output
# -------------------------------------------------------------------
if [ -n "${NO_COLOR:-}" ] || [ ! -t 1 ]; then
    RED='' GREEN='' YELLOW='' BLUE='' CYAN='' BOLD='' NC=''
else
    RED='\033[0;31m'
    GREEN='\033[0;32m'
    YELLOW='\033[1;33m'
    BLUE='\033[0;34m'
    CYAN='\033[0;36m'
    BOLD='\033[1m'
    NC='\033[0m'
fi

print_info() { echo -e "${BLUE}ℹ️  $1${NC}"; }
print_success() { echo -e "${GREEN}✅ $1${NC}"; }
print_warning() { echo -e "${YELLOW}⚠️  $1${NC}"; }
print_error() { echo -e "${RED}❌ $1${NC}" >&2; }
print_header() { echo -e "${CYAN}${BOLD}$1${NC}"; }
print_step() { echo -e "${CYAN}${BOLD}▶ $1${NC}"; }

# -------------------------------------------------------------------
# Interactivity
# -------------------------------------------------------------------

# True when questions can be asked: NON_INTERACTIVE unset and stdin is a tty.
is_interactive() {
    [ -z "${NON_INTERACTIVE:-}" ] && [ -t 0 ]
}

# ask_yes_no <prompt> [default_yes=true]
# Returns 0 for yes, 1 for no. Enter picks the default; in non-interactive
# mode the default is returned without prompting.
ask_yes_no() {
    local prompt="$1"
    local default_yes="${2:-true}"

    if ! is_interactive; then
        [ "$default_yes" = true ]
        return
    fi

    if [ "$default_yes" = true ]; then
        read -p "$prompt (Y/n) " -n 1 -r
    else
        read -p "$prompt (y/N) " -n 1 -r
    fi
    echo

    if [ -z "$REPLY" ]; then
        [ "$default_yes" = true ]
        return
    fi
    [[ $REPLY =~ ^[Yy]$ ]]
}

# pause_for_enter [message]
pause_for_enter() {
    if is_interactive; then
        read -r -p "${1:-Appuyez sur Entrée pour continuer...}"
        echo ""
    fi
}

# ask_value <prompt> <variable-name> [default]
# Reads a non-empty value into the named variable (default accepted on Enter).
ask_value() {
    local prompt="$1" var_name="$2" default="${3:-}" value=""

    if ! is_interactive; then
        if [ -z "$default" ]; then
            print_error "$prompt : valeur requise en mode non interactif"
            return 1
        fi
        eval "$var_name=\"\$default\""
        return 0
    fi

    while true; do
        if [ -n "$default" ]; then
            read -r -p "$prompt [$default]: " value
            value="${value:-$default}"
        else
            read -r -p "$prompt: " value
        fi
        if [ -n "$value" ]; then
            eval "$var_name=\"\$value\""
            return 0
        fi
        print_error "$prompt ne peut pas être vide"
    done
}

# ask_secret <prompt> <variable-name>
# Same as ask_value but hides the input.
ask_secret() {
    local prompt="$1" var_name="$2" value=""

    if ! is_interactive; then
        print_error "$prompt : valeur requise en mode non interactif"
        return 1
    fi

    while true; do
        echo -n "$prompt (caché): "
        read -r -s value
        echo
        if [ -n "$value" ]; then
            eval "$var_name=\"\$value\""
            return 0
        fi
        print_error "$prompt ne peut pas être vide"
    done
}

# -------------------------------------------------------------------
# Persistent state (.ipper-init-config)
# -------------------------------------------------------------------
# Non-secret values only: git identity, user info, ProConnect ID. Secrets
# never land in this file.
CONFIG_FILE="${CONFIG_FILE:-$(pwd)/.ipper-init-config}"

init_config_file() {
    if [ -f "$CONFIG_FILE" ]; then
        print_info "Fichier de configuration existant : $CONFIG_FILE"
        return 0
    fi
    {
        echo "# IPPER Init Configuration - $(date)"
        echo "# Non-secret values reused when the init script is run again"
        echo ""
    } > "$CONFIG_FILE" || {
        print_error "Impossible de créer $CONFIG_FILE"
        return 1
    }
    print_success "Fichier de configuration créé : $CONFIG_FILE"
}

# save_config <key> <value>
save_config() {
    [ -f "$CONFIG_FILE" ] || touch "$CONFIG_FILE"
    set_env_var "$1" "$2" "$CONFIG_FILE"
}

# get_config <key>  -> prints the value, empty when absent
get_config() {
    [ -f "$CONFIG_FILE" ] && get_env_var "$1" "$CONFIG_FILE"
    return 0
}

has_config() {
    [ -n "$(get_config "$1")" ]
}

# -------------------------------------------------------------------
# KEY=VALUE files (.env, .ipper-init-config)
# -------------------------------------------------------------------

# set_env_var <key> <value> <file>
# Replaces the first "KEY=..." line or appends one. The value goes through
# awk's ENVIRON, so no regex escaping is needed whatever it contains.
set_env_var() {
    local key="$1" value="$2" file="$3"
    [ -f "$file" ] || touch "$file"
    IPPER_ENV_KEY="$key" IPPER_ENV_VALUE="$value" awk '
        BEGIN { k = ENVIRON["IPPER_ENV_KEY"]; v = ENVIRON["IPPER_ENV_VALUE"]; done = 0 }
        !done && index($0, k "=") == 1 { print k "=" v; done = 1; next }
        { print }
        END { if (!done) print k "=" v }
    ' "$file" > "$file.tmp" && mv "$file.tmp" "$file"
}

# get_env_var <key> <file>  -> prints the raw value (inline comments kept)
get_env_var() {
    # Always succeeds: callers assign the result under set -e.
    { grep "^$1=" "$2" 2>/dev/null || true; } | head -n1 | cut -d= -f2-
}

# -------------------------------------------------------------------
# Git repository helpers
# -------------------------------------------------------------------

# repo_root: root of the current checkout (works inside a linked worktree).
repo_root() {
    git rev-parse --show-toplevel 2>/dev/null || pwd
}

# main_repo_root: root of the MAIN checkout, even when called from a linked
# worktree. --git-common-dir is the main repository's .git whatever worktree
# we run from, so its parent is the main checkout.
main_repo_root() {
    local common
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || {
        pwd
        return 0
    }
    case "$common" in
        */.git) dirname "$common" ;;
        *) repo_root ;;
    esac
}

# is_linked_worktree: true when the current checkout is not the main one.
is_linked_worktree() {
    [ "$(repo_root)" != "$(main_repo_root)" ]
}

# -------------------------------------------------------------------
# Misc
# -------------------------------------------------------------------

# version_ge <a> <b>: true when dotted version a >= b (e.g. 2.101.0 >= 2.40).
version_ge() {
    local a="$1" b="$2" i ai bi
    local -a pa pb
    IFS=. read -r -a pa <<< "$a"
    IFS=. read -r -a pb <<< "$b"
    for i in 0 1 2 3; do
        ai="${pa[$i]:-0}"
        bi="${pb[$i]:-0}"
        ai="${ai//[^0-9]/}"
        bi="${bi//[^0-9]/}"
        ai="${ai:-0}"
        bi="${bi:-0}"
        if [ "$ai" -gt "$bi" ]; then return 0; fi
        if [ "$ai" -lt "$bi" ]; then return 1; fi
    done
    return 0
}

# extract_version <text>: first dotted number of a --version output.
extract_version() {
    printf '%s' "$1" | grep -oE '[0-9]+(\.[0-9]+)+' | head -n1
}

# require_cmd <command> [message]
require_cmd() {
    command -v "$1" > /dev/null 2>&1 || {
        print_error "${2:-Commande requise introuvable : $1}"
        return 1
    }
}
