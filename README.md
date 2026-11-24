# Fabrikam Candidate Reports

Fabrikam consultants prepare one editable Word report per candidate on a shortlist. They upload CVs under a Position, download the reports, and finish their assessments in Word. Managers decide which Word template the firm uses. Changing the template can change both the layout and the fields the system extracts.

[Open the hosted portal](https://fabrikam-portal.yellowplant-66616ee6.eastus.azurecontainerapps.io) · [Run locally](#start-with-docker-compose) · [Architecture](#architecture) · [Decision log](#decision-log)

Sign in to the hosted portal with your assigned Manager or Consultant account. The example passwords in the repository are for local use.

## Reporting workflow

```mermaid
flowchart TD
    Draft["Manager uploads and reviews a Word template"] --> Active["Confirm the version, then activate it"]
    Position["Consultant creates a Position"] --> Batch["Upload candidate PDFs"]
    Batch --> Job["Queue a report per accepted PDF"]
    Active -.->|Template in use| Job
    Job --> Check{"Does the PDF contain a CV?"}
    Check -->|Yes| Word["Extract the mapped fields and fill the Word report"]
    Word --> Download["Download and finish in Word"]
    Check -->|No| Replace["Replace the PDF on the same Candidate"]
    Replace -->|Generate again| Job
```

Each Position supplies the job title and hiring company. Candidates in a batch have separate statuses. If a Consultant replaces a CV, the previous successful report stays available until a newer report succeeds.

In **Templates → Drafts**, a Manager can correct a proposed field location or cancel the draft. Confirmation adds a version to **Version history**. Activating a version changes the template for the next generation request across all Positions. A Manager can also reactivate an earlier version.

## Architecture

```mermaid
flowchart TD
    Browser["Browser"] -->|HTTPS in Azure| Web["Next.js portal"]
    Web -->|Forward API requests| API["FastAPI"]
    API -->|Uploads and jobs| DB[("PostgreSQL")]
    DB -->|Status and downloads| API
    DB -->|Queued jobs and inputs| Worker["Python worker"]
    Worker -->|Progress and reports| DB
    Worker -->|Template analysis and CV extraction| Model["Azure OpenAI"]
```

The browser uses one origin for the portal and API. FastAPI checks the session and role on protected requests. Both roles can work on shared Positions. Only Managers can administer templates or delete Positions and candidate data. The worker holds the model credential.

**Word formatting.** The model proposes a mapping between fields and locations in the uploaded Word document. Once a Manager approves it, the renderer fills a copy of the original. That keeps fixed wording, styles, and layout under Fabrikam's control. Repeated table rows are a case worth checking in the sample preview.

**CV evidence.** The worker identifies the CV portion of a PDF before extracting the fields in the mapping. This matters when a PDF also contains a cover letter. The extractor handles lists within lists, such as roles under an employer, and requires evidence for CV facts. It uses page images when the extracted text is inadequate.

**Jobs and storage.** PostgreSQL holds uploads, jobs, and completed reports. The API can save a CV revision and queue its generation in one transaction. Each job keeps the revision, template version, and Position details it started with, so a retry uses the same inputs. Report history adds to database and backup storage.

**Shared model quota.** One worker at a time holds the PostgreSQL advisory lock. It reserves tokens before a call and backs off on HTTP 429. A long batch can delay template analysis, and replaying an interrupted job can consume tokens again.

## CV processing limits

Each PDF can be up to 10 pages and 15 MiB. The worker budgets 9,000 of the Azure deployment's 10,000 tokens per rolling minute. Each request must fit its prompt, document text or images, and response allowance within that budget. A dense CV can exceed the token budget even within the page limit. If that happens, upload a shorter CV and select **Generate again**.

## Local setup

### Start with Docker Compose

1. Start Docker Desktop and wait for the engine to run. On Linux, you can also use a running Docker Engine with the Compose plugin. Check that `docker info` connects and `docker compose version` prints a version.
2. From the repository root, create the local configuration if you do not already have a `.env` file.

   ```sh
   cp -n .env.example .env
   ```

3. Edit `.env`. For a new database, set `LOCAL_DB_PASSWORD` and keep it for the lifetime of the volume. The example includes local sign-in accounts in `LOCAL_MANAGER_ACCOUNTS` and `LOCAL_CONSULTANT_ACCOUNTS`. For template analysis and report generation, fill in `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and `AZURE_OPENAI_API_KEY` with your provisioned Azure values.
4. Build and start the full stack, then check its status.

   ```sh
   docker compose up --build -d
   docker compose ps -a
   ```

   Expect `db` to be healthy and `api`, `web`, and `worker` to be running. The one-time `setup` service applies migrations, provisions accounts, and exits with code 0.

5. Open the [local portal](http://localhost:3000). Sign in as a Manager, upload a Word template, review it, then confirm and activate it. Sign in as a Consultant, create a Position, upload a CV, and download the report when it is ready.

To explore the portal before configuring Azure, run `docker compose up --build -d web`. Once you add the Azure settings, run `docker compose up -d worker` to enable generation. To stop the stack and keep the database, run `docker compose down`.

Keep credentials outside version control and candidate material out of logs. [Native development guide](docs/local-development.md)

## Azure deployment and releases

Azure Container Apps runs the HTTPS portal and API together. A separate worker has ingress disabled. Both connect to PostgreSQL Flexible Server over TLS through an IP allowlist. The evaluation uses database-backed password sessions. Container Apps supplies the model endpoint and key to the worker on the server side. The portal can scale to zero. Budget for the polling worker, database storage, and backups between demos.

1. Build the web and backend images from the same commit, push them to the private registry, and record their digests.
2. Apply migrations with the release backend image. If the previous release cannot use the new schema, stop both apps before migrating.
3. Deploy the image digests with the [hosted deployment runbook](docs/release.md#redeploy-the-hosted-evaluation). Verify Manager access to templates, Consultant denial on the same endpoint, and a synthetic report download.
4. For rollback, restore the previous image pair if the schema is compatible. An incompatible schema requires database recovery as well. [Release and rollback procedures](docs/release.md)

## Verification plan

- Set `PORTAL_TEST_DATABASE_URL` to a dedicated test database, then run `uv run pytest`. The integration tests use PostgreSQL and a stub model.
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

Fabrikam agreed to one missing-field rule per field, the active template for each new generation, and reports only for CVs. It delegated sign-in, Position access, and filenames. The first table records those six answers and their consequences. Per-Position missing-field settings remain open. [Full decision history](DECISIONS.md)

### Client clarifications

| Question               | Delivery decision                                            | Effect                                                                                               |
| ---------------------- | ------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------- |
| Q1 · Missing fields    | Use a fixed rule per field in the approved mapping.          | Remove a standalone missing line when safe. Otherwise blank the value and keep the surrounding text. |
| Q2 · Template changes  | Use the active version at every generation request.          | New work uses the current template across all Positions.                                             |
| Q8 · Identity          | Provision named Consultant and Manager accounts.             | The evaluation can exercise both roles.                                                              |
| Q11 · Position access  | Allow authenticated Consultants and Managers to collaborate. | Record the Position creator and enforce Manager-only permissions.                                    |
| Q12 · Cover letters    | Generate reports only from CVs.                              | Ask for a replacement CV when a document is rejected.                                                |
| Q16 · Report filenames | Use `CandidateName_JobTitle_Fabrikam.docx`.                  | Individual downloads identify the Candidate and job title.                                           |

### Delivery assumptions and engineering decisions

| Question                             | Delivery decision                                                                                         | Effect                                                                                     |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Q3 · Word prompts                    | Preserve the Comments section as authored in each template.                                               | Consultants can overwrite or clear any prompt in Word.                                     |
| Q4 · Word rendering                  | Review the model’s template mapping and deterministically patch a copy of the original Word file.         | Template changes can introduce new fields without a code release.                          |
| Q5 · PDF extraction                  | Prefer layout-aware text, use selective image fallback, and require evidence.                             | Unsupported fields stay missing.                                                           |
| Q6 · Rate limit                      | Use the durable queue, shared token budget, and 429 backoff.                                              | Users can see queued and retrying work.                                                    |
| Q7 · Persistence                     | Store records, files, and jobs in PostgreSQL. Apply a per-file upload limit.                              | An upload and its queued work can be saved together.                                       |
| Q9 · Sessions                        | Use database-backed password sessions for the evaluation.                                                 | The server can revoke sessions.                                                            |
| Q10 · Hosting                        | Use Azure Container Apps Consumption and Flexible Server with TLS and firewall rules.                     | Web and worker can be released independently.                                              |
| Q13 · Stack                          | Use Next.js and a shared FastAPI/Python backend and worker codebase.                                      | UI and API use one browser origin.                                                         |
| Q14 · Regeneration                   | Snapshot inputs and promote successful artifacts in generation order.                                     | Older jobs cannot replace newer successful reports.                                        |
| Q15 · Tests                          | Combine stubbed API integration tests with focused synthetic fixtures.                                    | The automated suite can run without a model credential.                                    |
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
