#!/bin/sh
set -eu

: "${SMOKE_LIST_ID:?Set SMOKE_LIST_ID to the ID of an existing Buy Me a Pie test list}"
case "$SMOKE_LIST_ID" in
    *[!A-Za-z0-9_-]*) printf 'Invalid SMOKE_LIST_ID.\n' >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
base_url="http://127.0.0.1:${SMOKE_PORT:-8001}"
items="/lists/$SMOKE_LIST_ID/items"
item_path=
server_pid=

cleanup() {
    if [ -n "$item_path" ]; then
        curl -fsS --max-time 10 -o /dev/null -X DELETE \
            -H "Authorization: Bearer $token" "$base_url$item_path" ||
            printf 'Could not clean up the test item at %s.\n' "$item_path" >&2
    fi
    if [ -n "$server_pid" ]; then
        kill "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

DATABASE_PATH="$tmp/accounts.sqlite3" poetry run uvicorn buymeapie_api.app:create_app \
    --factory --env-file .env --host 127.0.0.1 --port "${SMOKE_PORT:-8001}" \
    > "$tmp/server.log" 2>&1 &
server_pid=$!

# Wait for our own server to bind before sending requests to it.
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if grep -q 'Uvicorn running on' "$tmp/server.log" && kill -0 "$server_pid" 2>/dev/null; then
        break
    fi
    sleep 1
done
if ! grep -q 'Uvicorn running on' "$tmp/server.log" || ! kill -0 "$server_pid" 2>/dev/null; then
    cat "$tmp/server.log" >&2
    exit 1
fi

request() {
    expected=$1 method=$2 path=$3
    shift 3
    status=$(curl -sS --max-time 20 -o "$tmp/response" -w '%{http_code}' \
        -X "$method" -H "Authorization: Bearer ${token:-}" "$@" "$base_url$path")
    printf '%s %s → %s\n' "$method" "$path" "$status"
    if [ "$status" != "$expected" ]; then
        cat "$tmp/response" >&2
        exit 1
    fi
}

json() {
    jq -e "$@" "$tmp/response" >/dev/null
}

request 200 GET /healthz
json '.status == "ok"'
request 401 GET /account
token=$(./scripts/login.sh --token-only)
request 200 GET /account
json '.linked == false'

printf 'Buy Me a Pie username: ' >&2
IFS= read -r username
account=$(poetry run python -c '
import getpass, json, sys
print(json.dumps({"username": sys.argv[1], "pin": getpass.getpass("Buy Me a Pie PIN: ")}))
' "$username")
printf '%s' "$account" | request 200 PUT /account \
    -H 'Content-Type: application/json' --data-binary @-
unset account
json '.linked == true'

request 200 GET /lists
json --arg id "$SMOKE_LIST_ID" 'any(.[]; (.id | tostring) == $id)'
request 200 GET "$items"
json 'type == "array"'

item_name="API smoke test $(date +%s)"
request 201 POST "$items" -H 'Content-Type: application/json' \
    --data "$(jq -nc --arg name "$item_name" '{name:$name, amount:"1"}')"
item_id=$(jq -er '.id | tostring | select(test("^[A-Za-z0-9_-]+$"))' "$tmp/response")
item_path="$items/$item_id"
json --arg name "$item_name" '.name == $name and .amount == "1" and .purchased == false'

request 204 PUT "$item_path" -H 'Content-Type: application/json' \
    --data "$(jq -nc --arg name "$item_name updated" '{name:$name, amount:"2", purchased:true}')"
request 200 GET "$items"
json --arg id "$item_id" --arg name "$item_name updated" \
    'any(.[]; (.id | tostring) == $id and .name == $name and .amount == "2" and .purchased == true)'

request 204 DELETE "$item_path"
item_path=
request 200 GET "$items"
json --arg id "$item_id" 'all(.[]; (.id | tostring) != $id)'

request 204 DELETE /account
request 200 GET /account
json '.linked == false'
request 409 GET /lists
printf 'Live smoke test passed.\n'
