# Release Fabrikam Candidate Reports

Build from an integrated commit that contains the portal, worker, model adapter, document engine, and migrations. Use synthetic Word and PDF fixtures for smoke tests. Keep local reference materials, CVs, reports, database dumps, and credentials outside the build context and release record.

## Redeploy the hosted evaluation

Run this from the repository root in the infrastructure checkout, signed in to Azure CLI.
The deployment identity needs permission to deploy the apps and read their Container App secrets.

```bash
az deployment group create --subscription 4eef7ddf-db1a-432e-8dce-e923fa38d71a \
  --resource-group rg-microapp --name fabrikam-redeploy \
  --template-file infra/redeploy.bicep --query properties.outputs.portalUrl.value -o tsv
```

The hosted evaluation uses password accounts in PostgreSQL. The redeploy template defaults to
`passwordLogin=true`. It reuses the installed image digests and server-side secrets.
When changing authentication modes, first use `privatePortal=true` to stage the revision
with internal ingress. Verify that only the new password-mode revision is active and that
both containers use `PORTAL_AUTH_MODE=local` before enabling external ingress.

Provision the four usernames from `.env.example` with unique hosted passwords. Run
`python -m fabrikam.compose_setup` with the release image inside the database allowlist.
Supply the two account arrays as runtime secrets. Verify a Manager can open the template
list, a Consultant receives HTTP 403, and signing out invalidates the session.
To release new images, apply their migrations first, then pass immutable `webImage` and
`backendImage` parameters. The Entra setup instructions below apply to the optional
`passwordLogin=false` deployment mode.

### Rebuild after resources have been removed

Use the following order for the same hosted evaluation. Keep the published images, registry pull
identity and role assignment, and the single-tenant Entra registration. See the setup sections
below to recreate these prerequisites. Set the subscription once in your deployment shell.

```bash
az account set --subscription 4eef7ddf-db1a-432e-8dce-e923fa38d71a
export AZURE_RG=rg-microapp ACA_ENVIRONMENT=fabrikam-env POSTGRES_NAME=fabrikam-pg-53a91264
```

1. If the environment or database needs rebuilding, supply `POSTGRES_ADMIN_PASSWORD` from the release secret store. Use the existing administrator password when retaining a server. Run `az deployment group create -g rg-microapp --parameters infra/hosted-foundation.bicepparam -o none`. The environment is in East US and PostgreSQL is in Central US. A new server starts with an empty database. Restore a backup to recover existing reports.
2. For a new database, continue at the migration-runner firewall step below. The hosted foundation already provisioned both regions. Create the application login and run migrations. Supply its hosted TLS connection string as `DATABASE_URL`. Use the backend image pinned in `infra/hosted-bootstrap.bicepparam` to migrate a clean database.
3. The bootstrap template retains the Entra registration settings for the optional gateway. Verify the Web redirect URI if enabling Entra. Supply the approved `PORTAL_ENTRA_CLIENT_ID`, its matching `PORTAL_ENTRA_CLIENT_SECRET`, `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_DEPLOYMENT` in the release shell. Optionally supply `AZURE_OPENAI_API_KEY`, or set the worker secret `model-credential` and restart its active revision later.
4. Recreate the apps with private ingress using `az deployment group create -g rg-microapp --parameters infra/hosted-bootstrap.bicepparam -o none`. This first-install step sets application secrets from the environment. Use the redeploy command above for subsequent updates.
5. Run `az deployment group create -g rg-microapp --template-file infra/hosted-egress.bicep -o none` to allowlist the new app egress addresses on PostgreSQL. On an existing firewall, review obsolete rules after connectivity has been verified.
6. Provision and verify the password accounts as described above. Run the redeploy command above to enable public HTTPS and print the URL. Follow the hosted verification steps below.

## Build the images

Install Docker with BuildKit and Compose. Run the build from the repository root. The commands use a temporary checkout of the committed release files, so local environment files and untracked inputs stay outside the context. The backend image serves FastAPI by default. Use the same image for migrations, account setup, and the worker.

