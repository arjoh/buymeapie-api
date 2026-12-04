# Buy Me a Pie API

A self-hosted FastAPI service for existing Buy Me a Pie lists. Each user signs in
with Pocket ID and manages their own Buy Me a Pie connection through the API.
Requests carry a Pocket ID access token. The service keeps account mappings in
SQLite and encrypts the Buy Me a Pie username and PIN with Fernet.

## Pocket ID

Use a Pocket ID release that supports registering APIs. Under **Administration →
APIs**, add a resource identifier such as `https://groceries.example.com` and add
`lists:read` and `lists:write` permissions. Grant an OIDC client **user-delegated**
access to those permissions and restrict who can sign in. Use the exact resource
identifier as `OIDC_AUDIENCE`. Set `OIDC_ISSUER` from the issuer's discovery
document. The service expects Pocket ID's default RS256 access tokens.

The calling app uses authorization code with PKCE and requests the resource plus
the scopes `openid lists:read lists:write`. Configure its OIDC client callback to
match that app. Pass the access token on each request as
`Authorization: Bearer <access-token>`. This repository provides the API and
Swagger UI, and the calling app handles interactive login.

## First-time setup

From the repository root, copy `.env.example` to `.env` and set
`OIDC_ISSUER` and `OIDC_AUDIENCE` to the values from the Pocket ID setup above.
Create a Fernet key once. The private directory protects the key on the host
while the file is readable by the API user inside Docker.

```sh
cp .env.example .env
install -d -m 700 .secrets
(set -C; openssl rand -base64 32 | tr '/+' '_-' > .secrets/credential_key)
chmod 0444 .secrets/credential_key
```

Keep the original key when reusing an existing database.

## Run locally

Install Python 3.14 and Poetry 2.5.2. After completing the first-time setup,
run the following from the repository root in a POSIX shell such as Bash.

```sh
poetry env use 3.14
poetry sync
(
  set -a
  . ./.env
  set +a
  poetry run uvicorn buymeapie_api.app:create_app --factory --host 127.0.0.1 --port 8000 --reload
)
```

Open [the API docs](http://127.0.0.1:8000/docs) or check
`curl -fsS http://127.0.0.1:8000/healthz`. The app creates
`data/accounts.sqlite3` on first startup. The health endpoint works without an
access token. Account and list endpoints require a token from your Pocket ID client.

### Debug in VS Code

Open the repository folder in VS Code with the **Python** and **Python Debugger**
extensions installed. Run **Python: Select Interpreter** and choose the
environment reported by `poetry env info --executable`. In **Run and Debug**,
select **Buy Me a Pie API** and press **F5**. The profile loads the same `.env`
and listens on `127.0.0.1:8000`. Stop any CLI or Docker instance on that port
before starting the debugger.

## Docker Compose

After completing the first-time setup on the Docker host, start the container.

```sh
docker compose up --build -d
```

Compose listens on `127.0.0.1:8000` by default. Put it behind HTTPS before sending
access tokens or account details, for example via Tailscale Serve on the Docker
host. Use `/healthz` to check availability and `/docs` to inspect the API. Back
up the SQLite volume and retain the original encryption key separately. Both
are needed to restore account links.

## API

| Method and path | Permission | Purpose |
| --- | --- | --- |
| `GET /account` | `lists:read` | Check whether the current user has linked a Buy Me a Pie account |
| `PUT /account` | `lists:write` | Verify and save a username and PIN |
| `DELETE /account` | `lists:write` | Unlink the current user's Buy Me a Pie account |
| `GET /lists` | `lists:read` | Fetch lists |
| `GET /lists/{list_id}/items` | `lists:read` | Fetch items |
| `POST /lists/{list_id}/items` | `lists:write` | Add an item |
| `PUT /lists/{list_id}/items/{item_id}` | `lists:write` | Replace the name, amount and purchased status |
| `DELETE /lists/{list_id}/items/{item_id}` | `lists:write` | Delete an item |

The account request body has `username` and `pin` string fields. The PIN is a
string so leading zeros are preserved. When adding an item pass `name` and an
optional `amount` string. When replacing an item, send its name, amount and
`purchased` boolean.

The Buy Me a Pie client follows the request format documented by the
[existing community implementation](https://github.com/glitchcrab/buy-me-a-pie-mcp).
The upstream API is undocumented and can change. Run the live smoke test
tracked in [issue #2](https://github.com/arjoh/buymeapie-api/issues/2) before relying on it for everyday lists.

## Development

Use Python 3.14 and Poetry 2.5.2.

```sh
poetry sync
poetry run pre-commit install
poetry run pytest
```

Track work and requests in GitHub issues. Create a branch from `develop` for
each change and open a PR back to `develop` that links the issue. Release by
opening a PR from `develop` to `main`, and merge it after review and CI.
