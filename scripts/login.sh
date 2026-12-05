#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf 'Usage: %s POCKET_ID_CLIENT_ID\n' "$0" >&2
    exit 2
fi
client_id=$1

CDPATH='' cd "$(dirname "$0")/.."
if [ ! -r .env ]; then
    printf 'Create .env from .env.example first.\n' >&2
    exit 2
fi
. ./.env
: "${OIDC_ISSUER:?Set OIDC_ISSUER in .env}"
: "${OIDC_AUDIENCE:?Set OIDC_AUDIENCE in .env}"
issuer=${OIDC_ISSUER%/}

request_json() {
    if reply=$(curl -sS --fail-with-body "$@"); then
        printf '%s\n' "$reply"
    else
        printf '%s\n' "$reply" | jq -r '.error_description // .error // empty' >&2
        return 1
    fi
}

device=$(request_json "$issuer/api/oidc/device/authorize" \
    --data-urlencode "client_id=$client_id" \
    --data-urlencode "resource=$OIDC_AUDIENCE" \
    --data-urlencode 'scope=openid lists:read lists:write')

verification_url=$(printf '%s\n' "$device" | jq -er '.verification_uri_complete // .verification_uri')
user_code=$(printf '%s\n' "$device" | jq -er '.user_code')
device_code=$(printf '%s\n' "$device" | jq -er '.device_code')
printf 'Open %s\nIf prompted, enter code %s.\n' "$verification_url" "$user_code"
printf 'Press Enter after approving the sign-in. '
IFS= read -r answer

tokens=$(request_json "$issuer/api/oidc/token" \
    --data-urlencode "client_id=$client_id" \
    --data-urlencode 'grant_type=urn:ietf:params:oauth:grant-type:device_code' \
    --data-urlencode "device_code=$device_code")
access_token=$(printf '%s\n' "$tokens" | jq -er '.access_token')
printf '\nAccess token for Swagger or curl:\n%s\n' "$access_token"
