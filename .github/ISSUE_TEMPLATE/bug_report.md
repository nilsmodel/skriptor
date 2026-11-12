---
name: Bug report
about: Something in Skriptor does not work as documented
title: ""
labels: bug
assignees: ""
---

<!--
Security vulnerabilities: do NOT report them here — see SECURITY.md
("Report a vulnerability" on the Security tab).

Never paste secrets. Redact HF_TOKEN, passwords, client secrets, cookies and
real hostnames from logs and config (use your-host.example).
-->

## What happened?

## What did you expect instead?

## Steps to reproduce

1.
2.
3.

## Environment

- Skriptor version / commit: <!-- e.g. 0.2.0 or `git rev-parse --short HEAD` -->
- `COMPOSE_PROFILES`: <!-- e.g. cpu,keycloak or gpu,keycloak -->
- Deployment: <!-- multi-host (own hostnames) or subpath (behind an outer proxy) -->
- `STORAGE_PROXY_MODE` / `ENVIRONMENT`: <!-- true|false / dev|prod -->
- Host / hardware: <!-- e.g. macOS Apple Silicon (CPU), Linux + NVIDIA GPU, DGX Spark -->
- Sign-in: <!-- local account / bundled Keycloak / external Keycloak -->
- Browser (UI issues only):

## Logs

<!-- Relevant, redacted output of `make logs S=api` or `make logs S=worker`. -->

```text

```
