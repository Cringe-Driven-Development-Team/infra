#!/usr/bin/env bash
# Снос прода при консервации. preview — план на копии стейта, up — выполнить. Повторный запуск безопасен:
# после сноса скрипт сводится к обычному pulumi preview/up, тогда его можно удалить.
# Окружение — bootstrap/env.sh; для up нужен openstack CLI.
set -euo pipefail
cd "$(dirname "$0")"
mode=${1:?preview или up}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

pulumi stack export --stack prod > "$tmp/state.json"
# Удаление берёт protect и forceDestroy из стейта, а не из программы. Без этой правки Pulumi откажется
# удалять бакеты с данными и диск мониторинга.
jq '.deployment.resources |= map(del(.protect)
  | if .type == "aws:s3/bucket:Bucket" then .inputs.forceDestroy = true | .outputs.forceDestroy = true else . end)' \
  "$tmp/state.json" > "$tmp/unprotected.json"

if [[ $mode == preview ]]; then
  mkdir "$tmp/backend"
  export PULUMI_BACKEND_URL="file://$tmp/backend"
  pulumi stack init prod
  pulumi stack import --stack prod --file "$tmp/unprotected.json"
  pulumi preview --stack prod --diff --non-interactive
  exit
fi
[[ $mode == up ]] || { echo "неизвестный режим: $mode" >&2; exit 1; }

project=$(jq -r '.deployment.resources[] | select(.type == "selectel:index/vpcProjectV2:VpcProjectV2") | .id' "$tmp/state.json")
if [[ -n $project ]]; then
  # Runtime-VPS, их диски, порты и образы создавали Go API и сборка образа, в стейте их нет.
  # Пока они есть, сеть и проект не удалятся.
  os() { env -u OS_PROJECT_NAME OS_PROJECT_ID="$project" OS_REGION_NAME=ru-9 openstack "$@"; }
  # <что> <префикс имени> <параметры удаления>
  remove() {
    local kind=$1 prefix=$2 ids
    shift 2
    ids=$(os "$kind" list -f json | jq -r --arg prefix "$prefix" '.[] | select(.Name | startswith($prefix)) | .ID')
    # shellcheck disable=SC2086 # ids — список
    [[ -z $ids ]] || os "$kind" delete "$@" $ids
  }
  # Сначала Go API, иначе он создаст новые VPS для пула
  if [[ $(os server list --name '^pulumi-server-backend$' --status ACTIVE -f value -c ID) ]]; then
    os server stop pulumi-server-backend
    until [[ $(os server show pulumi-server-backend -f value -c status) == SHUTOFF ]]; do sleep 5; done
  fi
  remove server runtime- --wait
  remove volume runtime-
  remove port runtime-
  remove image cellestial-runtime-
fi

pulumi stack import --stack prod --file "$tmp/unprotected.json"
pulumi up --stack prod --diff --yes --non-interactive
