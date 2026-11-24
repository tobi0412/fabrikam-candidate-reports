# Fabrikam Candidate Reports

Consultants turn a shortlist of candidate PDFs into editable Word reports for a Position. Managers control the Word template used for new reports. Each report uses the Position details, the selected CV revision, and the template version active when generation was requested.

[Start locally](#start-with-docker-compose) · [Understand the architecture](#architecture) · [Run verification](#verification-plan) · [Deploy to Azure](docs/release.md)

## Reporting workflow

```mermaid
flowchart TD
    Draft["Manager uploads a Word template"] --> Review["Review the proposed fields and preview a sample report"]
    Review --> Confirm["Confirm the template version"]
    Confirm --> Active["Activate for new reports"]
    Position["Consultant creates a Position"] --> Batch["Upload candidate PDFs"]
    Active --> Job["Queue one report per accepted PDF"]
    Batch --> Job
    Job --> Check{"Can the worker verify a CV?"}
    Check -->|Yes| Extract["Extract fields with source evidence"]
    Extract --> Word["Fill a copy of the Word template"]
    Word --> Download["Consultant downloads and edits the report in Word"]
    Check -->|No| Replace["Upload a replacement CV for this Candidate"]
    Replace --> Again["Select Generate again"]
    Again --> Job
```

**Managers** use **Templates → Drafts** to review field locations, retry eligible failed analyses, and preview a report with sample values. Confirmation puts a version in **Version history**. Activation makes it the default for newly queued work. To roll back, activate an earlier confirmed version.

**Consultants** create a Position with the job title and hiring company. Each accepted PDF progresses independently, so one rejected file does not block the shortlist. Uploading a revised CV saves it on the same Candidate. Select **Generate again** to request a new report. The last successful report stays available during a rerun and after a failed attempt. Managers can also delete Positions and Candidate data.

## Architecture

```mermaid
flowchart LR
    Browser["Consultant or Manager"] --> Web["Next.js portal"]
    Web -->|Same-origin API requests| API["FastAPI"]
    API -->|Save uploads and enqueue jobs| DB[("PostgreSQL")]
    DB -->|Claim queued work and load inputs| Worker["Python worker"]
    Worker -->|Template analysis and CV extraction| Model["Azure OpenAI"]
    Worker -->|Save progress and Word reports| DB
    DB -->|Read status and downloads| API
```

The Next.js portal forwards browser requests to FastAPI on the same origin. FastAPI checks the user's role. Managers can perform Consultant actions and have exclusive access to template administration and deletion. Only the worker calls Azure OpenAI.

| Design choice                                                                                           | Why it matters                                                                                                                                                                         | Cost or limitation                                                                                                                    |
| ------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Let the model propose fields and their Word locations. A Manager reviews the mapping before activation. | An unfamiliar template can introduce fields without a code change. The renderer fills a copy of the original document, preserving its styles and fixed wording.                        | A plausible mapping can still repeat the wrong part of a table. Inspect a sample report before activation.                            |
| Select the CV pages or regions first, then extract the fields requested by the approved mapping.        | A mixed PDF can include a cover letter. Restricting the evidence to the CV helps keep unrelated claims out of the report. Career entries can contain several roles under one employer. | Classification and extraction share the same token budget. Scanned pages may need images, and their evidence can be harder to locate. |
| Store CV revisions, template versions, jobs, and Word files together in PostgreSQL.                     | The API can save an upload and queue its job in one transaction. A retry uses the same inputs even after a Manager activates another template.                                         | Uploaded files and report history consume database and backup storage.                                                                |
| Run one active worker and reserve model tokens before each call.                                        | Template analysis and CV extraction share one quota. A rate-limit response delays both workflows, and the portal shows when work is waiting.                                           | A shortlist can wait behind template analysis. An interrupted job may repeat a model call.                                            |

## CV processing limits

Each CV PDF can be up to 10 pages and 15 MiB. The page limit bounds how much PDF content the worker processes before it can estimate token use.

The challenge's Azure OpenAI deployment allows 10,000 tokens per minute. The app reserves up to 9,000 tokens per rolling minute across jobs. Each classification or extraction request must fit within that budget, including document text, page images, the prompt, and room for the model's response. A dense CV can reach the token limit within 10 pages. If the portal reports a processing budget error, upload a shorter CV and generate again.

## Local setup

### Start with Docker Compose

Start Docker Desktop, or start Docker Engine with BuildKit and Compose. From the repository root, copy `.env.example` to `.env` if you need a new file. The example contains demo credentials for two Managers and two Consultants.

To set your own database password for a fresh database, run `openssl rand -hex 24` and save the result as `LOCAL_DB_PASSWORD`. Reuse the same password for the lifetime of the database volume.

Configure portal accounts in the two JSON arrays in `.env`. Add a username and password object for each user, and keep each array on one line.

```dotenv
LOCAL_MANAGER_ACCOUNTS='[{"username":"demo-manager","password":"password"},{"username":"demo-manager-2","password":"password"}]'
LOCAL_CONSULTANT_ACCOUNTS='[{"username":"demo-consultant","password":"password"}]'
```

Choose a unique username across both lists. Existing `LOCAL_MANAGER_USERNAME` and `LOCAL_MANAGER_PASSWORD` pairs still work, as do the corresponding Consultant variables. If you move an existing pair into a list, remove the pair from `.env` to avoid a duplicate.

Start the portal with the example settings.

```sh
docker compose up -d web
```

This starts PostgreSQL, runs setup, and starts the API and web portal. Setup applies pending migrations and creates or updates the configured accounts. An existing username must already have the configured role. Accounts omitted from the configuration stay in the database.

Open [http://localhost:3000](http://localhost:3000) and sign in. Compose exposes the portal on loopback and keeps FastAPI and PostgreSQL on its internal network.

For template mapping and report generation, set `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and `AZURE_OPENAI_API_KEY` in `.env`, then start the full stack with `docker compose up -d`.

Run `docker compose down` to stop the services and retain the database volume. Add `--build` to your startup command after pulling changes or editing the application code.

For a native development environment, follow the [local PostgreSQL, API, worker, and web setup](docs/local-development.md).

Store local credentials in `.env` and keep it outside version control. Keep CVs, extracted evidence, and generated Word reports out of logs. Keep reference materials local.

## Deployment and release plan

The hosted evaluation uses the portal’s username and password form. The four example usernames have separate hosted passwords. FastAPI checks the database session and role on protected requests. Use the [hosted deployment runbook](docs/release.md#redeploy-the-hosted-evaluation) to redeploy the demo.

The hosted evaluation configuration uses Azure Container Apps on the Consumption workload profile, with one HTTPS web/API app and a separate worker app whose ingress is disabled. Azure Database for PostgreSQL Flexible Server will use a firewall allowlist for Container Apps outbound IPs and a connection configured with `sslmode=require`. The worker that holds the PostgreSQL advisory lock can start model calls. Claim tokens guard attempt writes after a worker takes over.

To release a change, build both images from the same commit, push them to the private registry, and record their digests. Apply migrations with that backend image, then deploy the portal and worker revisions with server-side secret references. Verify sign-in and role restrictions with both roles, then generate and open a synthetic report. Roll back to the previous image pair if the schema is compatible. The portal can scale to zero. The polling worker and database contribute to running costs. [Release, rollback, and cost runbook](docs/release.md)

## Verification plan

- Run `uv run pytest` against a dedicated PostgreSQL database with stubbed Azure OpenAI. Set `PORTAL_TEST_DATABASE_URL` to use a different database from `DATABASE_URL`. Cover the Consultant and Manager flows, upload and regeneration, queue retries, stale job completion, and Word downloads.
- Use the shared synthetic fixtures for unit, API, and document fidelity tests. Check Word formatting, nested career blocks, evidence, missing fields, and a field introduced by template revision. [Synthetic fixtures and expected results](docs/contracts.md#synthetic-fixtures-and-expected-results)
- Run `npm --prefix web run typecheck` and `npm --prefix web run build`. Install the Playwright Chromium browser with `npx --prefix web playwright install chromium`, then run `npm --prefix web test`.
- Use the six supplied PDFs for local manual and demo verification. Verify that the application letter is rejected. Keep the supplied PDFs out of automated test fixtures and version control.

### Live Azure extraction evaluation

In a recorded run on ten synthetic documents, the two-stage extractor classified all ten correctly, but only five passed every field and citation check. A focused rerun still missed four citations on a scanned CV. The Word evaluation also found a mixed-layout template that passed with zero records and failed with one or three. These results describe the tested revisions. [Commands, scorecards, and measured results](evals/README.md)

## Project documentation

- [Product specification](SPEC.md) covers user stories and acceptance criteria.
- [Implementation specification](docs/implementation.md) and [contracts](docs/contracts.md) describe the work packages, Python interfaces, HTTP routes, and synthetic fixtures.
- [Template review workspace](docs/template-review-workspace.md) and [field editor](docs/template-field-editor.md) describe how Managers inspect and correct a proposed mapping.
- [Contributor guidelines](AGENTS.md) cover role checks, candidate privacy, testing, and decision records.

## Decision log

Fabrikam answered six questions. It specified the missing-field policy (Q1), active-template behavior (Q2), and CV-only rule (Q12). It delegated sign-in (Q8), Position access (Q11), and filenames (Q16). The remaining rows record delivery assumptions and engineering choices. Per-Position missing-field settings remain open for a later rollout. [Decision log](DECISIONS.md)

| Question                             | Delivery decision                                                                                         | Effect                                                                                     |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Q1 · Missing fields                  | Use a fixed rule per field in the approved mapping.                                                       | Omit missing field lines while preserving shared values and protected wording.             |
| Q2 · Template changes                | Use the active version at every generation request.                                                       | New work uses the current template across all Positions.                                   |
| Q3 · Word prompts                    | Preserve the Comments section as authored in each template.                                               | Consultants can overwrite or clear any prompt in Word.                                     |
| Q4 · Word rendering                  | Review the model’s template mapping and deterministically patch a copy of the original Word file.         | Template changes can introduce new fields without a code release.                          |
| Q5 · PDF extraction                  | Prefer layout-aware text, use selective image fallback, and require evidence.                             | Unsupported fields stay missing.                                                           |
| Q6 · Rate limit                      | Use the durable queue, shared token budget, and 429 backoff.                                              | Users can see queued and retrying work.                                                    |
| Q7 · Persistence                     | Store records, files, and jobs in PostgreSQL. Apply a per-file upload limit.                              | An upload and its queued work can be saved together.                                       |
| Q8 · Identity                        | Provision named Consultant and Manager accounts.                                                          | The evaluation can exercise both roles.                                                    |
| Q9 · Sessions                        | Use database-backed password sessions for the evaluation.                                                 | The server can revoke sessions.                                                            |
| Q10 · Hosting                        | Use Azure Container Apps Consumption and Flexible Server with TLS and firewall rules.                     | Web and worker can be released independently.                                              |
| Q11 · Position access                | Allow authenticated Consultants and Managers to collaborate.                                              | Record the Position creator and enforce Manager-only permissions.                          |
| Q12 · Cover letters                  | Generate reports only from CVs.                                                                           | Ask for a replacement CV when a document is rejected.                                      |
| Q13 · Stack                          | Use Next.js and a shared FastAPI/Python backend and worker codebase.                                      | UI and API use one browser origin.                                                         |
| Q14 · Regeneration                   | Snapshot inputs and promote successful artifacts in generation order.                                     | Older jobs cannot replace newer successful reports.                                        |
| Q15 · Tests                          | Combine stubbed API integration tests with focused synthetic fixtures.                                    | CI uses zero Azure OpenAI tokens.                                                          |
| Q16 · Report filenames               | Use `CandidateName_JobTitle_Fabrikam.docx`.                                                               | Individual downloads identify the Candidate and job title.                                 |
| Q18 · Mixed CV batches               | Accept valid PDFs and report file errors in the same response.                                            | Accepted reports progress while the Consultant corrects rejected files.                    |
| Q18 · Replacement CVs                | Save the revision and start a new report when the Consultant selects **Generate again**.                  | The new job uses the saved CV and the active template.                                     |
| Q19 · Template changes before upload | Resolve the active template when the batch is queued.                                                     | An activation applies to newly queued work.                                                |
| Q20 · Template review                | Let Managers choose among validated Word targets for ambiguous fields in the portal.                      | A Manager can resolve a supported ambiguity without uploading again.                       |
| Q22 · Request deduplication          | Keep request keys for 24 hours for Position creation, CV and template uploads, and regeneration.          | A repeated submission returns the original IDs without creating duplicate records or jobs. |
| Q22 · Worker claims                  | Assign a new claim token when the worker starts an attempt.                                               | Late results from a superseded attempt cannot change the job or its output.                |
| Q23 · Model budget                   | Share 9,000 estimated tokens per rolling 60 seconds across template analysis and CV extraction.           | The worker defers a call until the shared window has capacity.                             |
| Q23 · Job replay                     | Replay the pipeline from its original inputs after an interruption or a scheduled retry.                  | A previously completed call can repeat and uses another token reservation.                 |
| Q23 · Shared model pause             | Apply Azure OpenAI's `Retry-After` minimum to both workflows.                                             | Both workflows wait through a restart. Each job keeps its own retry schedule.              |
| CV processing limits                 | Accept up to 10 pages per PDF and require each model request to fit the token budget.                     | A dense document within the page limit may still need a shorter replacement.               |
| Assignment and report date           | Pin the Position values and UTC generation date when queuing the report.                                  | A retry retains the same client, target role, and report date.                             |
| Evidence in employment lists         | Keep each role’s responsibilities with that role and require separate evidence for a company description. | A candidate’s achievements cannot supply an unsupported description of the employer.       |
