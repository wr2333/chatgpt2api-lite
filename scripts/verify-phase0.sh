#!/usr/bin/env bash
# Read-only static checks for the standalone Debian deployment.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

fail=0
pass() { printf 'ok    %s\n' "$*"; }
bad() { printf 'FAIL  %s\n' "$*"; fail=$((fail + 1)); }
exists() { if [ -f "$1" ]; then pass "exists: $1"; else bad "missing: $1"; fi; }
has() { if grep -Eqi -- "$1" "$2"; then pass "$3"; else bad "$3"; fi; }
hasnt() { if grep -Eqi -- "$1" "$2"; then bad "$3"; else pass "$3"; fi; }

printf '== Required files ==\n'
files=(
  app/main.py app/standalone.py deploy/standalone/config.example.json RUNBOOK.md
  .github/workflows/build-standalone.yml .github/workflows/ci.yml
  app/templates/base.html app/templates/login.html app/templates/admin_import.html app/static/app.css
  app/migrations/0001_init.sql app/migrations/0002_accounts.sql
  app/migrations/0003_oauth_sessions.sql app/migrations/0004_api_keys.sql
  app/migrations/0005_admin.sql app/migrations/0006_images.sql
  app/migrations/0007_account_operations.sql app/migrations/0008_image_tags.sql
  app/migrations/0009_call_logs.sql app/migrations/0010_image_tasks.sql
  app/migrations/0011_remote_sources.sql app/migrations/0012_remove_account_proxy.sql
)
for f in "${files[@]}"; do exists "$f"; done

printf '\n== Migration chain ==\n'
expected='0001_init.sql
0002_accounts.sql
0003_oauth_sessions.sql
0004_api_keys.sql
0005_admin.sql
0006_images.sql
0007_account_operations.sql
0008_image_tags.sql
0009_call_logs.sql
0010_image_tasks.sql
0011_remote_sources.sql
0012_remove_account_proxy.sql'
actual="$(cd app/migrations && printf '%s\n' *.sql | sort)"
if [ "$actual" = "$(printf '%s\n' "$expected" | sort)" ]; then pass 'migrations are exactly 0001-0012'; else bad 'migration chain is not exactly 0001-0012'; fi

printf '\n== Removed Docker deployment ==\n'
for f in Dockerfile .dockerignore compose.yaml .env.example deploy/Caddyfile deploy/docker-compose.yml scripts/entrypoint.sh scripts/ops.sh; do
  if [ -e "$f" ]; then bad "Docker deployment file still exists: $f"; else pass "removed: $f"; fi
done

printf '\n== Route whitelists ==\n'
ADMIN_EXPECTED_ROUTES=(
    'get /'
    'get /admin/login'
    'post /admin/login'
    'post /admin/logout'
    'get /admin/password'
    'post /admin/password'
    'get /admin/settings'
    'post /admin/settings/api-keys'
    'post /admin/settings/api-keys/{key_id}/revoke'
    'post /admin/settings/runtime'
    'get /admin/accounts'
    'get /admin/accounts/import'
    'post /admin/accounts/import'
    'post /admin/accounts/import/confirm'
    'post /admin/accounts/import/cancel'
    'post /admin/accounts/{account_id}/enable'
    'post /admin/accounts/{account_id}/disable'
    'post /admin/accounts/{account_id}/refresh'
    'get /admin/accounts/{account_id}/credentials'
    'post /admin/accounts/{account_id}/credentials'
    'post /admin/accounts/batch-enable'
    'post /admin/accounts/batch-disable'
    'post /admin/accounts/refresh'
    'get /admin/accounts/refresh/progress'
    'post /admin/accounts/export'
    'post /admin/accounts/{account_id}/delete'
    'get /admin/images'
    'get /admin/images/{image_id}/content'
    'post /admin/images/{image_id}/download'
    'post /admin/images/{image_id}/delete'
    'post /admin/images/batch-delete'
    'get /admin/images/{image_id}/thumbnail'
    'post /admin/images/zip'
    'post /admin/images/compress'
    'get /admin/logs'
    'post /admin/accounts/password-login'
    'post /admin/accounts/{account_id}/password-login'
    'post /admin/accounts/import/remote'
    'get /admin/accounts/import/browser'
    'post /admin/accounts/import/browser'
    'post /admin/accounts/import/oauth/start'
    'post /admin/accounts/import/oauth/finish'
    'get /admin/sources'
    'post /admin/sources'
    'post /admin/sources/{source_id}/delete'
    'post /admin/sources/{source_id}/fetch'
    'post /admin/sources/{source_id}/import'
    'get /admin/sources/progress'
)
API_EXPECTED_ROUTES=(
    'get /v1/models'
    'post /v1/images/generations'
    'post /v1/images/edits'
)
MEDIA_EXPECTED_ROUTES=(
    'get /media/images/{image_id}'
)

check_router() {
    file=$1
    name=$2
    shift 2
    expected=("$@")
    decorators="$(grep -E '@router\.[a-z]+\(' "$file")"
    normalized="$(printf '%s\n' "$decorators" | sed -nE 's/^@router\.(get|post)\("([^"]*)"\)$/\1 \2/p')"
    expected_sorted="$(printf '%s\n' "${expected[@]}" | sort)"
    actual_sorted="$(printf '%s\n' "$normalized" | grep . | sort)"
    if [ "$(printf '%s\n' "$decorators" | grep -c .)" -eq "${#expected[@]}" ] \
        && [ "$actual_sorted" = "$expected_sorted" ]; then
        pass "$name router matches ${#expected[@]} route whitelist"
    else
        bad "$name router routes differ from ${#expected[@]} whitelist"
    fi
}

check_router app/admin/routes.py admin "${ADMIN_EXPECTED_ROUTES[@]}"
check_router app/api/routes.py api "${API_EXPECTED_ROUTES[@]}"
check_router app/media/routes.py media "${MEDIA_EXPECTED_ROUTES[@]}"

hasnt 'admin_image_delete\.html|admin_image_batch_delete\.html' scripts/verify-phase0.sh 'phase0 verifier does not require removed image confirmation templates'

printf '\n== Workflows ==\n'
workflow_count="$(ls -1 .github/workflows/*.yml .github/workflows/*.yaml 2>/dev/null | grep -c .)"
if [ "$workflow_count" = 2 ]; then pass 'exactly two workflows'; else bad "expected two workflows, found $workflow_count"; fi
build=.github/workflows/build-standalone.yml
for term in 'ubuntu-22\.04' 'pyinstaller' '\-\-add-data' '\-\-check' 'upload-artifact'; do has "$term" "$build" "build workflow contains $term"; done
hasnt 'docker|ghcr|login|docker/build-push|push: true' "$build" 'standalone workflow has no Docker/GHCR/login/push references'
ci=.github/workflows/ci.yml
has 'verify' "$ci" 'ci workflow runs verify'
hasnt 'build:|docker|ghcr|publish|upload-artifact' "$ci" 'ci workflow only verifies'

printf '\n== Runbook and standalone constraints ==\n'
for term in artifact screen config\.json data 更新 卸载; do has "$term" RUNBOOK.md "RUNBOOK contains $term"; done
hasnt 'accountFile' RUNBOOK.md 'RUNBOOK does not reference accountFile'
has '^accountFile/$' .gitignore '.gitignore ignores accountFile'

if [ "$fail" -eq 0 ]; then printf '\nPHASE0-STATIC-CHECKS: PASS\n'; exit 0; fi
printf '\nPHASE0-STATIC-CHECKS: FAIL (%s checks)\n' "$fail"
exit 1
