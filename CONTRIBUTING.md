# Contributing

Pre-release, single-maintainer project. Contributions happen through
short-lived branches from `main`, one concern per branch, with the gates
below green before merge.

## Workflow

1. Branch: `feat/<short-name>`, `fix/<short-name>`, or `docs/<short-name>`.
2. Implement against the contracts in `docs/SPEC-motor.md`; if a change
   alters a contract, update the spec in the same branch.
3. Run the gates:

   ```sh
   blood check .
   blood test
   blood lint .
   ```

4. Open a pull request describing: what changed, which DSH behavior it
   matches (link the upstream file), and benchmark impact if performance
   relevant (before/after on the same machine).

## Rules of the road

- New behavior lands on documented extension points first; edits to the
  agent loop itself need a spec note and benchmark evidence.
- Model-visible behavior must be reconstructable from the session log:
  if the model can see it, the log must record it.
- Misconfiguration fails loud at load, never silently defaults.
- No secrets in commits, ever. API keys come from the environment.
- Performance claims require `benchmarks/` numbers on named hardware,
  never a screenshot of someone else's run.
