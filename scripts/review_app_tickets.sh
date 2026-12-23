#!/usr/bin/env bash
# Print the Jira tickets (IS-<n>) a review app side refers to, one per line,
# in the order found and without duplicates.
#
# Usage: review_app_tickets.sh <branch-name> [<text>...]
#
# The branch name carries a ticket spelled out ("feat/is-1904-x") or hidden
# behind the author's initials ("feature-gba-1815-x", "feat-sbr-1232-is-1032-x"
# carries two). The extra texts (a pull request title and body) only count
# explicit "IS-<n>" mentions, so a number in a sentence is never a ticket.
#
# When the texts mention at least one ticket they win over the branch name:
# the branch is shared by ipper-back and ipper-front, the pull request of a
# side is what says which ticket that side is about.
set -euo pipefail

branch="${1:?usage: review_app_tickets.sh <branch-name> [<text>...]}"
shift

explicit() {
    # IS-1234, is_1234, browse/IS-1234: the project key followed by a number.
    tr '[:upper:]' '[:lower:]' <<< "$1" | grep -oE '(^|[^a-z0-9])is[-_]?[0-9]{3,5}([^0-9]|$)' | grep -oE '[0-9]+' || true
}

from_texts=""
for text in "$@"; do
    from_texts="${from_texts}$(explicit "${text}")
"
done

if [ -n "$(tr -d '[:space:]' <<< "${from_texts}")" ]; then
    numbers="${from_texts}"
else
    lower="$(tr '[:upper:]' '[:lower:]' <<< "${branch}")"
    numbers="$(explicit "${lower}")
$(grep -oE '(^|[-_/])[a-z]{2,4}[-_][0-9]{3,5}([-_]|$)' <<< "${lower}" | grep -oE '[0-9]+' || true)"
fi

printf '%s\n' "${numbers}" | awk 'NF && !seen[$0]++ { print "IS-" $0 }'
