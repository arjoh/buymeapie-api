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
| `POST /lists` | `lists:write` | Create an empty list |
| `DELETE /lists/{list_id}` | `lists:write` | Delete a list and its items |
| `GET /lists/{list_id}/items` | `lists:read` | Fetch items |
| `POST /lists/{list_id}/items` | `lists:write` | Add an item |
| `PUT /lists/{list_id}/items/{item_id}` | `lists:write` | Replace the name, amount and purchased status |
| `DELETE /lists/{list_id}/items/{item_id}` | `lists:write` | Delete an item |

The account request body has `username` and `pin` string fields. The PIN is a
string so leading zeros are preserved. Both `PUT /account` and the connect
page validate credentials through Buy Me a Pie's `/bauth` endpoint before
saving them. Rejected credentials return HTTP 422, an upstream timeout returns
504, and other upstream failures return 502. A failed validation leaves any
existing connection intact. List and item requests use Basic Auth directly
against the Buy Me a Pie API.

When creating a list, pass `name`. The response includes the new list ID.
When adding an item, pass `name` and an
optional `amount` string. When replacing an item, send its name, amount and
`purchased` boolean.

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
You can use direnv to load them from `.env`. Then run:

```sh
./scripts/smoke-test.sh
```

Approve the Pocket ID sign-in when prompted and enter the Buy Me a Pie login
in your terminal. The script starts its own REST API on port 8001 and uses
the reserved list name `API smoke test`. If a list with that exact name
already exists, the script deletes it, including its items, before creating
an empty list with the same name. The script stops if multiple lists match.

It uses the new list ID to exercise every REST endpoint, including adding,
changing, and deleting an item. Then it removes the test list and account link
and stops the server. It also attempts to remove the new list if a later
check fails.

The API and login helper inherit the shell environment. The script overrides
`DATABASE_PATH` for the API process with a fresh temporary
SQLite file. Set `SMOKE_PORT` if 8001 is in use, or `SMOKE_LIST_NAME` to choose
a different name for the disposable list.

## Development

Use Python 3.14 and Poetry 2.5.2.
The `buymeapy` dependency is pinned to a commit on its `develop` branch in
`pyproject.toml` and `poetry.lock`.

```sh
poetry sync
poetry run pre-commit install
poetry run pytest
```

Track work and requests in GitHub issues. Create a branch from `develop` for
each change and open a PR back to `develop` that links the issue. Release by
opening a PR from `develop` to `main`, and merge it after review and CI.
