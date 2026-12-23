#!/usr/bin/env bash
# Derive the review app slug from a git branch name.
#
# The slug identifies a review app across both repositories (ipper-back and
# ipper-front): the same branch name must always give the same slug, so this
# script is copied verbatim into the front repository. Keep it dependency-free.
#
# Rules:
#   - lowercase, every run of characters outside [a-z0-9] becomes a single "-"
#   - no leading/trailing "-"
#   - at most 40 characters: longer names are cut to 33 and suffixed with a
#     6-hex hash of the full branch name (containers are named
#     ipper-<slug>-worker and hostnames <slug>.review.ipper.fr, which both
#     have to stay well under the 63-character DNS label limit)
#
# Usage: scripts/review_app_slug.sh <branch-name>
set -euo pipefail

branch="${1:?usage: review_app_slug.sh <branch-name>}"
max_length=40

slug="$(printf '%s' "$branch" \
    | tr '[:upper:]' '[:lower:]' \
    | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//')"

if [ "${#slug}" -gt "$max_length" ]; then
    hash="$(printf '%s' "$branch" | sha1sum | cut -c1-6)"
    slug="$(printf '%s' "${slug:0:33}" | sed -E 's/-+$//')-${hash}"
fi

printf '%s\n' "$slug"
