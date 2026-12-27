# Security policy

## Reporting

This repository is private and pre-release. Report vulnerabilities by
opening a private issue to the maintainer (`marlonsena`) or, once the
repository is public, through GitHub private vulnerability reporting.
Do not attach real API keys, session files, or credential material to a
report.

## Known posture (read before running)

- Blood upstream states its cryptography and TLS are unaudited. Phase 1 of
  this project therefore routes provider HTTPS through the system `curl`
  subprocess, with secrets passed on stdin, never in argv. Native Blood TLS
  is opt-in only.
- Blood has no OS-level sandbox for child processes in this build. Agent
  tools (bash, subprocesses) run with your user privileges. Treat any
  workspace this engine opens as trusted code execution, the same as
  running a shell script from it.
- Never commit `.env` files, API keys, or session data. `.gitignore`
  covers the common cases; it is not a substitute for checking `git status`
  before committing.
