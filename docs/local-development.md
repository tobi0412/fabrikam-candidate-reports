# Run the portal without Docker

Run these commands from the repository root.

Install Node.js, uv, and PostgreSQL. If you need an `.env` file, copy `.env.example`. Set the database password in `DATABASE_URL` and configure a [model provider](#model-provider).

Start PostgreSQL. For Homebrew PostgreSQL 17, run `brew services start postgresql@17`.

From the repository root, install dependencies and initialize the local database.

```sh
uv sync --python 3.12
uv run python -m fabrikam.local_db
npm --prefix web ci
```

The setup command waits for PostgreSQL, creates the role and database from `DATABASE_URL` if they are missing, and applies migrations. Run it again after pulling new migrations. It preserves existing passwords and data.

The command connects as your OS user through a local PostgreSQL socket in `/tmp` by default. Set `PGUSER` for a different PostgreSQL administrator or `PGHOST` for a different socket directory. If you have already provisioned the role and database and only need to apply migrations, run `uv run python -m fabrikam.migrations`.

Create local sign-in accounts. The account command prompts for a password and resets the password if the username exists. For scripted setup, use `--password-env VARIABLE`.

```sh
uv run python -m fabrikam.accounts demo-manager Manager
uv run python -m fabrikam.accounts demo-consultant Consultant
```

Start each process in its own terminal from the repository root.

```sh
uv run uvicorn fabrikam.api.app:app --host 127.0.0.1 --port 8000 --no-access-log
uv run python -m fabrikam.worker
npm --prefix web run dev
```

Open http://localhost:3000 to sign in. If you use a different browser origin, set `PORTAL_ORIGIN` on the API to its exact scheme, host, and port. Next.js connects to `http://127.0.0.1:8000` by default. Set `API_UPSTREAM` on the Next.js process to change that address.

Generate the API specification with `uv run python -m fabrikam.api.openapi`.

## Model provider

Set the provider and its credentials in `.env` for either Docker Compose or native development.

| Provider     | `FABRIKAM_MODEL_PROVIDER` | Settings                                                                       |
| ------------ | ------------------------- | ------------------------------------------------------------------------------ |
| Azure OpenAI | `azure` or unset          | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and `AZURE_OPENAI_API_KEY` |
| OpenAI       | `openai`                  | `OPENAI_MODEL` and `OPENAI_API_KEY`                                            |

For OpenAI, use a model ID that supports Chat Completions, image input, JSON mode, and function calling. For Azure OpenAI, use your deployment name and Azure resource key. [OpenAI model catalog](https://developers.openai.com/api/docs/models) · [Azure and OpenAI configuration](https://learn.microsoft.com/en-us/azure/developer/ai/how-to/switching-endpoints)

Set `FABRIKAM_MODEL_PROVIDER` to a server-side `module:factory` to inject a stub or another provider in a native worker. The worker calls the factory without arguments.

Select Azure OpenAI to reproduce the recorded live evaluations. [Evaluation commands](../evals/README.md)
