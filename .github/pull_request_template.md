<!-- Thanks for contributing! See CONTRIBUTING.md. Suspected vulnerabilities:
     report privately first (SECURITY.md), do not open a public PR. -->

## What and why

<!-- Summary of the change and the motivation. -->

Closes #

## Impact

- [ ] Security-relevant (auth, sessions, CSRF, uploads, headers): the guarantees in `docs/SECURITY.md` still hold
- [ ] Data model changed: Alembic migration included
- [ ] Configuration changed: `.env.example` / `.env.subpath.example` and docs updated
- [ ] Existing installs need a redeploy or migration step (described below)

## Checklist

- [ ] Backend: `ruff check app tests`, `ruff format --check app tests` and `pytest` pass; tests added for security-critical logic
- [ ] Frontend: `npm run typecheck`, `npm test` and `npm run build` pass
- [ ] `make config` renders all Compose profiles
- [ ] No secrets, tokens or real hostnames in the diff (use `your-host.example` / `example.com`)
