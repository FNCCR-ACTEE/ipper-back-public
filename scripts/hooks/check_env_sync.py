#!/usr/bin/env python3
"""
IPPER Env Sync Checker

Checks that the SOPS env files of the FNCCR environments (review, staging)
define the same keys as deployment/env/develop.env.enc.yaml,
in both directions:

- every key present in a checked env must exist in develop: a variable added on
  a feature branch must be reported to develop before the branch is merged;
- every key present in develop must exist in the checked env, except the ones
  listed in EXPECTED_MISSING for that env. For review, the compose injects the
  per-app values (FRONT_URL, SECRET_KEY) and Sentry is
  deliberately disabled (no SENTRY_DSN); those keys must stay absent,
  otherwise sops exec-env would override the values injected by the compose.

A SOPS file only encrypts the values: the key names stay in clear text, so the
check parses the encrypted YAML directly and needs neither sops nor an age
key. It runs for everyone, locally and in CI.

The local file (deployment/env/local.env.enc.yaml, read by
scripts/setup-env.sh) only carries the ProConnect sandbox secrets shared by
the developers: it is checked one way, every key it defines must exist in
develop, and nothing is required from it.

Out of scope: the ademe-* files (their database variables come from the k8s
chain, so their key set differs by design) and e2e (a reduced CI-only
environment).

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1    Warning mode only (does not block commits)
"""

import os
from pathlib import Path
import sys

import yaml


ENV_DIR = Path("deployment/env")
REFERENCE_ENV = "develop"
CHECKED_ENVS = ("review", "staging")
# Envs holding a subset of develop: only the "no unknown key" rule applies.
SUBSET_ENVS = ("local",)
# Top-level entry holding the SOPS metadata, not an environment variable.
SOPS_METADATA_KEY = "sops"

# Keys of the reference env that must NOT appear in a checked env: they are
# injected at deploy time (per review app) or intentionally left unset.
EXPECTED_MISSING: dict[str, frozenset[str]] = {
    "review": frozenset({"FRONT_URL", "SECRET_KEY", "SENTRY_DSN"}),
}


def env_file(env: str) -> Path:
    """Return the encrypted env file path for an environment name."""
    return ENV_DIR / f"{env}.env.enc.yaml"


def read_keys(env: str) -> set[str]:
    """Return the variable names defined in an encrypted env file."""
    path = env_file(env)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise RuntimeError(str(exc).strip() or f"lecture impossible de {path}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"{path} ne contient pas un mapping YAML")
    return set(data) - {SOPS_METADATA_KEY}


def main() -> int:
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "0") == "1"

    try:
        reference_keys = read_keys(REFERENCE_ENV)
    except (RuntimeError, TypeError) as exc:
        print(f"❌ Impossible de lire {env_file(REFERENCE_ENV)} : {exc}")
        return 0 if warn_only else 1

    errors: list[str] = []
    for env in CHECKED_ENVS:
        if not env_file(env).exists():
            continue
        try:
            keys = read_keys(env)
        except (RuntimeError, TypeError) as exc:
            errors.append(f"Impossible de lire {env_file(env)} : {exc}")
            continue

        expected_missing = EXPECTED_MISSING.get(env, frozenset())

        extra = sorted(keys - reference_keys)
        if extra:
            errors.append(
                f"{env_file(env).name} contient des cles absentes de "
                f"{env_file(REFERENCE_ENV).name} : {', '.join(extra)}"
            )

        missing = sorted(reference_keys - keys - expected_missing)
        if missing:
            errors.append(
                f"{env_file(REFERENCE_ENV).name} contient des cles absentes de "
                f"{env_file(env).name} : {', '.join(missing)}"
            )

        forbidden = sorted(keys & expected_missing)
        if forbidden:
            errors.append(
                f"{env_file(env).name} ne doit pas definir ces cles, injectees "
                f"au deploiement : {', '.join(forbidden)}"
            )

    for env in SUBSET_ENVS:
        if not env_file(env).exists():
            continue
        try:
            keys = read_keys(env)
        except (RuntimeError, TypeError) as exc:
            errors.append(f"Impossible de lire {env_file(env)} : {exc}")
            continue

        extra = sorted(keys - reference_keys)
        if extra:
            errors.append(
                f"{env_file(env).name} contient des cles absentes de "
                f"{env_file(REFERENCE_ENV).name} : {', '.join(extra)}"
            )

    if errors:
        if warn_only:
            print("⚠️  WARNINGS - fichiers env desynchronises:\n")
        else:
            print("❌ Fichiers env desynchronises:\n")

        for error in errors:
            print(f"  {error}")

        print(
            "\n📖 Les fichiers env FNCCR (review, staging) doivent "
            "definir les memes cles que develop (hors FRONT_URL, SECRET_KEY et "
            "SENTRY_DSN pour review, injectees au deploiement ou volontairement "
            "absentes). Reporter la variable dans les fichiers concernes avant "
            "merge : make edit-env-<env>"
        )

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY active - commit autorise malgre les ecarts")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print(
        f"✅ Fichiers env synchronises avec {env_file(REFERENCE_ENV).name} : "
        f"{', '.join(CHECKED_ENVS + SUBSET_ENVS)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
