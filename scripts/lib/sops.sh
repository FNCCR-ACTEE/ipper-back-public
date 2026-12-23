#!/usr/bin/env bash
# ===================================================================
# IPPER - SOPS helpers for the local onboarding
# ===================================================================
# The ProConnect sandbox secrets shared by every developer live in
# deployment/env/local.env.enc.yaml, encrypted for the FNCCR age key. The
# private key (sopskeys.txt) is distributed through UpSignOn and never
# committed.

if [ -n "${IPPER_SOPS_SH_LOADED:-}" ]; then
    return 0
fi
IPPER_SOPS_SH_LOADED=1

IPPER_SOPS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$IPPER_SOPS_LIB_DIR/common.sh"

SOPS_LOCAL_ENV_RELATIVE="deployment/env/local.env.enc.yaml"
SOPS_KEY_FILE_NAME="sopskeys.txt"
UPSIGNON_DOWNLOAD_URL="https://upsignon.eu/fr/downloads"
UPSIGNON_VAULT_URL="https://pro.upsignon.eu/7590b24b-488e-474b-815b-eea8a30d2590"

# print_sops_key_help: the one place that tells a developer where the age key
# comes from and where to put it. Printed by the onboarding, by setup-env when
# the key is missing, by the decrypt error and by make doctor.
print_sops_key_help() {
    local repo
    repo="$(main_repo_root)"
    echo ""
    print_header "Clé age partagée FNCCR ($SOPS_KEY_FILE_NAME)"
    echo "Elle déchiffre deployment/env/*.env.enc.yaml, dont les secrets du poste de dev"
    echo "(clé Brevo, identifiants partenaires...). Sans elle, setup-env les laisse vides et la"
    echo "connexion locale passe par le Keycloak du compose."
    echo ""
    echo "  Où la récupérer"
    echo "    1. Installez l'application UpSignOn : $UPSIGNON_DOWNLOAD_URL"
    echo "    2. Demandez l'accès au coffre IPPER à votre responsable technique, puis ouvrez-le :"
    echo "       $UPSIGNON_VAULT_URL"
    echo "    3. Cherchez l'entrée « $SOPS_KEY_FILE_NAME » (clé age FNCCR) et copiez son contenu"
    echo "       tel quel : des lignes « # created: … », « # public key: age1… » et"
    echo "       « AGE-SECRET-KEY-1… » (plusieurs clés possibles, gardez tout)."
    echo ""
    echo "  Où la mettre (au choix, le fichier est git-ignoré)"
    echo "    A. $repo/$SOPS_KEY_FILE_NAME"
    echo "       -> valable pour ce dépôt et ses worktrees (make worktree)"
    echo "    B. ${XDG_CONFIG_HOME:-$HOME/.config}/sops/age/keys.txt"
    echo "       -> valable pour tous vos clones (emplacement par défaut de sops)"
    echo ""
    echo "  Vérifier : make doctor  (ligne « Clé age »)"
    echo ""
}

# report_age_key: one status line for make doctor (never fails the check).
report_age_key() {
    local key_file
    if key_file="$(find_age_key_file)"; then
        print_success "Clé age : $key_file"
    else
        print_warning "Clé age : absente ($SOPS_KEY_FILE_NAME) -> secrets partagés vides (connexion par le Keycloak du compose)"
        print_sops_key_help
    fi
}

# sops_local_env_file: absolute path of the local SOPS file (main checkout
# first so a linked worktree without the file still works).
sops_local_env_file() {
    local candidate
    for candidate in "$(repo_root)/$SOPS_LOCAL_ENV_RELATIVE" "$(main_repo_root)/$SOPS_LOCAL_ENV_RELATIVE"; do
        if [ -f "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# find_age_key_file: first existing age key file among the known locations.
# Order: SOPS_AGE_KEY_FILE, ./sopskeys.txt, <main checkout>/sopskeys.txt,
# the sops default (~/.config/sops/age/keys.txt, works from every worktree).
find_age_key_file() {
    local candidate
    for candidate in \
        "${SOPS_AGE_KEY_FILE:-}" \
        "$(pwd)/$SOPS_KEY_FILE_NAME" \
        "$(repo_root)/$SOPS_KEY_FILE_NAME" \
        "$(main_repo_root)/$SOPS_KEY_FILE_NAME" \
        "${XDG_CONFIG_HOME:-$HOME/.config}/sops/age/keys.txt"; do
        if [ -n "$candidate" ] && [ -f "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# sops_available: sops installed AND an age key file found.
sops_available() {
    command -v sops > /dev/null 2>&1 && find_age_key_file > /dev/null
}

# sops_decrypt_dotenv <encrypted-yaml>: prints KEY=VALUE lines.
sops_decrypt_dotenv() {
    local key_file
    key_file="$(find_age_key_file)" || {
        print_error "Aucune clé age trouvée ($SOPS_KEY_FILE_NAME)"
        print_sops_key_help
        return 1
    }
    SOPS_AGE_KEY_FILE="$key_file" sops --decrypt --output-type dotenv "$1"
}
