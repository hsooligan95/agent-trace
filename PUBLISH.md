# Publishing agenttrace-evidence to PyPI

The distribution name is `agenttrace-evidence` — the plain
`agenttrace` name on PyPI belongs to an unrelated project, so
nothing may be uploaded under it. The decision and its reasoning
are in [PYPI_NAME_DECISION.md](PYPI_NAME_DECISION.md). The import
package and the `agenttrace` / `agenttrace-run` commands keep the
`agenttrace` name; only the distribution name differs.

Status: package metadata is complete and the sdist + wheel build
clean and install from the built wheel (verified 2026-12-14 under
the pre-rename name; the rename is metadata-only). The upload
itself needs Andrew's PyPI account — an API token scoped to the
`agenttrace-evidence` project — which Muse does not hold.

## One-time setup (Andrew)

1. Create the PyPI account / project and an API token at
   https://pypi.org/manage/account/token/ (scope: project
   `agenttrace-evidence` once it exists; the first upload can use
   an account-scoped token, then replace it with a project-scoped
   one).
2. Hand the token to Muse through the secure vault flow — never
   paste it into chat or commit it.

## Upload (Muse, once the token exists)

```sh
cd agent-trace
.venv/bin/python -m pip install --upgrade build twine
.venv/bin/python -m build            # dist/agenttrace_evidence-0.1.0.tar.gz + .whl
.venv/bin/python -m twine check dist/*
TWINE_USERNAME=__token__ TWINE_PASSWORD=<token from vault> \
    .venv/bin/python -m twine upload dist/*
```

## After the first upload

- `pip install agenttrace-evidence` works from any machine; the
  README quickstart switches from the PYTHONPATH form to the pip
  form.
- Replace the account-scoped token with a project-scoped one.
- Bump `version` in pyproject.toml for every subsequent release;
  PyPI never accepts a re-upload of the same version.