```bash
RELEASE_SHA=$(git rev-parse HEAD)
export RELEASE_SHA
(
  set -euo pipefail
  context=$(mktemp -d)
  trap 'rm -rf "$context"' EXIT
  # The backend runs as a non-root user and must be able to read the archived source.
  umask 022
  git archive "$RELEASE_SHA" .dockerignore Dockerfile.backend Dockerfile.web \
    pyproject.toml uv.lock backend/fabrikam web | tar -xf - -C "$context"
  docker build --platform linux/amd64 -f "$context/Dockerfile.backend" \
    -t fabrikam-backend:local "$context"
  docker build --platform linux/amd64 -f "$context/Dockerfile.web" \
    -t fabrikam-web:local "$context"
)
```

Azure Container Apps requires Linux AMD64 images. Use an AMD64 builder or enable AMD64 emulation on an ARM host. [Container requirements](https://learn.microsoft.com/en-us/azure/container-apps/containers)

## Run against local PostgreSQL

Set `LOCAL_DB_PASSWORD` and both sets of portal credentials as described in [Local setup](../README.md#start-with-docker-compose). Start Compose with the images built in the previous step.

```bash
docker compose up -d --no-build web
```

Compose runs migrations and provisions the synthetic accounts before it starts the API. Set `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and `AZURE_OPENAI_API_KEY` through your secret manager to try generation with the provisioned model. Start the worker with `docker compose up -d --no-build worker`. For automated generation checks, use the integration suite with its injected model provider and dedicated PostgreSQL database.

Open `http://localhost:3000` and sign in with both roles. Check that `GET /api/v1/session` through the same origin returns HTTP 401 without a session. Verify that the Consultant receives HTTP 403 from `GET /api/v1/templates` and that the Manager can open the template list. Run `docker compose ps` to check that the worker stays up and the API and database have no published host ports. Stop these services with `docker compose down`. The PostgreSQL volume retains the accounts and test data.

## Prepare the Azure release

Use Bash, Azure CLI, Docker, and `psql`. Use an authorized resource group in the target Azure subscription. Set the following environment variables before deploying.

| Variables                                                         | Values                                                                                                                                                 |
| ----------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `AZURE_RG`, `AZURE_REGION`                                        | Target resource group and region. Use the Container Apps environment region for the apps. The hosted foundation sets the PostgreSQL region separately. |
| `ACA_ENVIRONMENT`, `PORTAL_NAME`, `WORKER_NAME`                   | Consumption environment name and two distinct Container App names.                                                                                     |
| `POSTGRES_NAME`, `POSTGRES_ADMIN`                                 | Globally unique Flexible Server name and bootstrap administrator login.                                                                                |
| `ACR_NAME`, `ACR_LOGIN_SERVER`, `ACR_PULL_IDENTITY_ID`            | Existing private Azure Container Registry, its login server, and the resource ID of a user-assigned pull identity.                                     |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`                | Endpoint and deployment supplied for the evaluation.                                                                                                   |
| `POSTGRES_ADMIN_PASSWORD`, `DATABASE_URL`, `AZURE_OPENAI_API_KEY` | Secret values supplied by the operator. The Bicep parameter files read these from the process environment.                                             |

Give the pull identity permission to read both image repositories and enable ARM audience authentication on the registry. Authenticate your build client with push permission using `az acr login --name "$ACR_NAME"`. Keep shell tracing and Azure CLI debug output off when using secret values. Container Apps passes the database URI to the API and worker through `secretRef`, and passes the model credential to the worker. If you rotate a secret without changing the image or app template, restart the active revisions that use that secret. [Managed identity for image pulls](https://learn.microsoft.com/en-us/azure/container-apps/managed-identity-image-pull)

Tag and push the images you built from the integrated commit. Resolve the registry digests and record both image references with the release SHA. Keep the previous known-good pair available for rollback.

```bash
docker tag fabrikam-backend:local "$ACR_LOGIN_SERVER/fabrikam/backend:$RELEASE_SHA"
docker tag fabrikam-web:local "$ACR_LOGIN_SERVER/fabrikam/web:$RELEASE_SHA"
docker push "$ACR_LOGIN_SERVER/fabrikam/backend:$RELEASE_SHA"
docker push "$ACR_LOGIN_SERVER/fabrikam/web:$RELEASE_SHA"

backend_digest=$(az acr repository show --name "$ACR_NAME" \
  --image "fabrikam/backend:$RELEASE_SHA" --query digest -o tsv)
web_digest=$(az acr repository show --name "$ACR_NAME" \
  --image "fabrikam/web:$RELEASE_SHA" --query digest -o tsv)
[[ $backend_digest == sha256:* && $web_digest == sha256:* ]] || exit 1
export BACKEND_IMAGE="$ACR_LOGIN_SERVER/fabrikam/backend@$backend_digest"
export WEB_IMAGE="$ACR_LOGIN_SERVER/fabrikam/web@$web_digest"
```

### Configure optional Microsoft Entra sign-in

Use a dedicated single-tenant Web app registration for the portal in the deployment
subscription's tenant. The CLI deployment identity and the registry pull identity
serve separate purposes. A directory administrator or authorized app owner can
configure the registration. For a **new registration**, create the app and its
enterprise application with the following commands.

```bash
export PORTAL_ENTRA_CLIENT_ID=$(az ad app create --display-name "Fabrikam Candidate Reports" \
  --sign-in-audience AzureADMyOrg --enable-id-token-issuance true \
  --app-roles @infra/entra-app-roles.json --query appId -o tsv)
az ad sp create --id "$PORTAL_ENTRA_CLIENT_ID" --output none
```

For an existing portal registration, retain its role IDs and other assignments.
Use the two user role values in [the app-role manifest](../infra/entra-app-roles.json).
Set **Assignment required?** to **Yes** in the enterprise application's Properties.
Under **Users and groups**, assign each approved named user or group its Consultant
or Manager role. Manager includes Consultant actions. Create a portal client secret
and supply its value as `PORTAL_ENTRA_CLIENT_SECRET` through the release secret
store. Both Entra variables are required by `apps.bicepparam`.

After the foundation exists, obtain the environment default domain with
`az containerapp env show --name "$ACA_ENVIRONMENT" -g "$AZURE_RG" --query properties.defaultDomain -o tsv`.
Add the Web redirect URI `https://<portal-name>.<default-domain>/.auth/login/aad/callback`.
Enable ID tokens under Authentication. Complete the bootstrap pass below before
enabling external ingress. The release checks the installed auth configuration
before opening the portal. Port 8000 is bound to loopback. The public gateway is
the trust boundary for the principal header forwarded by Next.js. Keep the API
behind this gateway when Entra mode is enabled. [Microsoft Entra setup for Container Apps](https://learn.microsoft.com/en-us/azure/container-apps/authentication-entra)

### Provision the database and migrate

For an existing prototype running migration 001, stop the old API and worker
before applying 002. An old worker could publish another non-CV report after
the migration repairs the download pointers. Start the upgraded processes
together after migration. Existing queued jobs keep their saved template and
CV revision. Historical artifacts stay in PostgreSQL.

For a fresh installation outside the hosted evaluation, deploy the foundation. The PostgreSQL firewall starts with no allowlist entries. Set `RELEASE_IP` to the public IPv4 address of your authorized migration runner. Add a temporary rule for that address. Use the same temporary rule for migrations on later releases.

```bash
az deployment group create --resource-group "$AZURE_RG" \
  --parameters infra/foundation.bicepparam --output none
```

After the foundation exists, allow the migration runner.

```bash
postgres_host=$(az postgres flexible-server show --resource-group "$AZURE_RG" \
  --name "$POSTGRES_NAME" --query fullyQualifiedDomainName -o tsv)
az postgres flexible-server firewall-rule create --resource-group "$AZURE_RG" \
  --server-name "$POSTGRES_NAME" --name release-runner \
  --start-ip-address "$RELEASE_IP" --end-ip-address "$RELEASE_IP" --output none
```

Connect as the PostgreSQL administrator using `psql "host=$postgres_host dbname=fabrikam user=$POSTGRES_ADMIN sslmode=require"`. On the first release, create a separate login for the application and grant it access to the application schema. Use the password prompt.

```sql
CREATE ROLE fabrikam_app LOGIN;
\password fabrikam_app
GRANT CONNECT ON DATABASE fabrikam TO fabrikam_app;
GRANT USAGE, CREATE ON SCHEMA public TO fabrikam_app;
\quit
```

Load the `fabrikam_app` connection URI into `DATABASE_URL` from the secret manager. Use the Flexible Server host, URL-encode the password, and include `sslmode=require`. Run the migration with the exact backend image for the release. For updates, record the UTC time immediately before the migration and verify that the new schema supports the previously deployed API and worker during the rollout. If the versions cannot share the new schema, stop both apps before migrating and use a maintenance window. The previous images can resume only with a compatible schema.

```bash
docker run --rm --env DATABASE_URL "$BACKEND_IMAGE" python -m fabrikam.migrations
```

Remove the temporary firewall rule after the migration and account setup, including when either step fails.

```bash
az postgres flexible-server firewall-rule delete --resource-group "$AZURE_RG" \
  --server-name "$POSTGRES_NAME" --name release-runner --yes --output none
```

### Allow app egress and release

On the first release, deploy both apps in bootstrap mode. The web container answers its startup probe on internal ingress. The API and worker stay idle, and the worker has no ingress. This makes their outbound addresses available before the worker tries to connect to PostgreSQL.

```bash
BOOTSTRAP=true az deployment group create --resource-group "$AZURE_RG" \
  --parameters infra/apps.bicepparam --output none
```

Fetch the outbound addresses of both apps. Create one firewall rule per unique address. Use the same procedure if egress changes. Run this block in Bash so a failed Azure CLI command stops reconciliation.

```bash
(
  set -euo pipefail
  portal_ips=$(az containerapp show --resource-group "$AZURE_RG" --name "$PORTAL_NAME" \
    --query 'properties.outboundIpAddresses[]' -o tsv)
  worker_ips=$(az containerapp show --resource-group "$AZURE_RG" --name "$WORKER_NAME" \
    --query 'properties.outboundIpAddresses[]' -o tsv)
  if [[ -z $portal_ips || -z $worker_ips ]]; then
    printf '%s\n' 'Azure has not reported outbound IPs for both apps.' >&2
    exit 1
  fi
  printf '%s\n' "$portal_ips" "$worker_ips" | sort -u | while IFS= read -r ip; do
    if [[ $ip == 0.0.0.0 || ! $ip =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      printf '%s\n' 'Azure reported an invalid outbound IPv4 address.' >&2
      exit 1
    fi
    az postgres flexible-server firewall-rule create --resource-group "$AZURE_RG" \
      --server-name "$POSTGRES_NAME" --name "aca-${ip//./-}" \
      --start-ip-address "$ip" --end-ip-address "$ip" --output none
  done
)
```

Deploy both release images with bootstrap disabled. This starts the configured worker and enables public HTTPS on Next.js port 3000. Next.js forwards API requests to FastAPI on the shared loopback interface. The worker has no ingress.

```bash
BOOTSTRAP=false az deployment group create --resource-group "$AZURE_RG" \
  --parameters infra/apps.bicepparam --output none

portal_fqdn=$(az containerapp show --resource-group "$AZURE_RG" --name "$PORTAL_NAME" \
  --query properties.configuration.ingress.fqdn -o tsv)
printf 'Portal URL https://%s\n' "$portal_fqdn"
```

Check the current outbound IPs again after the rollout. Add any new addresses and confirm database access through the smoke test. Then remove obsolete `aca-` rules by name with `az postgres flexible-server firewall-rule delete`. Keep the allowlist scoped to the two apps' current outbound IPs. The public ingress address is separate from the egress allowlist. [Container Apps networking](https://learn.microsoft.com/en-us/azure/container-apps/networking) · [PostgreSQL firewall rules](https://learn.microsoft.com/en-us/azure/postgresql/flexible-server/security-firewall-rules)

### Verify the hosted release

1. After a cold start, wait for the API to answer through the portal proxy. A successful web page load alone only verifies Next.js. Open the portal over HTTPS. Confirm the hosted evaluation displays its username and password form. Sign in with a Manager and a Consultant in separate browser sessions. Confirm each role via `GET /api/v1/session`, sign out, and verify the same endpoint returns HTTP 401. When deploying in optional Entra mode, verify the Microsoft redirect and assigned roles instead.
2. Verify that a Consultant gets HTTP 403 from `GET /api/v1/templates`. Verify that a request to change state with a mismatched `Origin` gets HTTP 403.
3. As the Manager, upload a synthetic Word template, review the proposal, confirm the mapping, and activate the version.
4. As the Consultant, create a synthetic Position, upload a synthetic PDF, and wait for the job to succeed. Download the Word report. Open it and check the synthetic candidate values, assignment title, and saved formatting.
5. Check `az containerapp show` for both apps. Confirm the deployed revisions reference the recorded image digests and the worker has no ingress. Record the resource names, portal URL, release SHA, image digests, migration time, smoke results, and cost assumptions. Keep credentials, cookies, raw uploads, and reports out of the release record.

Create the synthetic inputs with `template_bytes()` and `pdf_bytes()` from `tests/fixtures/documents.py`. [Fixture variants and expected Word output](contracts.md#synthetic-fixtures-and-expected-results)

### Roll back application images

1. Check the schema against the known-good release. If compatible, set `BACKEND_IMAGE` and `WEB_IMAGE` to the previous digest pair and run the apps deployment with `BOOTSTRAP=false`. Keep the currently valid secret references and credentials.
2. Verify the active revisions, both roles, and a synthetic report download. The worker uses its database lock and claim tokens to recover interrupted work.
3. If the schema is incompatible, stop the portal and worker. Restore PostgreSQL to a separate server at the recorded pre-migration point. Allowlist only the current app egress IPs and a temporary verification runner. Verify the restored schema, then deploy the known-good images with the restored server's TLS connection URI. Recovery forfeits writes made after the restore point. Retain the original server until you reconcile those writes and authorize cleanup. [PostgreSQL point-in-time restore](https://learn.microsoft.com/en-us/azure/postgresql/flexible-server/concepts-backup-restore)

### Check resources and costs

The foundation creates one Container Apps environment and one PostgreSQL Flexible Server with a database. The apps template creates the HTTPS portal and the worker. The registry, its pull identity, and the Azure OpenAI resource already exist. Verify the resource inventory in the target subscription and record their actual names after release.

The portal scales from zero to one replica with 0.5 vCPU and 1 GiB per replica across both containers. The worker polls PostgreSQL with one replica at 0.5 vCPU and 1 GiB. The Consumption grants are shared with other usage on the subscription. At active billing rates, the worker alone reaches the monthly CPU and memory grants in 100 hours. Check actual billed usage, including idle billing, before leaving it running. [Container Apps billing](https://learn.microsoft.com/en-us/azure/container-apps/billing)

PostgreSQL uses Burstable `Standard_B1ms`, 32 GiB of storage, and seven days of backup retention. Check subscription eligibility, regional availability, current backup usage, registry storage, and model charges before the evaluation. Account for eligible grants and credits when estimating the $0 out-of-pocket target. Stop the apps outside the evaluation window if usage would exceed the available budget. Stop or retire the isolated database according to the data retention plan. Stopped database storage and backups can still incur charges. [Azure free offers](https://azure.microsoft.com/en-us/pricing/purchase-options/azure-account) · [PostgreSQL billing](https://azure.microsoft.com/en-us/pricing/details/postgresql/flexible-server/)
