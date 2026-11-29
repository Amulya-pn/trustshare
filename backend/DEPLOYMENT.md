# TrustShare backend on Railway

This guide configures the FastAPI service in this repository's `backend/` directory with Railway **Railpack**, not the Dockerfile. Railway can detect Python from the `requirements.txt` at the backend root.

## Railway service settings

Create a service from the GitHub repository and configure:

- **Root Directory:** `/backend`
- **Builder:** explicitly select **Railpack**. A Dockerfile is present in this directory, so confirm Railpack is selected rather than relying on automatic builder detection.
- **Build/install command:** leave unset. Railpack detects `requirements.txt` and installs the listed Python dependencies.
- **Start command:** set `uvicorn app.main:app --host 0.0.0.0 --port $PORT` in the Railway service settings. The backend root is the working directory, `app.main:app` is the ASGI entry point, and Railpack runs the command in a shell so `$PORT` expands.
- **Public networking:** generate a Railway domain and use its HTTPS origin in the OAuth callback URLs below.
- **Healthcheck path:** `/health`.
- **Replicas:** keep one instance during initial database bootstrap.

Railway injects `PORT`; do not set a conflicting fixed port. Uvicorn must bind to `0.0.0.0` so Railway can route traffic to the service. `/health` returns a liveness response. `/ready` checks MySQL, MongoDB, and Redis, but Railway's deployment healthcheck should use `/health`: startup already tests the dependencies and performs the initial database bootstrap before serving requests. Railway healthchecks run during deployment to gate activation; they are not continuous monitoring.

No `railway.json`, `railway.toml`, `Procfile`, or additional Railpack configuration is required for these settings. Configure the explicit start command and healthcheck in Railway's service settings. Do not use the Dockerfile as the builder or add Docker-specific start overrides.

## Database bootstrap safety requirement

**Use only a brand-new, empty, isolated MySQL database for this initial deployment. Never point this bootstrap at an existing database or a database containing user data.**

On startup, the backend connects to MySQL, then calls SQLAlchemy `Base.metadata.create_all()` and additive schema helpers. This is the accepted one-time bootstrap for the empty database. Do **not** run numbered SQL migrations `001`–`012`, `migrations/file_share_schema.py`, or `app/update_password_columns.py` on top of that ORM bootstrap. Startup is not a general-purpose migration system and is not approved here for existing databases. Keep the service at one replica until the first startup has completed successfully.

## Railway variables

Add variables in the Railway service's **Variables** tab before the first deploy. Use Railway's variable references for database services where available; do not paste secrets into source files or this guide.

### Required for application startup and core operation

| Variable | Requirement |
|---|---|
| `MYSQL_URL` | Required **or** use all five `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD` values. Use a SQLAlchemy URL with the `mysql+pymysql://` scheme. URL-encode credentials or use the individual fields. |
| `MONGODB_URI` | Required for managed MongoDB connectivity. Use the provider's TLS-enabled URI and configure network access for Railway. |
| `MONGODB_DB` | Optional; defaults to `trustshare`. Set explicitly for the isolated environment. |
| `REDIS_URL` | Required **or** use `REDIS_HOST`, `REDIS_PORT`, and `REDIS_DB`. Use the provider's `rediss://` URL when TLS is required. |
| `JWT_SECRET_KEY` | Required. Provide a cryptographically random secret of at least 32 characters. Keep it persistent; rotating it invalidates existing signed tokens. |
| `FILE_KEY_ENCRYPTION_KEY` | Required before accepting encrypted file uploads, unless using the keyring variables below. Preserve and back up the key outside Railway; losing it can make stored files unrecoverable. |
| `FILE_STORAGE_BACKEND` | Set to `azure` for this deployment. The default `local` storage is ephemeral and unsuitable for durable Railway file storage. |
| `AZURE_STORAGE_CONTAINER` | Required when using Azure Blob Storage. Use a private container. |
| `AZURE_STORAGE_ACCOUNT_URL` or `AZURE_STORAGE_ACCOUNT_NAME` | At least one is required for Azure Blob Storage. The URL should be the account's Blob endpoint. |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | Required as a set when authenticating from Railway with the Azure SDK's environment-based service principal. Grant that identity the minimum required Blob data role on the container/account. Store the client secret only in Railway Variables. |
| `FRONTEND_URL` | Set to `https://trustshare-ten.vercel.app`; used for browser redirects and generated frontend links. |
| `CORS_ALLOWED_ORIGINS` | Set to `https://trustshare-ten.vercel.app` (exact origin, no trailing slash). This is the browser origin allowlist. |

