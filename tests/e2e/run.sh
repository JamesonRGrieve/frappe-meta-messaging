#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Runs this app's Frappe-backed tests on a throwaway podman bench: MariaDB, Redis and a bench container (the
# official ERPNext v16 image + Frappe CRM + the CRM heat app + this app) with one site that has them all
# installed. Builds from copies of the working trees taken at the start, removes everything it created on exit,
# and exits non-zero unless tests actually ran and passed.
#
# usage: tests/e2e/run.sh   (HEAT_REPO: where the crm_heat_tracking checkout is; CRM_REF: another Frappe CRM
#                            commit; TEST_APPS: space-separated apps whose tests run)
#
# On a build runner (no /dev/net/tun, images archived in the shared store), set:
#   IMAGE_DIRS     space-separated dirs of image archives to `podman load` first (their *.tar only)
#   ERPNEXT_IMAGE  the loaded base image (the prod-parity one already carries frappe/payments)
#   HOST_PORTS     "<mariadb port> <redis port>": run everything with --network=host on those ports
#   E2E_STORE      the podman root (local disk or tmpfs: rootless podman can't use NFS)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PREFIX="${E2E_PREFIX:-mm-e2e-$$}"
NETWORK="${PREFIX}-net"
DB="${PREFIX}-db"
REDIS="${PREFIX}-redis"
BENCH="${PREFIX}-bench"
SITES="${PREFIX}-sites"
IMAGE="localhost/${PREFIX}:latest"
SITE="mm.test"
STATE="$(mktemp -d)"
# The ERPNext version production runs: the pinned CRM commit needs ERPNext's Frappe CRM API from 16.50.
ERPNEXT_IMAGE="${ERPNEXT_IMAGE:-docker.io/frappe/erpnext:v16.50.0}"
DB_IMAGE="docker.io/library/mariadb:11.8"
REDIS_IMAGE="docker.io/library/redis:7-alpine"
# The commits production runs (tofu-providers opentofu/zephyrex/svc_frappe_apps.tf). CRM must include
# f9a456282b: earlier commits call an ERPNext function ERPNext 16 removed, so the ERPNext integration can't be enabled.
CRM_REF="${CRM_REF:-f9a456282bb9854a44c950a16cf598656859d5c7}"
PAYMENTS_REF="cca07d9f9392e2ea0e521c5975151db9e4b6c321"
HEAT_REPO="${HEAT_REPO:-$ROOT/../frappe-crm-heat-tracking}"
DB_ROOT_PASSWORD="e2e-root"
ADMIN_PASSWORD="e2e-admin"
DB_READY_ATTEMPTS=120
DB_READY_INTERVAL_S=1
APPS=(erpnext payments crm crm_heat_tracking meta_messaging)
# This app's tests, and the heat app's: both hook Communication, so they are proven together.
read -r -a TEST_APPS <<<"${TEST_APPS:-meta_messaging crm_heat_tracking}"

# A podman store of the suite's own, with a run root keyed by its path, so concurrent environments with
# different homes never share (and corrupt) one run root's mount bookkeeping.
STORE="${E2E_STORE:-${XDG_DATA_HOME:-$HOME/.local/share}/frappe-meta-messaging/e2e-podman}"
RUN_ROOT="${XDG_RUNTIME_DIR:-/tmp}/mm-$(printf '%s' "$STORE" | sha256sum | cut -c1-12)"
STORE_ARGS=(--root "$STORE/graph" --runroot "$RUN_ROOT/run" --tmpdir "$RUN_ROOT/tmp")
read -r -a IMAGE_DIRS <<<"${IMAGE_DIRS:-}"
read -r -a HOST_PORTS <<<"${HOST_PORTS:-}"
if [ "${#HOST_PORTS[@]}" -eq 2 ]; then
	NET_ARGS=(--network=host)
	DB_HOST=127.0.0.1 DB_PORT="${HOST_PORTS[0]}" REDIS_URL="redis://127.0.0.1:${HOST_PORTS[1]}"
	DB_ARGS=(--port="$DB_PORT" --bind-address=127.0.0.1)
	REDIS_ARGS=(redis-server --port "${HOST_PORTS[1]}" --bind 127.0.0.1)
	DB_ALIAS=() REDIS_ALIAS=()
elif [ "${#HOST_PORTS[@]}" -eq 0 ]; then
	NET_ARGS=(--network "$NETWORK")
	DB_HOST=db DB_PORT=3306 REDIS_URL="redis://redis:6379"
	DB_ARGS=()
	REDIS_ARGS=()
	DB_ALIAS=(--network-alias db) REDIS_ALIAS=(--network-alias redis)
else
	echo "HOST_PORTS takes two ports: mariadb and redis" >&2
	exit 2
fi

podman() {
	command podman "${STORE_ARGS[@]}" "$@"
}

bench() {
	podman exec -i -w /home/frappe/frappe-bench "$BENCH" bench "$@"
}

