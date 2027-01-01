#!/usr/bin/env bash
# Installed on getkr.com as /usr/local/sbin/getkr-deploy, owned by root.
set -Eeuo pipefail
umask 077

repository=henryxu1008/fd-paper-trading
state=/var/lib/getkr-deploy
production=/opt/fd-getkr-trial
project=fd-getkr-61bf876ad343-1798681018
services=(api worker observer quote-feed)

if [[ ! ${SSH_ORIGINAL_COMMAND:-} =~ ^deploy\ ([0-9a-f]{40})\ ([0-9]+)$ ]]; then
  echo 'Expected: deploy <commit SHA> <CI run ID>' >&2
  exit 2
fi
sha=${BASH_REMATCH[1]}
ci_run=${BASH_REMATCH[2]}

mkdir -p "$state"
exec 9>"$state/lock"
flock -w 60 9

curl -fsS --max-time 20 "https://api.github.com/repos/$repository/actions/runs/$ci_run" |
  jq -e --arg sha "$sha" --arg repo "$repository" '
    .conclusion == "success" and .event == "push" and .head_branch == "main"
    and .head_sha == $sha and .head_repository.full_name == $repo
    and .path == ".github/workflows/ci.yml"
  ' >/dev/null

git_dir="$state/source.git"
if [[ ! -d "$git_dir" ]]; then
  git init --bare "$git_dir" >/dev/null
fi
remote="https://github.com/$repository.git"
git --git-dir="$git_dir" fetch --no-tags "$remote" +refs/heads/main:refs/heads/main
if [[ $(git --git-dir="$git_dir" rev-parse refs/heads/main) != "$sha" ]]; then
  echo "Skipping $sha because main has moved"
  exit 0
fi

# Changes which need production configuration or schema work require an operator.
infra_base=61bf876ad343
if [[ -s "$state/revision" ]]; then
  read -r infra_base < "$state/revision"
  if [[ ! $infra_base =~ ^[0-9a-f]{40}$ ]]; then
    echo 'The deployed revision marker is invalid.' >&2
    exit 1
  fi
fi
if ! git --git-dir="$git_dir" diff --quiet "$infra_base" "$sha" -- \
  ':(glob)compose.exchange*.yaml' docker/exchange \
  src/fd_paper_trading/paper_exchange/migrations \
  src/fd_paper_trading/paper_exchange/migrate.py; then
  echo 'Compose, container launcher, role or schema changes require a reviewed production rollout.' >&2
  exit 1
fi

work=$(mktemp -d "$state/release.XXXXXX")
switch_started=false
compose=(docker compose -p "$project" --env-file "$production/release.env"
  -f "$production/compose.exchange.yaml"
  -f "$production/compose.exchange.trial.yaml"
  -f "$production/compose.exchange.trial.quotes.yaml"
  -f "$production/compose.getkr.yaml"
  -f "$production/compose.fresh.yaml")

rollout() {
  install -m 0600 "$1" "$state/active.next.yaml"
  mv -f "$state/active.next.yaml" "$state/active.yaml"
  "${compose[@]}" -f "$state/active.yaml" up -d --no-deps --no-build --pull never \
    --wait --wait-timeout 120 "${services[@]}"
}

check_site() {
  local asset=$1
  local attempt
  for attempt in {1..12}; do
    if curl -fsS --max-time 10 https://getkr.com/health |
      jq -e '.status == "ok" and .exchange == true and .quotes == "trial_quotes"' >/dev/null &&
      curl -fsS --max-time 10 "https://getkr.com/?revision=$sha" |
        awk -v asset="$asset" 'index($0, asset) { found = 1 } END { exit !found }' &&
      curl -fsS --max-time 10 -o /dev/null "https://getkr.com$asset"; then
      return 0
    fi
    sleep 5
  done
  return 1
}

asset_from_api() {
  docker exec "$project-api-1" cat /app/web/dist-exchange/index.html |
    sed -nE 's/.*src="(\/assets\/index-[A-Za-z0-9_-]+\.js)".*/\1/p'
}

finish() {
  local result=$?
  trap - EXIT
  if [[ $result != 0 && $switch_started == true ]]; then
    echo 'Release failed. Restoring previous application images.' >&2
    if rollout "$work/previous.yaml" && check_site "$previous_asset"; then
      echo 'Previous release restored and verified.' >&2
    else
      echo 'Rollback failed its health check. Production needs attention.' >&2
    fi
  fi
  rm -rf -- "$work"
  exit "$result"
}
trap finish EXIT

mkdir "$work/source"
git --git-dir="$git_dir" archive "$sha" | tar -xf - -C "$work/source"
image="getkr-exchange:$sha"
docker build --target exchange --label "org.opencontainers.image.revision=$sha" \
  -f "$work/source/Dockerfile.exchange" -t "$image" "$work/source"

read -r latest _ < <(git ls-remote "$remote" refs/heads/main)
if [[ $latest != "$sha" ]]; then
  echo "Skipping $sha because main advanced during the build"
  exit 0
fi

previous_asset=$(asset_from_api)
[[ -n $previous_asset ]]
printf 'services:\n' > "$work/previous.yaml"
printf 'services:\n' > "$work/release.yaml"
for service in "${services[@]}"; do
  previous=$(docker inspect --format '{{.Image}}' "$project-$service-1")
  previous_tag="getkr-rollback:$service-${previous:7:12}"
  docker tag "$previous" "$previous_tag"
  printf '  %s:\n    image: %s\n' "$service" "$previous_tag" >> "$work/previous.yaml"
  printf '  %s:\n    image: %s\n' "$service" "$image" >> "$work/release.yaml"
done

switch_started=true
rollout "$work/release.yaml"
asset=$(asset_from_api)
[[ -n $asset ]]
check_site "$asset"
printf '%s\n' "$sha" > "$state/revision"
echo "Deployed and verified $sha"
