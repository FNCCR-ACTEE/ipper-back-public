#!/usr/bin/env bash
# ===================================================================
# IPPER - Platform detection and portable primitives
# ===================================================================
# Sourced by scripts/*.sh. Covers the differences between macOS, Linux and
# Windows/WSL that the onboarding scripts have to live with.

if [ -n "${IPPER_PLATFORM_SH_LOADED:-}" ]; then
    return 0
fi
IPPER_PLATFORM_SH_LOADED=1

# detect_os -> darwin | wsl | linux | unknown
detect_os() {
    case "$(uname -s 2>/dev/null)" in
        Darwin) echo darwin ;;
        Linux)
            if grep -qi microsoft /proc/version 2>/dev/null; then
                echo wsl
            else
                echo linux
            fi
            ;;
        *) echo unknown ;;
    esac
}

# detect_pkg_manager -> brew | apt | dnf | none
detect_pkg_manager() {
    if command -v brew > /dev/null 2>&1; then
        echo brew
    elif command -v apt-get > /dev/null 2>&1; then
        echo apt
    elif command -v dnf > /dev/null 2>&1; then
        echo dnf
    else
        echo none
    fi
}

# detect_arch -> amd64 | arm64 (GitHub release naming)
detect_arch() {
    case "$(uname -m 2>/dev/null)" in
        x86_64 | amd64) echo amd64 ;;
        aarch64 | arm64) echo arm64 ;;
        *) echo amd64 ;;
    esac
}

# sed_inplace <sed-expression> <file>
# BSD sed (macOS) wants an explicit backup suffix after -i, GNU sed does not.
sed_inplace() {
    if [ "$(detect_os)" = darwin ]; then
        sed -i '' "$1" "$2"
    else
        sed -i "$1" "$2"
    fi
}

# gen_secret: 64 hex characters, openssl first (present everywhere Docker is),
# python3 as a fallback.
gen_secret() {
    if command -v openssl > /dev/null 2>&1; then
        openssl rand -hex 32
    elif command -v python3 > /dev/null 2>&1; then
        python3 -c "import secrets; print(secrets.token_hex(32))"
    else
        od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
        echo
    fi
}

# open_url <url>: best effort, never fails.
open_url() {
    case "$(detect_os)" in
        darwin) open "$1" > /dev/null 2>&1 || true ;;
        wsl) cmd.exe /c start "$1" > /dev/null 2>&1 || true ;;
        linux) xdg-open "$1" > /dev/null 2>&1 || true ;;
    esac
}
