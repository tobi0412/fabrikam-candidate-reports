# Fabrikam Candidate Reports

Fabrikam Candidate Reports is designed to turn candidate PDFs into editable Word reports using Fabrikam’s own template. Consultants prepare a whole shortlist from one Position and finish each report in Word. Managers can review, activate, and roll back template versions as the firm changes its reporting format.

**Project status**

The application runs locally. The hosted demo is planned. The product specification records the user stories. The implementation specification defines the work packages. The contracts define the Python interfaces, HTTP routes, and synthetic fixture outputs. [Product specification](SPEC.md) · [Implementation specification](docs/implementation.md) · [Implementation contracts](docs/contracts.md) · [Decision log](DECISIONS.md)

## Reporting workflow

1. A Manager uploads Fabrikam’s Word template, reviews how the system interpreted it, and resolves supported field ambiguities in the portal before confirming and activating the version.
2. A Consultant creates a Position with its job title and hiring company, chooses which missing fields to follow up on, and uploads the candidate PDFs.
3. Each accepted PDF gets its own report and progress. The Consultant can correct and resubmit rejected files while the accepted reports run. When a report is ready, the Consultant downloads it and finishes it in Word.
4. The Consultant can upload a revised CV on the same Candidate, then select **Generate again**. The most recent successful report remains downloadable through a pending or failed rerun.

Managers can also delete Positions and Candidate data. Pending Fabrikam feedback, the prototype pins one template version per Position when the first generation is requested.

## Architecture

| Component      | Responsibility                                                                                                                                           |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Next.js web UI | Sign-in, Position and Candidate workflows, report status and downloads, and Manager template review. Use strict TypeScript.                              |
| FastAPI        | Enforce authenticated roles and the 15 MiB per-file upload limit. Save records, enqueue jobs, and serve downloads. Use Python 3.12+ and Pydantic v2.     |
| Python worker  | Interpret templates, run evidence-backed extraction, and render reports. One active worker owns the shared Azure OpenAI quota.                           |
| PostgreSQL     | Store Positions, Candidates, CV revisions, templates, report jobs and artifacts, sessions, and the durable queue.                                        |
| Azure OpenAI   | Propose a mapping for each template and extract the data its approved mapping requests. Apply a shared 9,000 TPM budget and retry HTTP 429 with backoff. |

The web UI and API share one origin. The API and worker share validation and business rules, and run as separate processes. Each report generation records its exact source revision, template version, and missing-field settings. Generation modifies a copy of the original Word file, preserving formatting and fixed text. Values sourced from CVs carry evidence. The worker uses layout-aware text first and sends page images only when the text fails quality checks.

## Local setup

Install Node.js, uv, and PostgreSQL. Set `DATABASE_URL` in the ignored `.env` file for a local database. Use the provisioned Azure OpenAI settings for actual model calls.

From the repository root, install the dependencies, apply the schema, and provision two named accounts. The account command prompts for a password. For scripted setup, use `--password-env VARIABLE`.

```sh
uv sync --python 3.12
uv run python -m fabrikam.migrations
uv run python -m fabrikam.accounts demo-manager Manager
uv run python -m fabrikam.accounts demo-consultant Consultant
npm --prefix web ci
```

Start each process in its own terminal from the repository root.

```sh
uv run uvicorn fabrikam.api.app:app --host 127.0.0.1 --port 8000 --no-access-log
uv run python -m fabrikam.worker
npm --prefix web run dev
```

Open http://localhost:3000 to sign in. If you use a different browser origin, set `PORTAL_ORIGIN` on the API to its exact scheme, host, and port. For hosted HTTPS, set `PORTAL_SECURE_COOKIE=1`. Next.js connects to `http://127.0.0.1:8000` by default. Set `API_UPSTREAM` on the Next.js process to change that address.

Set `FABRIKAM_MODEL_PROVIDER` to a server-side `module:factory` for a stub model. The worker calls the factory without arguments and uses the integrated Word and extraction engines. Generate the API specification with `uv run python -m fabrikam.api.openapi`.

The server configuration is described in [.env.example](.env.example).

| Variable                  | Purpose                                                                                                             |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `AZURE_OPENAI_ENDPOINT`   | Provisioned Azure OpenAI endpoint.                                                                                  |
| `AZURE_OPENAI_DEPLOYMENT` | Deployment name supplied for the challenge.                                                                         |
| `AZURE_OPENAI_API_KEY`    | Server-side model credential.                                                                                       |
| `DATABASE_URL`            | PostgreSQL connection string. Replace the password placeholder in the local example with your development password. |

Store local credentials in `.env` and keep it outside version control. Keep CVs, extracted evidence, and generated Word reports out of logs. Keep reference materials local.

## Deployment and release plan

The hosted evaluation will use Azure Container Apps on the Consumption workload profile, with one HTTPS web/API app and a separate worker app whose ingress is disabled. Azure Database for PostgreSQL Flexible Server will use a firewall allowlist for Container Apps outbound IPs and a connection configured with `sslmode=require`. The worker that holds the PostgreSQL advisory lock can start model calls. Claim tokens guard attempt writes after a worker takes over.

