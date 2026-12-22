# Buy Me a Pie API

A self-hosted FastAPI service for existing Buy Me a Pie lists. Each user signs in
with Pocket ID and manages their own Buy Me a Pie connection through the API.
Requests carry a Pocket ID access token. The service keeps account mappings in
SQLite and encrypts the Buy Me a Pie username and PIN with Fernet.

## Pocket ID setup

Use Pocket ID 2.10 or later with its default RS256 access tokens. See the
[Pocket ID API setup guide](https://pocket-id.org/docs/guides/apis).

| When | Environment variables |
| --- | --- |
| Every API deployment, including local runs and Docker | `OIDC_ISSUER`, `OIDC_AUDIENCE` |
| If the issuer publishes its signing keys at a different URL | `OIDC_JWKS_URL` |
| Enable browser sign-in at `/connect` | `CONNECT_OIDC_CLIENT_ID`, `CONNECT_OIDC_CLIENT_SECRET`, `CONNECT_REDIRECT_URI`, `CONNECT_SESSION_SECRET` |
| Test with a browser token in Swagger | The four `/connect` settings and `CONNECT_SHOW_TEST_TOKEN=true` |
| Run `scripts/login.sh` or the live smoke test | `OIDC_ISSUER`, `OIDC_AUDIENCE`, `POCKET_ID_TEST_CLIENT_ID` in the shell |

### Configure the API

1. In **Administration → APIs → Add API**, create an API named `Buy Me a Pie`.
   Choose a resource identifier such as `https://groceries.example.com` and
   add the permission keys `lists:read` and `lists:write`. The resource
   identifier serves as the audience for access tokens and can be a URL that
   has no website behind it.
2. Copy `.env.example` to `.env` and set these two values for the API server.

   - `OIDC_ISSUER` must match the `issuer` in Pocket ID's
     `/.well-known/openid-configuration` document.
   - `OIDC_AUDIENCE` must match the exact resource identifier from step 1.

   The API checks both values in incoming access tokens. Leave
   `OIDC_JWKS_URL` empty if the signing keys are served at
   `<issuer>/.well-known/jwks.json`. Otherwise, use the `jwks_uri` from the
   discovery document.
3. [Create the encryption key](#create-the-encryption-key), then
   [start with Docker Compose](#docker-compose) or [run locally](#run-locally).

### Authorize a REST client

In **Administration → OIDC Clients**, register the app that will call the API.
Under **Access**, allow its users or groups. Under **API access**, select the
registered API and grant the permissions the app needs as **User-delegated
access**.

For the authorization code flow with PKCE, register the client's callback URL
and request the API identifier as `resource` and the permissions as scopes,
for example `scope=openid lists:read lists:write`. Send the returned access
token as `Authorization: Bearer <access-token>` on API requests. For terminal
testing, follow the [device-flow setup](#test-from-a-terminal).

## Create the encryption key

After setting up `.env`, create a Fernet key once from the repository root.
The private directory protects the key on the host while the file is readable
by the API user inside Docker.

```sh
install -d -m 700 .secrets
(set -C; openssl rand -base64 32 | tr '/+' '_-' > .secrets/credential_key)
chmod 0444 .secrets/credential_key
```

Keep the original key when reusing an existing database.

## Connect an account in your browser

The optional `/connect` page signs you in with OpenID Connect. You can see
your linked Buy Me a Pie username, replace the connection, or disconnect.
When the page is enabled, the home URL redirects to it. **Open Swagger UI**
also opens the API documentation without signing in. The page uses a browser
session after login. REST clients still obtain and refresh their own OAuth
access tokens.

1. In Pocket ID, create a **Confidential** OIDC client for the browser.
   Enable PKCE on its **General** tab. Under **Access**, allow the users
   or groups who may manage their own Buy Me a Pie connection.
2. Register the exact callback URL. For a local server with the default port,
   use `http://127.0.0.1:8000/connect/callback`. For production, use the public
   HTTPS URL, such as `https://groceries.example.com/connect/callback`.
   If serving under a prefix, include it in the URL as shown in
   [Serve under a path prefix](#serve-under-a-path-prefix).
   Keep the same issuer as the REST API so both surfaces find the same
   connection. The browser client only needs the `openid` scope.
3. Add these values to `.env`. Generate the session secret with
   `openssl rand -hex 32`.

   ```dotenv
   CONNECT_OIDC_CLIENT_ID=your-browser-client-id
   CONNECT_OIDC_CLIENT_SECRET=your-browser-client-secret
   CONNECT_REDIRECT_URI=http://127.0.0.1:8000/connect/callback
   CONNECT_SESSION_SECRET=your-generated-session-secret
   ```

4. Restart the service and open [the local connect page](http://127.0.0.1:8000/connect).
   Use the same hostname and port in the page URL and the registered callback.
   If you changed `API_PORT`, update both URLs. Behind a reverse proxy, use the
   production callback and access the page over HTTPS.

If all four settings are empty, the service runs with just the REST API.

### Test the REST API in Swagger

Set `CONNECT_SHOW_TEST_TOKEN=true` in the test environment. In Pocket ID,
grant the browser client **User-delegated access** to the API with both
`lists:read` and `lists:write`. Restart the service, sign out of `/connect`
if you already have a browser session, and sign in again.

After sign-in, select **Open Swagger UI** to open `/docs` in a new tab with
the access token already filled in, or use **Copy token** for other clients.
The token remains available on `/connect` until it expires or you sign out.
To get a new token, sign out and sign in again.

## Run locally

Install Python 3.14 and Poetry 2.5.2. After [configuring the API](#configure-the-api) and creating the encryption key,
run the following from the repository root. If direnv already exports your
settings, skip the three lines that load `.env`.

```sh
poetry env use 3.14
poetry sync
set -a
. ./.env
set +a
poetry run ./scripts/run-local.py
```

The launcher and API read their process environment. Set `API_PORT` there
to choose the local port (default `8000`). For example,
with `API_PORT=16160`, open [the API docs](http://127.0.0.1:16160/docs) or check
`curl -fsS http://127.0.0.1:16160/healthz`. The app creates
`data/accounts.sqlite3` on first startup. The health endpoint works without an
access token. Account and list endpoints require a token from your Pocket ID client.

### Optional: load the environment with direnv

If you use direnv, create a Python 3.14 virtual environment in `.venv`
if you do not already have one. Copy the example and approve it with direnv:

```sh
python3.14 -m venv .venv
cp .envrc.example .envrc
direnv allow
direnv exec . poetry sync
```

The example loads `.env` when it exists and uses `layout python3` with the
existing `.venv`. With the direnv shell hook active, you can then run
`./scripts/run-local.py` and `./scripts/login.sh` directly from the project directory.

### Debug in VS Code

Launch VS Code from the configured shell with `code .`, with the **Python**
and **Python Debugger** extensions installed. Run **Python: Select Interpreter** and choose the
environment reported by `poetry env info --executable`. In **Run and Debug**,
select **Buy Me a Pie API** and press **F5**. The debugger uses the same launcher
and process environment as the terminal. Uvicorn uses Watchfiles to reload
the API when Python files in `buymeapie_api/` change. VS Code debugs the worker
subprocess so breakpoints remain available after reload.
If the exported settings change, fully quit VS Code and reopen it from the
updated shell. Stop any CLI or Docker instance using the configured port before
starting the debugger.

## Docker Compose

After [configuring the API](#configure-the-api) and creating the encryption key
on the Docker host, start the container.

```sh
docker compose up --build -d
```

Set `API_PORT` in `.env` to choose the published port on the Docker host. It
defaults to `8000`. For example, with `API_PORT=16160`, the API is reachable on
`127.0.0.1:16160` on the host. The container still listens on port `8000`.
Run `docker compose up -d` again after changing the port.

Put the API behind HTTPS before sending access tokens or account details, for
example via Tailscale Serve on the Docker host. Use `/healthz` to check
availability and `/docs` to inspect the API. Back up the SQLite volume and
retain the original encryption key separately. Both are needed to restore
account links.

### Serve under a path prefix

For a URL such as `https://example.com/groceries/`, set the public prefix
in `.env`. Use a leading slash and omit the trailing slash. Leave
`UVICORN_ROOT_PATH` empty when serving from the host root.

```dotenv
UVICORN_ROOT_PATH=/groceries
# Set this only if you enable browser sign-in.
CONNECT_REDIRECT_URI=https://example.com/groceries/connect/callback
```

For browser sign-in, register that exact callback URL in Pocket ID. The
callback path must be `UVICORN_ROOT_PATH` followed by `/connect/callback`.
The URL uses the public HTTPS address even if the proxy talks to the
container over HTTP. Apply changes with `docker compose up -d`.

On the existing HTTPS Proxy Host in Nginx Proxy Manager, add this in
**Advanced**. This example assumes NPM and the API share a Docker network
and that `buymeapie-api` is the API's alias on that network.

```nginx
location = /groceries {
    return 308 /groceries/;
}

location /groceries/ {
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_pass http://buymeapie-api:8000/;
}
```

The trailing slash on `proxy_pass` strips `/groceries` on the way to
Uvicorn. Requests to `/groceries/healthz` and `/groceries/docs` should
then reach the API. REST clients use `https://example.com/groceries` as
their base URL. Keep `OIDC_AUDIENCE` set to the API's registered resource.

## API

| Method and path | Permission | Purpose |
| --- | --- | --- |
| `GET /account` | `lists:read` | Check whether the current user has linked a Buy Me a Pie account |
| `PUT /account` | `lists:write` | Verify and save a username and PIN |
| `DELETE /account` | `lists:write` | Unlink the current user's Buy Me a Pie account |
| `GET /lists` | `lists:read` | Fetch lists |
| `POST /lists` | `lists:write` | Create an empty list and return its location |
| `GET /lists/{list_id}` | `lists:read` | Read a list by exact ID |
| `DELETE /lists/{list_id}` | `lists:write` | Delete a list and its items |
| `GET /lists/{list_id}/items` | `lists:read` | Fetch items; optional `view=grouped` includes effective groups and webapp order |
| `POST /lists/{list_id}/items` | `lists:write` | Add an item and return its location |
| `GET /lists/{list_id}/items/{item_id}` | `lists:read` | Read a list item by exact ID |
| `PUT /lists/{list_id}/items/{item_id}` | `lists:write` | Replace the name, amount and purchased status |
| `DELETE /lists/{list_id}/items/{item_id}` | `lists:write` | Delete an item |
| `GET /groups` | `lists:read` | Get group IDs and colors in webapp order |
| `GET /catalog` | `lists:read` | Read the account catalog or filter with `q` |
| `GET /catalog/{name}` | `lists:read` | Read one catalog product by exact name |
| `PUT /catalog/{name}` | `lists:write` | Create or replace catalog metadata |
| `PATCH /catalog/{name}` | `lists:write` | Set a product's account-wide group |
| `DELETE /catalog/{name}` | `lists:write` | Delete a catalog product across the account |

The account request body has `username` and `pin` string fields. The PIN is a
string so leading zeros are preserved. Both `PUT /account` and the connect
page validate credentials through Buy Me a Pie's `/bauth` endpoint before
saving them. Rejected credentials return HTTP 422, an upstream timeout returns
504, and other upstream failures return 502. A failed validation leaves any
existing connection intact. List and item requests use Basic Auth directly
against the Buy Me a Pie API.

### Lists and items

When creating a list, pass `name`. The response includes the new list ID.
Successful list and item creation return HTTP 201, the created resource in
the body, and a `Location` path that includes any configured API prefix.
Follow that path on the same origin with `lists:read` to read the resource.

Single-resource reads match the exact ID returned by the API, preserving
case and leading zeros, including IDs containing periods. The shared buymeapy
ID contract allows 1–128 ASCII letters, digits, underscores, hyphens and
periods, excluding standalone `.` and `..`. The length limit is inherited
from the client; the upstream maximum is unverified. Each lookup uses the
relevant upstream collection once. A missing resource returns HTTP 404.

If a successful upstream create returns an unsupported ID, the API reports
HTTP 502 (`Unexpected Buy Me a Pie response`) without a `Location` header or
an automatic retry. Check the collection before retrying: the upstream
mutation may already have succeeded.

When adding an item, send its `name` and an optional `amount` string. To add
an existing catalog product, use its case-sensitive name in the same add-item
request. List writes continue to trim outer whitespace from item names.
When replacing an item, send its name, amount and `purchased` boolean.

Both item writes accept an optional integer `group_id` from 0 to 28. Omit
it to leave the group field out of the upstream request. Send `0` to clear
the raw group explicitly. JSON `null` returns HTTP 422 before any upstream
request. Item responses include raw `group_id` and `updated_at` when supplied
by Buy Me a Pie. Create returns HTTP 201 and the item. Replace returns HTTP 200
with the updated item if supplied, or HTTP 204 with no body otherwise.

Use `GET /lists/{list_id}/items?view=grouped` when you need the effective
group and webapp ordering. The default `view=plain` (or omitted view) returns
the unchanged raw items; other view values return HTTP 422. Each item retains its raw `group_id` and gains an
`effective_group_id`. The effective group uses the exact-name catalog match,
then the raw group if the product is absent, then zero. Outstanding items
come first, ordered by group and case-insensitive name. Purchased items
follow, most recently updated first, with missing timestamps last. The
grouped view reads the catalog once. Existing list reads and item writes
skip the catalog lookup.

### Catalog and groups

All operations use the current user's linked Buy Me a Pie account.
`GET /catalog` accepts an optional case-insensitive substring query `q`.
Catalog responses contain `name`, `group_id`, `use_count`, `permanent`,
`last_use`, and `updated_at`. Missing upstream timestamps are returned as
`null`. `GET /groups` returns the ordered `{id, color}` entries, where the
color is a hex RGB string or `null` for group zero.

Single-product routes use the exact catalog name as the resource path.
Case and whitespace matter. Percent-encode the complete name once as a
UTF-8 path segment (including slashes). The application captures the
entire path after `/catalog/`, so encoded slashes, spaces, Unicode and literal
percent signs are preserved. For example, with `BASE_URL` and `TOKEN` set:

```sh
name='Tea / Ginger? + 10% #1'
encoded=$(printf '%s' "$name" | jq -sRr @uri)
curl --path-as-is "$BASE_URL/catalog/$encoded" \
  -H "Authorization: Bearer $TOKEN"
```

For Python use `urllib.parse.quote(name, safe="")` and for JavaScript
`encodeURIComponent(name)`; encode the name, not the entire URL. Do not
decode the path again in a caller or intermediary. Empty or whitespace-only
names and the standalone names `.` and `..` are not valid product keys.
The upstream service may impose additional restrictions on product names.

**Reverse proxies:** forward the original encoded request path without
normalization or decoding. With a dedicated Nginx Proxy Manager hostname,
use a proxy target without a replacement URI (e.g.
`proxy_pass http://buymeapie-api:8000;`). The path-prefix example above
uses a URI replacement and may normalize encoded slashes or dot segments;
verify raw-path preservation before using catalog writes through a
path-prefix proxy. A dedicated hostname is recommended for arbitrary names.

`PUT /catalog/{name}` takes `group_id` (0–28), `permanent` (boolean), and
`use_count` (a nonnegative integer). `PATCH /catalog/{name}` takes
`group_id` and preserves the other metadata if the product exists. The
client can create a catalog entry when setting the group of an unknown
name. Both operations return the upstream catalog item. A catalog group
change affects the shared product across the account.

**Deleting a catalog product can remove it from multiple shopping lists.**
Use the list-item delete endpoint to remove only a single list entry.

The Buy Me a Pie client follows the request format documented by the
[existing community implementation](https://github.com/glitchcrab/buy-me-a-pie-mcp).
The upstream API is undocumented and can change.

## Test from a terminal

For device-flow testing, create a **Public client** in Pocket ID, enable
**Allow device code sign-in**, and allow your test account or group under
**Access**. Grant the client **User-delegated access** to the API with
`lists:read` and `lists:write`. This client needs no callback URL.

Set `POCKET_ID_TEST_CLIENT_ID` to that client's ID. Once the API is running,
export it alongside `OIDC_ISSUER` and `OIDC_AUDIENCE`. The script reads its
process environment and requires `curl` and `jq`. If the variables are
already exported, for example through [direnv](#optional-load-the-environment-with-direnv),
run `./scripts/login.sh` directly. To load them from `.env` for just this
command, run from the repository root:

```sh
(
  set -a
  . ./.env
  set +a
  ./scripts/login.sh
)
```

Open the verification link, approve the request in Pocket ID, and press Enter
in the terminal. The script prints the access token. Paste it into
**Authorize** in the local Swagger UI and try `GET /account`. A response of
`{"linked":false}` means the token worked and this account has no Buy Me a Pie
link yet.

## Live smoke test

Configure the [terminal test client](#test-from-a-terminal) and export the
same three variables, plus `CREDENTIAL_KEY_FILE` for your local encryption key.
Use a dedicated disposable Buy Me a Pie account for all mutations. List-item
writes can create shared catalog products even after the test list is removed.

```sh
SMOKE_DISPOSABLE_ACCOUNT=1 ./scripts/smoke-test.sh
```

Approve the Pocket ID sign-in and enter the disposable account's login. The
script starts a local API, creates a uniquely named test list and item,
checks list operations, reads groups and the catalog, and checks grouped item
responses. It refuses to modify a pre-existing list and attempts to remove
only the newly returned list ID during cleanup. Set `SMOKE_PORT` to choose
a local port or `SMOKE_LIST_NAME` to supply a new disposable list name.

For a manual catalog mutation smoke test, first use `GET /catalog/{name}`
to confirm that a unique disposable product name returns HTTP 404 in the
disposable account. Create that name with `PUT /catalog/{name}`, change its
group with `PATCH /catalog/{name}`, and read it back by its exact name.
Add only that product to a disposable list. Delete only the product you
just created, then verify the exact lookup returns HTTP 404. Catalog
deletion can affect every list that contains the product.

The API and login helper inherit the shell environment. The script uses a
fresh temporary SQLite file for account links.

## Development

Use Python 3.14 and Poetry 2.5.2.
The API supports published stable `buymeapy` 0.2.x releases.
`poetry.lock` records the exact selected version.

```sh
poetry sync
poetry run pre-commit install
poetry run pytest
```

Track work and requests in GitHub issues. Create a branch from `develop` for
each change and open a PR back to `develop` that links the issue. Release by
opening a PR from `develop` to `main`, and merge it after review and CI.
