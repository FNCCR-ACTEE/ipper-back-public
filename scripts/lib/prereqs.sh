#!/usr/bin/env bash
# ===================================================================
# IPPER - Prerequisite checks with per-platform install guidance
# ===================================================================
# Sourced by scripts/init-project.sh. Each tool has a check command, a
# minimum version, a level and install hints for macOS (brew), Debian/Ubuntu
# (apt, also WSL) and Fedora (dnf). Levels:
#   block  the onboarding cannot continue without it
#   warn   a feature degrades without it (SOPS -> manual secrets, node -> e2e)
#   info   only needed for rare maintenance tasks
# The script never runs sudo itself: apt/dnf commands are printed, and run
# only after the user confirms. brew installs and user-space downloads
# (uv, sops binary) run directly on consent.

if [ -n "${IPPER_PREREQS_SH_LOADED:-}" ]; then
    return 0
fi
IPPER_PREREQS_SH_LOADED=1

IPPER_PREREQS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$IPPER_PREREQS_LIB_DIR/common.sh"
# shellcheck source=scripts/lib/platform.sh
. "$IPPER_PREREQS_LIB_DIR/platform.sh"

# Versions of the binaries downloaded from GitHub releases on Linux/WSL.
# Keep in sync with deployment/Dockerfile.deploy (ARG SOPS_VERSION / AGE_VERSION).
SOPS_VERSION="${SOPS_VERSION:-3.12.2}"
AGE_VERSION="${AGE_VERSION:-1.3.1}"

# Order matters: this is the display order.
PREREQ_TOOLS="docker compose git gh uv openssl sops age node"

tool_min_version() {
    case "$1" in
        docker) echo 24 ;;
        compose) echo 2.20 ;;
        git) echo 2.40 ;;
        gh) echo 2.40 ;;
        uv) echo 0.5 ;;
        sops) echo 3.9 ;;
        age) echo 1.1 ;;
        node) echo 24.15 ;;
        *) echo 0 ;;
    esac
}

tool_level() {
    case "$1" in
        docker | compose | git | gh | uv) echo block ;;
        openssl | sops | node) echo warn ;;
        *) echo info ;;
    esac
}

tool_purpose() {
    case "$1" in
        docker) echo "stack locale (base, API, worker, front)" ;;
        compose) echo "orchestration des conteneurs" ;;
        git) echo "gestion de version" ;;
        gh) echo "GitHub CLI : clone du front, PR, accès GHCR" ;;
        uv) echo "dépendances Python et hooks prek" ;;
        openssl) echo "génération de SECRET_KEY (repli : python3)" ;;
        sops) echo "secrets partagés depuis SOPS (repli : laissés vides)" ;;
        age) echo "génération de clés SOPS (make sops-keygen uniquement)" ;;
        node) echo "tests e2e Playwright (make test-e2e*) hors Docker" ;;
    esac
}

# tool_installed_version <tool>: prints the version, empty when missing.
tool_installed_version() {
    # Every substitution is guarded with || true: a missing tool must not
    # trip set -e in the caller.
    local out=""
    case "$1" in
        docker) out="$(docker --version 2>/dev/null || true)" ;;
        compose) out="$(docker compose version 2>/dev/null || true)" ;;
        git) out="$(git --version 2>/dev/null || true)" ;;
        gh) out="$(gh --version 2>/dev/null | head -n1 || true)" ;;
        uv) out="$(uv --version 2>/dev/null || true)" ;;
        openssl) out="$(openssl version 2>/dev/null || true)" ;;
        sops) out="$(sops --version --disable-version-check 2>/dev/null || sops --version 2>/dev/null | head -n1 || true)" ;;
        age) out="$(age --version 2>/dev/null || true)" ;;
        node) out="$(node --version 2>/dev/null || true)" ;;
    esac
    [ -n "$out" ] && extract_version "$out"
    return 0
}

# install_hint <tool>: prints the install command(s) for this platform.
install_hint() {
    local tool="$1" os pkg
    os="$(detect_os)"
    pkg="$(detect_pkg_manager)"
    case "$tool" in
        docker)
            case "$os" in
                darwin) echo "Docker Desktop : https://docs.docker.com/desktop/install/mac-install/" ;;
                wsl) echo "Docker Desktop pour Windows avec le backend WSL 2 : https://docs.docker.com/desktop/wsl/" ;;
                *) echo "Docker Engine : https://docs.docker.com/engine/install/ (puis : sudo usermod -aG docker \$USER)" ;;
            esac
            ;;
        compose)
            case "$pkg" in
                apt) echo "sudo apt-get install -y docker-compose-plugin" ;;
                dnf) echo "sudo dnf install -y docker-compose-plugin" ;;
                *) echo "Inclus dans Docker Desktop (mettez Docker à jour)" ;;
            esac
            ;;
        git)
            case "$pkg" in
                brew) echo "brew install git" ;;
                apt) echo "sudo apt-get install -y git" ;;
                dnf) echo "sudo dnf install -y git" ;;
                *) echo "https://git-scm.com/downloads" ;;
            esac
            ;;
        gh)
            case "$pkg" in
                brew) echo "brew install gh" ;;
                apt)
                    cat << 'EOF'
