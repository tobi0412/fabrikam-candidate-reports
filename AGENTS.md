# Repository Guidance

These rules apply to all AI workers and contributors in this repository.

## Commits and branches
- Use Conventional Commits with a concise scope when useful: `feat:`, `fix:`, `chore:`, `docs:`, or `test:`.
- Keep pull requests focused and use the worktree branch for the area being changed: `feat/docx-engine`, `feat/ai-extractor`, `feat/web-portal`, or `chore/azure-infra`.

## Security and privacy
- Treat candidate CVs as sensitive personally identifiable information (PII). Never log CV text.
- Never commit files from `.reference-materials/`.
- Keep Azure OpenAI credentials strictly on the server side; never expose them to clients.
- Enforce `Consultant` versus `Manager` role-based access control (RBAC) on every backend endpoint.

## Reliability and code standards
- Use Python 3.12 or newer, strict type hints, and Pydantic v2 models.
- Use TypeScript strict mode and do not use `any`.
- Handle Azure OpenAI's 10,000 TPM rate limit explicitly, including HTTP 429 exponential backoff and/or queueing.
- Add unit tests for all core logic.

## Documentation discipline
- Record every architectural assumption and requirement clarification in `DECISIONS.md`.
