#!/usr/bin/env bash
# The repo's checks. Exit 0 only when the branch is fit to review.
#
# The gate runs this script from the main checkout with the job's worktree as the
# working directory. Keep it fast, deterministic and non-interactive: no watch
# modes, no prompts, nothing that rewrites files (no --fix, no snapshot updates).
#
# qa-review runs after this script (config.json integrations.qa_review), adding
# security rules, impact analysis and, in "full" mode, e2e/API tests against the app
# that factory/serve.sh starts from the worktree. Keep the project's own test, lint,
# typecheck and build commands here.
#
# Replace the two lines below with this project's commands, e.g.:
#
#   composer install --no-interaction --prefer-dist --quiet
#   vendor/bin/phpstan analyse --no-progress
#   vendor/bin/phpunit
#
#   npm ci --prefer-offline
#   npm run lint && npm run typecheck && npm test -- --run && npm run build
set -euo pipefail

echo "factory/checks.sh has no checks yet. Add this repo's test, lint, typecheck and build commands." >&2
exit 1