sudo mkdir -p -m 755 /etc/apt/keyrings
curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null
sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
sudo apt-get update && sudo apt-get install -y gh
EOF
                    ;;
                dnf) echo "sudo dnf install -y gh" ;;
                *) echo "https://github.com/cli/cli#installation" ;;
            esac
            ;;
        uv) echo "curl -LsSf https://astral.sh/uv/install.sh | sh" ;;
        openssl)
            case "$pkg" in
                brew) echo "brew install openssl" ;;
                apt) echo "sudo apt-get install -y openssl" ;;
                dnf) echo "sudo dnf install -y openssl" ;;
            esac
            ;;
        sops)
            case "$pkg" in
                brew) echo "brew install sops" ;;
                *) echo "curl -fsSL -o ~/.local/bin/sops https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}/sops-v${SOPS_VERSION}.linux.$(detect_arch) && chmod +x ~/.local/bin/sops" ;;
            esac
            ;;
        age)
            case "$pkg" in
                brew) echo "brew install age" ;;
                apt) echo "sudo apt-get install -y age   # Ubuntu 22.04+ / Debian 12+" ;;
                dnf) echo "sudo dnf install -y age" ;;
                *) echo "https://github.com/FiloSottile/age#installation" ;;
            esac
            ;;
        node)
            case "$pkg" in
                brew) echo "brew install node@24" ;;
                *) echo "https://nodejs.org/en/download (Node 24 LTS, via nvm ou NodeSource)" ;;
            esac
            ;;
    esac
}

# try_install <tool>: installs on consent when it can be done without sudo
# (brew, uv installer, sops binary); otherwise prints the command and, for
# plain apt/dnf packages, offers to run it with sudo.
try_install() {
    local tool="$1" pkg hint
    pkg="$(detect_pkg_manager)"
    hint="$(install_hint "$tool")"

    echo ""
    print_info "Installation de $tool :"
    printf '%s\n' "$hint" | sed 's/^/   /'
    echo ""

    case "$tool:$pkg" in
        docker:* | node:*)
            return 1
            ;;
        uv:*)
            ask_yes_no "Lancer l'installation de uv maintenant ?" true || return 1
            curl -LsSf https://astral.sh/uv/install.sh | sh
            # The installer puts uv in ~/.local/bin, not yet on PATH in this shell.
            export PATH="$HOME/.local/bin:$PATH"
            ;;
        *:brew)
            ask_yes_no "Lancer 'brew install' maintenant ?" true || return 1
            brew install "$(printf '%s' "$hint" | awk '{print $3}')"
            ;;
        sops:apt | sops:dnf | sops:none)
            ask_yes_no "Télécharger le binaire sops dans ~/.local/bin maintenant ?" true || return 1
            mkdir -p "$HOME/.local/bin"
            curl -fsSL -o "$HOME/.local/bin/sops" \
                "https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}/sops-v${SOPS_VERSION}.linux.$(detect_arch)"
            chmod +x "$HOME/.local/bin/sops"
            export PATH="$HOME/.local/bin:$PATH"
            ;;
        git:apt | age:apt | openssl:apt | compose:apt | git:dnf | age:dnf | openssl:dnf | compose:dnf | gh:dnf)
            ask_yes_no "Lancer cette commande (sudo) maintenant ?" true || return 1
            bash -c "$hint"
            ;;
        gh:apt)
            ask_yes_no "Lancer ces commandes (sudo) maintenant ?" true || return 1
            bash -c "$hint"
            ;;
        *)
            return 1
            ;;
    esac
    command -v "$([ "$tool" = compose ] && echo docker || echo "$tool")" > /dev/null 2>&1
}

# check_tool <tool>: prints the status line; returns 1 when a blocking tool
# is missing or too old after the install attempt.
check_tool() {
    local tool="$1" level min version
    level="$(tool_level "$tool")"
    min="$(tool_min_version "$tool")"
    version="$(tool_installed_version "$tool")"

    if [ -z "$version" ] && [ "$level" != info ]; then
        if try_install "$tool"; then
            version="$(tool_installed_version "$tool")"
        fi
    fi

    if [ -z "$version" ]; then
        case "$level" in
            block)
                print_error "$tool manquant (requis : $(tool_purpose "$tool"))"
                return 1
                ;;
            warn)
                print_warning "$tool manquant : $(tool_purpose "$tool")"
                printf '%s\n' "$(install_hint "$tool")" | sed 's/^/      /'
                ;;
            info)
                print_info "$tool absent (optionnel : $(tool_purpose "$tool"))"
                ;;
        esac
        return 0
    fi

    if [ "$min" != 0 ] && ! version_ge "$version" "$min"; then
        case "$level" in
            block)
                print_error "$tool $version trop ancien (minimum $min)"
                printf '%s\n' "$(install_hint "$tool")" | sed 's/^/      /'
                return 1
                ;;
            *)
                print_warning "$tool $version plus ancien que le minimum conseillé ($min)"
                ;;
        esac
        return 0
    fi

    print_success "$tool $version"
}

# check_docker_daemon: docker installed but not running is the most common
# first-run failure, worth its own message.
check_docker_daemon() {
    if command -v docker > /dev/null 2>&1 && ! docker info > /dev/null 2>&1; then
        print_error "Docker est installé mais le démon ne répond pas"
        case "$(detect_os)" in
            darwin | wsl) print_info "Démarrez Docker Desktop puis relancez le script" ;;
            *) print_info "sudo systemctl start docker (et vérifiez votre appartenance au groupe docker)" ;;
        esac
        return 1
    fi
}

# check_prerequisites: runs every check; returns 1 when a blocking one failed.
check_prerequisites() {
    local tool failed=0
    print_info "Plateforme détectée : $(detect_os) ($(detect_pkg_manager))"
    echo ""
    for tool in $PREREQ_TOOLS; do
        check_tool "$tool" || failed=1
    done
    echo ""
    check_docker_daemon || failed=1

    if [ "$failed" = 1 ]; then
        echo ""
        print_error "Prérequis manquants : installez-les puis relancez 'make doctor'"
        return 1
    fi
    print_success "Tous les prérequis bloquants sont présents"
}
