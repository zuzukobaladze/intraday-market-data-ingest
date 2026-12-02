#!/usr/bin/env bash
# Checks the laptop before `make up`. Prints one line per problem and exits 1 if any.
# Read-only: it never touches a kubeconfig or a container.
set -u

case $BASH_SOURCE in */*) here=${BASH_SOURCE%/*} ;; *) here=. ;; esac
cluster_dir=$(cd "$here/../terraform/cluster" && pwd)
tf=${TF:-terraform}
state=${CLUSTER_STATE:-$cluster_dir/terraform.tfstate}
problems=0
fail() {
	echo "preflight: $*" >&2
	problems=$((problems + 1))
}

# jq: the smoke and chaos scripts build their one-off Jobs with it.
for tool in docker kind kubectl helm jq "$tf"; do
	command -v "$tool" >/dev/null 2>&1 || fail "missing tool: $tool"
done

if command -v docker >/dev/null 2>&1; then
	mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null)
	case $mem in
	'' | *[!0-9]*) mem= ;;
	esac
	if [ -z "$mem" ]; then
		fail "docker is not running (docker info gave no memory figure)"
	elif [ "$mem" -lt $((7 * 1024 * 1024 * 1024)) ]; then
		fail "Docker has $((mem / 1024 / 1024)) MiB of memory; give it at least 7 GiB"
	fi
fi

if command -v kind >/dev/null 2>&1 && kind get clusters 2>/dev/null | grep -qx ingest &&
	! grep -qs '"type": "kind_cluster"' "$state"; then
	fail "a kind cluster named ingest exists that Terraform state does not know;" \
		"remove it with: kind delete cluster --name ingest --kubeconfig $cluster_dir/kubeconfig"
fi

[ "$problems" -eq 0 ]
