#!/bin/sh
set -eu

: "${OIDC_ISSUER:?Set OIDC_ISSUER in the environment}"
: "${OIDC_AUDIENCE:?Set OIDC_AUDIENCE in the environment}"
: "${POCKET_ID_TEST_CLIENT_ID:?Set POCKET_ID_TEST_CLIENT_ID in the environment}"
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
    --data-urlencode "client_id=$POCKET_ID_TEST_CLIENT_ID" \
    --data-urlencode "resource=$OIDC_AUDIENCE" \
    --data-urlencode 'scope=openid lists:read lists:write')

verification_url=$(printf '%s\n' "$device" | jq -er '.verification_uri_complete // .verification_uri')
user_code=$(printf '%s\n' "$device" | jq -er '.user_code')
device_code=$(printf '%s\n' "$device" | jq -er '.device_code')
printf 'Open %s\nIf prompted, enter code %s.\n' "$verification_url" "$user_code" >&2
printf 'Press Enter after approving the sign-in. ' >&2
IFS= read -r answer

tokens=$(request_json "$issuer/api/oidc/token" \
    --data-urlencode "client_id=$POCKET_ID_TEST_CLIENT_ID" \
    --data-urlencode 'grant_type=urn:ietf:params:oauth:grant-type:device_code' \
    --data-urlencode "device_code=$device_code")
access_token=$(printf '%s\n' "$tokens" | jq -er '.access_token')
if [ "${1:-}" = --token-only ]; then
    printf '%s\n' "$access_token"
else
    printf '\nAccess token for Swagger or curl:\n%s\n' "$access_token"
fi
