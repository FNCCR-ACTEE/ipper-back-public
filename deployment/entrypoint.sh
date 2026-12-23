#!/usr/bin/env bash

set -eu

# The age private key normally arrives as SOPS_AGE_KEY. Images redeployed
# from a .env written before that rename still receive it as SECRET_KEY.
export SOPS_AGE_KEY="${SOPS_AGE_KEY:-${SECRET_KEY}}"

# Decrypt the environment-specific secrets, then exec whatever command was
# passed as CMD (gunicorn by default, alembic for migrations, etc.).
exec sops exec-env --same-process "env/${ENVIRONMENT}.env.enc.yaml" "$*"