The release runbook will cover building the images, applying schema migrations, deploying both apps, and verifying sign-in, role enforcement, and a generated Word download. It will also cover updating the database allowlist when outbound IPs change and rolling back a bad release. Hosted credentials will use server-side Azure secret references. The demo targets $0 out of pocket within eligible grants or credits. [Azure Consumption pricing](https://azure.microsoft.com/en-us/pricing/details/container-apps/) · [Azure free offers](https://azure.microsoft.com/en-us/pricing/purchase-options/azure-account)

## Verification plan

- Run `uv run pytest` against a dedicated PostgreSQL database with stubbed Azure OpenAI. Set `PORTAL_TEST_DATABASE_URL` to use a different database from `DATABASE_URL`. Cover the Consultant and Manager flows, upload and regeneration, queue retries, stale job completion, and Word downloads.
- Use the shared synthetic fixtures for unit, API, and document fidelity tests. Check Word formatting, nested career blocks, evidence, missing fields, and a field introduced by template revision. [Synthetic fixtures and expected results](docs/contracts.md#synthetic-fixtures-and-expected-results)
- Run `npm --prefix web run typecheck` and `npm --prefix web run build`. Install the Playwright Chromium browser with `npx --prefix web playwright install chromium`, then run `npm --prefix web test`.
- Use the six supplied PDFs for local manual and demo verification. Keep them out of automated test fixtures and version control.

## Decision log

The [full log](DECISIONS.md) records the decision or fallback and its consequence. It also lists the wording of the questions awaiting Fabrikam’s confirmation.

| Question                             | Adopted decision or prototype fallback                                                            | Effect on the prototype                                                                    |
| ------------------------------------ | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Q1 · Missing fields                  | **Pending.** Omit missing lines by default. Offer a Position checklist.                           | Keep checked labels blank for Word follow-up.                                              |
| Q2 · Template changes                | **Pending.** Pin the active version at first generation.                                          | Each in-progress shortlist keeps the same layout.                                          |
| Q3 · Word prompts                    | Preserve the Comments section as authored in each template.                                       | Consultants can overwrite or clear any prompt in Word.                                     |
| Q4 · Word rendering                  | Review the model’s template mapping and deterministically patch a copy of the original Word file. | Template changes can introduce new fields without a code release.                          |
| Q5 · PDF extraction                  | Prefer layout-aware text, use selective image fallback, and require evidence.                     | Unsupported fields stay missing.                                                           |
| Q6 · Rate limit                      | Use the durable queue, shared token budget, and 429 backoff.                                      | Users can see queued and retrying work.                                                    |
| Q7 · Persistence                     | Store records, files, and jobs in PostgreSQL. Apply a per-file upload limit.                      | An upload and its queued work can be saved together.                                       |
| Q8 · Identity                        | **Pending.** Pre-seed named demo accounts with explicit roles.                                    | The evaluation can exercise both roles.                                                    |
| Q9 · Sessions                        | Use app-managed sign-in and PostgreSQL-backed sessions.                                           | The server can revoke sessions.                                                            |
| Q10 · Hosting                        | Use Azure Container Apps Consumption and Flexible Server with TLS and firewall rules.             | Web and worker can be released independently.                                              |
| Q11 · Position access                | **Pending.** Allow all authenticated Consultants and Managers to collaborate.                     | Store creator identity if Fabrikam later requires isolation.                               |
| Q12 · Cover letters                  | **Pending.** Generate partial reports with a warning.                                             | Consultants can replace the PDF on the existing Candidate.                                 |
| Q13 · Stack                          | Use Next.js and a shared FastAPI/Python backend and worker codebase.                              | UI and API use one browser origin.                                                         |
| Q14 · Regeneration                   | Snapshot inputs and promote successful artifacts in generation order.                             | Older jobs cannot replace newer successful reports.                                        |
| Q15 · Tests                          | Combine stubbed API integration tests with focused synthetic fixtures.                            | CI uses zero Azure OpenAI tokens.                                                          |
| Q16 · Report filenames               | **Pending.** Use `CandidateName_JobTitle_Fabrikam.docx`.                                          | Individual downloads identify the Candidate and job title.                                 |
| Q18 · Mixed CV batches               | Accept valid PDFs and report file errors in the same response.                                    | Accepted reports progress while the Consultant corrects rejected files.                    |
| Q18 · Replacement CVs                | Save the revision and start a new report when the Consultant selects **Generate again**.          | The Consultant can adjust Position settings before generating again.                       |
| Q19 · Template changes before upload | Refresh a stale checklist before accepting edits or a batch.                                      | The Consultant reviews current fields before reports are queued.                           |
| Q20 · Template review                | Let Managers choose among validated Word targets for ambiguous fields in the portal.              | A Manager can resolve a supported ambiguity without uploading again.                       |
| Q22 · Request deduplication          | Keep request keys for 24 hours for Position creation, CV and template uploads, and regeneration.  | A repeated submission returns the original IDs without creating duplicate records or jobs. |
| Q22 · Worker claims                  | Assign a new claim token when the worker starts an attempt.                                       | Late results from a superseded attempt cannot change the job or its output.                |
| Q23 · Model budget                   | Share 9,000 estimated tokens per rolling 60 seconds across template analysis and CV extraction.   | The worker defers a call until the shared window has capacity.                             |
| Q23 · Job replay                     | Replay the pipeline from its original inputs after an interruption or a scheduled retry.          | A previously completed call can repeat and uses another token reservation.                 |
| Q23 · Shared model pause             | Apply Azure OpenAI's `Retry-After` minimum to both workflows.                                     | Both workflows wait through a restart. Each job keeps its own retry schedule.              |