# Copies a repository's working tree (tracked and untracked files, nothing ignored) into a build context.
copy_tree() {
	local repo="$1" target="$2"
	mkdir -p "$target"
	git -C "$repo" ls-files -z --cached --others --exclude-standard \
		| (cd "$repo" && xargs -0 cp --parents --no-dereference -t "$target" 2>/dev/null || true)
}

down() {
	podman rm -f --volumes "$BENCH" "$REDIS" "$DB" >/dev/null 2>&1 || true
	podman volume rm -f "$SITES" >/dev/null 2>&1 || true
	[ "${#HOST_PORTS[@]}" -eq 2 ] || podman network rm -f "$NETWORK" >/dev/null 2>&1 || true
	podman rmi -f "$IMAGE" >/dev/null 2>&1 || true
	rm -rf "$STATE"
}
trap down EXIT

wait_for_db() {
	for _ in $(seq "$DB_READY_ATTEMPTS"); do
		podman exec "$DB" mariadb-admin ping -h 127.0.0.1 -P "$DB_PORT" --protocol=tcp -uroot -p"$DB_ROOT_PASSWORD" --silent >/dev/null 2>&1 && return 0
		sleep "$DB_READY_INTERVAL_S"
	done
	echo "MariaDB never became ready" >&2
	return 1
}

for dir in "${IMAGE_DIRS[@]}"; do
	echo "== load $dir $(date -u +%T)"
	for tar in "$dir"/*.tar; do podman load --quiet --input "$tar" >/dev/null; done
done

echo "== build $(date -u +%T)"
# The base image's frappe user owns the copied apps (the parity image has no group named frappe).
OWNER="$(podman run --rm --network=none --entrypoint sh "$ERPNEXT_IMAGE" -c 'echo "$(id -u):$(id -g)"')"
copy_tree "$HEAT_REPO" "$STATE/context/crm_heat_tracking"
copy_tree "$ROOT" "$STATE/context/meta_messaging"
podman build --quiet --network=host --tag "$IMAGE" --build-arg OWNER="$OWNER" --build-arg ERPNEXT_IMAGE="$ERPNEXT_IMAGE" --build-arg CRM_REF="$CRM_REF" \
	--build-arg PAYMENTS_REF="$PAYMENTS_REF" \
	--file "$ROOT/tests/e2e/Containerfile" "$STATE/context" >/dev/null

echo "== up $(date -u +%T)"
[ "${#HOST_PORTS[@]}" -eq 2 ] || podman network create "$NETWORK" >/dev/null
podman volume create "$SITES" >/dev/null
podman run -d --name "$DB" "${NET_ARGS[@]}" "${DB_ALIAS[@]}" -e MARIADB_ROOT_PASSWORD="$DB_ROOT_PASSWORD" "$DB_IMAGE" \
	--character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci --skip-character-set-client-handshake \
	"${DB_ARGS[@]}" >/dev/null
podman run -d --name "$REDIS" "${NET_ARGS[@]}" "${REDIS_ALIAS[@]}" "$REDIS_IMAGE" "${REDIS_ARGS[@]}" >/dev/null
podman run -d --name "$BENCH" "${NET_ARGS[@]}" -v "$SITES:/home/frappe/frappe-bench/sites" --entrypoint sleep "$IMAGE" infinity >/dev/null
printf '%s\n' frappe "${APPS[@]}" | podman exec -i "$BENCH" tee /home/frappe/frappe-bench/sites/apps.txt >/dev/null
bench set-config -g db_host "$DB_HOST"
bench set-config -gp db_port "$DB_PORT"
bench set-config -g redis_cache "$REDIS_URL"
bench set-config -g redis_queue "$REDIS_URL"
bench set-config -g redis_socketio "$REDIS_URL"
wait_for_db

echo "== new-site $(date -u +%T)"
install=()
for app in "${APPS[@]}"; do install+=(--install-app "$app"); done
bench new-site "$SITE" --db-root-password "$DB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD" \
	--mariadb-user-host-login-scope=% "${install[@]}" >/dev/null
bench --site "$SITE" set-config allow_tests true

rc=0
for app in "${TEST_APPS[@]}"; do
	echo "== run-tests $app $(date -u +%T)"
	set +e
	bench --site "$SITE" run-tests --app "$app" 2>&1 | tee "$STATE/tests-$app.log"
	app_rc=${PIPESTATUS[0]}
	set -e
	# A run that discovered nothing exits 0 too: it only counts if tests actually ran.
	grep -Eq "^Ran [1-9][0-9]* " "$STATE/tests-$app.log" || { echo "NO_TESTS_RAN $app"; app_rc=3; }
	echo "== $app rc=$app_rc"
	[ "$app_rc" -eq 0 ] || rc=$app_rc
done
echo "== RESULT rc=$rc $(date -u +%T)"
exit "$rc"