Instead of `FILE_KEY_ENCRYPTION_KEY`, the supported keyring configuration is `FILE_KEY_ENCRYPTION_KEYS` (JSON object of key IDs to Fernet keys) and optionally `FILE_KEY_ENCRYPTION_ACTIVE_KEY_ID` (defaults to the first configured key). Keep prior keys available while any stored file still uses them.

### Conditional variables

Set these only for the corresponding enabled integrations, and register each exact HTTPS callback URL with its OAuth provider. Replace `<railway-domain>` with the public hostname Railway assigns to the backend, without `https://` or a trailing slash in the placeholder.

| Integration | Variables | Provider callback URL(s) |
|---|---|---|
| Google sign-in | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | `https://<railway-domain>/auth/google/callback` |
| Gmail connection | Google client credentials, `GOOGLE_GMAIL_REDIRECT_URI`, `GOOGLE_TOKEN_ENCRYPTION_KEY` | `https://<railway-domain>/auth/google/gmail/callback` |
| Microsoft sign-in | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, `MICROSOFT_REDIRECT_URI`; `MICROSOFT_TENANT` is optional and defaults to `consumers` | `https://<railway-domain>/auth/microsoft/callback` |
| Microsoft account linking | Microsoft client credentials, `MICROSOFT_LINK_REDIRECT_URI` | `https://<railway-domain>/auth/microsoft/link/callback` |
| SMTP mail | `SMTP_HOST`, `SMTP_FROM`, `SMTP_USERNAME`, `SMTP_PASSWORD`; `SMTP_PORT` defaults to `587` | Not applicable |

Set `SESSION_COOKIE_SECURE=true` (the application default) for HTTPS. SMTP TLS options are `SMTP_USE_TLS` (default `true`) and `SMTP_USE_SSL` (default `false`). If Gmail integration is enabled, generate and preserve a valid Fernet key for `GOOGLE_TOKEN_ENCRYPTION_KEY`.

### Optional tuning variables

`PORT` is supplied by Railway—do not set it manually unless Railway instructs you to configure a target port. Other optional variables include `JWT_ALGORITHM` (default `HS256`), `ACCESS_TOKEN_EXPIRE_MINUTES` (default `30`), `SHARE_EXPIRY_REMINDER_INTERVAL_SECONDS` (default `60`), `AUTH_RATE_LIMIT_MAX_ATTEMPTS` (default `5`), `AUTH_RATE_LIMIT_WINDOW_SECONDS` (default `300`), `MAX_UPLOAD_SIZE_BYTES`, `USER_STORAGE_QUOTA_BYTES`, `ALLOWED_FILE_EXTENSIONS`, `SECURITY_ALERT_ADMIN_IDS`, and `SECURITY_ALERT_EMAILS`.

Do not copy local-development values from `.env.example` into Railway without replacing localhost addresses and placeholder secrets. Keep production secrets only in Railway's secret variable store.

## Deployment sequence

1. Provision **new, empty, isolated** MySQL, MongoDB, and Redis services. Do not reuse any existing TrustShare database.
2. Create the Railway backend service from the repository, set Root Directory to `/backend`, and explicitly select the Railpack builder.
3. Generate the backend's Railway public domain. Set the mandatory variables above and the Azure service principal variables before the first deploy.
4. Set `FRONTEND_URL` and `CORS_ALLOWED_ORIGINS` to `https://trustshare-ten.vercel.app`.
5. Register only the applicable callback URLs from the conditional integration table with Google and/or Microsoft, then enter the matching client credentials and redirect URI variables.
6. Configure Railway healthcheck path `/health`; keep one replica for initial bootstrap.
7. Deploy and inspect Railway logs for successful service connections and completed startup. Confirm `GET /health` returns `200`, then confirm `GET /ready` returns `200` with MySQL, MongoDB, and Redis healthy.
8. Before accepting files, verify Azure storage identity access, the container is private, and the file encryption key has a secure independent backup.

## Remaining deployment blockers to clear before launch

- The isolated MySQL database and managed MongoDB/Redis services must exist and be reachable from Railway.
- Railway's public backend domain must be generated before OAuth callback URLs can be finalized and provider-registered.
- Azure account/container, service principal identity, and Blob permissions must be configured if Azure storage is selected.
- Persistent JWT and file-encryption secrets must be generated, stored securely, and backed up as appropriate.
- No cloud connectivity, deployment, migration, or database operation is performed by this guide.
