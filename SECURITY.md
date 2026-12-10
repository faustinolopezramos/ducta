# Security Policy

## Reporting a vulnerability

**Please do not open a public issue for a security problem.**

Report it privately through
[GitHub Security Advisories](https://github.com/faustinolopezramos/ducta/security/advisories/new),
or by email to <faustinolopezramos@gmail.com> with `SECURITY` in the subject.

Useful things to include, as far as you have them: the affected version, the
extras installed (`spark`, `mlops`, …), and
the smallest reproduction you can manage. A proof-of-concept helps but is not
required — a clear description of the flaw is enough to start.

**What to expect.** Ducta is maintained by one person, so acknowledgement
within 5 working days and an assessment within 15. If a fix is warranted it
ships in a patch release with the issue described in the
[CHANGELOG](CHANGELOG.md). Reporters are credited by name unless they ask not
to be.

## Supported versions

Ducta is **alpha**. Only the latest release receives security fixes; there are
no backports to earlier versions.

| Version | Supported |
|---|---|
| 0.4.x | ✅ once released (not yet on PyPI) |
| 0.3.1 | ✅ until 0.4.0 is released |
| 0.3.0 | ❌ — upgrade to 0.3.1: 0.3.0's API server lets any signed-in account (a `viewer`) run code in the server process through `POST /api/projects/{id}/quality/failing-rows`, and so sign itself an admin token. |
| ≤ 0.2.x | ❌ — upgrade: the same flaw as 0.3.0. |

## Threat model

It matters which of these you are running, because they have very different
exposure.

**The CLI and the engine** (`ducta start`, `ducta certify`, the `core`,
`gate`, `check`, `stream`, `mlrun`, `setting` modules) run *your* configuration
and *your* Python on *your* machine. Configuration is code here: a pipeline's
nodes point at Python functions and business rules are evaluated expressions.
Ducta does not sandbox any of that, and is not trying to. **Treat a Ducta project directory with exactly the trust you
would give a repository of Python scripts** — because that is what it is.

**The web app and its API** are the separate ducta-server package since 0.4.0, and the
security boundary that serves other people. Report their vulnerabilities to
ducta-server; its `SECURITY.md` has its threat model and production checklist.

### In scope

- Path traversal out of the project or workspace root.
- Injection into the JDBC gateway.
- Bypassing the SQL sanitizer (`ducta.gate.sql`) or the business-rule
  expression validator (`ducta.check.checks.business`).
- Certificate forgery against a *signed* certificate — see below.
- Credentials leaking into logs, argv, certificates, or error messages.
- Anything in the engine that ducta-server relies on for a boundary (redaction,
  governance helpers, the certificate signature).

### Out of scope

- **Arbitrary code execution through project configuration.** A node's
  `module`/`function` and a Python business rule execute by design, in the run's
  own process. This is the documented model, not a vulnerability.
- **Forging an unsigned run certificate.** `certificate_hash` is a keyless
  SHA-256: it detects corruption, not a motivated editor, who can recompute it.
  Set `DUCTA_CERTIFICATE_KEY` for tamper-evidence — a forgery against a signed
  certificate *is* in scope.
- Findings that require an attacker to already have local filesystem or
  process access on the host.
- Vulnerabilities in dependencies with no Ducta-specific exploit path. Report
  those upstream; tell us if Ducta's usage makes them exploitable.
