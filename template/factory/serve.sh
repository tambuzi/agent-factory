#!/usr/bin/env bash
# Start this project locally, in the foreground, for the gate's e2e / API / UAC tests.
#
# Used when config.json has integrations.qa_review.mode "full" and host "local". The
# gate runs this script from the main checkout with the job's worktree as the working
# directory, waits until http://127.0.0.1:$PORT/<serve.health> answers, runs
# qa-review against it, then stops this script's whole process group (and runs
# `serve.stop` from config.json if set).
#
# Environment: PORT (listen on it, on 127.0.0.1), FACTORY_HOST, FACTORY_JOB, and
# COMPOSE_PROJECT_NAME (unique per job, for docker compose). checks.sh has run in this
# worktree, but if it skips parts by changed path, install what the app needs here.
#
# Don't daemonize the app itself (no `&` and exit): the gate stops it by stopping this
# process. Backing services (database, cache) may be started detached and shared by
# all jobs; then unset COMPOSE_PROJECT_NAME if the compose file has fixed
# `container_name`s. Use a test database or seed data, never a shared dev or
# production one.
#
# Replace the two lines below with this project's start command, e.g.:
#
#   exec php artisan serve --host=127.0.0.1 --port="$PORT"
#
#   # shared test services, then the branch's app on the built-in server
#   unset COMPOSE_PROJECT_NAME
#   docker compose up -d --wait redis db-test
#   exec php -S "127.0.0.1:$PORT" -t public public/index.php
#
#   exec npm run dev -- --host 127.0.0.1 --port "$PORT" --strictPort
#
#   # docker compose: publish the app on $PORT and set serve.stop to
#   # "docker compose down -v" in config.json
#   APP_PORT="$PORT" exec docker compose up --build
set -euo pipefail

echo "factory/serve.sh has no serve command yet. Add the command that starts this project on \$PORT." >&2
exit 1
