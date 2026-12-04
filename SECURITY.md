# Security Policy

Skriptor stores audio recordings, transcripts and user accounts, so security
reports are very welcome. Thank you for helping to keep Skriptor and the people
who operate it safe.

## Supported versions

Security fixes are made for the latest release line only.

| Version | Supported |
|---|---|
| 0.2.x | Yes |
| < 0.2 | No |

Please check that the issue still exists on the latest release or on `main`
before reporting it.

## Reporting a vulnerability

**Please do not report security vulnerabilities through public GitHub issues,
pull requests or discussions.**

Use **GitHub Private Vulnerability Reporting**:

1. Open this repository on GitHub and select the **Security** tab (labelled
   *Security and quality* in the current GitHub UI).
2. Click **Report a vulnerability**, complete the form and submit it.

The report is visible only to you and the maintainers. GitHub turns it into a
private draft advisory in which we can discuss the issue with you and, if
helpful, work on a fix in a temporary private fork.

Helpful details to include:

- the affected version or commit and the deployment mode (multi-host or
  subpath; Compose profiles such as `cpu`, `gpu`, `keycloak`);
- the affected component (API / BFF, worker, frontend, Caddy, Compose,
  Keycloak realm, Dockerfiles, scripts);
- steps to reproduce or a proof of concept, and the impact you observed;
- any suggested fix or mitigation.

Please do **not** include real personal data, recordings, transcripts,
credentials or tokens in a report; redact them or use synthetic data.

## What to expect

Skriptor is a small project. These are targets, not guarantees:

| Step | Target |
|---|---|
| Acknowledgement of your report | within 5 business days |
| Initial assessment (validity, severity) | within 10 business days |
| Fix or mitigation for confirmed critical / high issues | within 30 days |
| Coordinated public disclosure | when the fix is released, at the latest 90 days after the report unless agreed otherwise |

We will keep you informed about progress, publish a GitHub Security Advisory
(with a CVE where appropriate) together with the fixed release, and credit you
in the advisory unless you prefer to stay anonymous.

## Scope

In scope is the code and configuration in this repository, for example:

- the FastAPI backend (BFF) and the Celery worker (`backend/`);
- the React SPA (`frontend/`);
- the shipped Caddy, Docker Compose, Keycloak realm, Redis and observability
  configuration, the Dockerfiles and the scripts in `scripts/`.

Typical examples: authentication or authorization bypass, session, CSRF or
OIDC flaws, access to other users' jobs or transcripts, injection, SSRF, path
traversal, secret leakage, and insecure defaults in the shipped configuration.

Out of scope:

- vulnerabilities in upstream projects and images (e.g. WhisperX, PyTorch,
  PostgreSQL, Redis, MinIO, Caddy, Keycloak, the NVIDIA NGC base image) —
  please report those upstream, but do tell us if the way Skriptor uses or
  configures them makes an issue exploitable;
- deployments that deviate from the documented configuration (e.g. weak
  operator-chosen secrets, `ENVIRONMENT=dev` in production, internal services
  exposed to the internet);
- volumetric denial of service, spam, social engineering and physical attacks;
- scanner output or missing best-practice headers without demonstrated impact.

## Safe harbour

We will not pursue or support legal action against anyone who researches and
reports a vulnerability in good faith and in line with this policy: test only
against instances you own or are explicitly authorized to test, avoid privacy
violations, data destruction and service disruption, stop once you have
demonstrated the issue, and give us reasonable time to fix it before any
public disclosure.

## Security design

The security concept (authentication, sessions, authorization, hardening and
network segmentation; in German) is documented in
[docs/SECURITY.md](docs/SECURITY.md). What personal data Skriptor stores, where,
and when it is deleted is described for operators in
[docs/DATENSCHUTZ.md](docs/DATENSCHUTZ.md) (in German; not legal advice).
