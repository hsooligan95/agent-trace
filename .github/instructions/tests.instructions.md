---
applyTo: "**/tests/**,**/test/**"
---

# Test-writing rules for this repo

- Run the repo's real test command (see muse-instructions.md) and
  report the actual result; never describe a change as done on a red
  or unrun suite.
- Match the existing tests' framework, layout, and fixtures; extend
  them rather than introducing a parallel style.
- Tests pin documented behavior and invariants. Never weaken an
  assertion to make a test pass.
- Deterministic and offline: no network, no API keys, no unseeded
  randomness, no wall-clock dependence in assertions.
