# Publishing agenttrace to PyPI

Status: package metadata is complete and the sdist + wheel build
clean and install from the built wheel (verified 2026-12-14). The
upload itself needs Andrew's PyPI account — an API token scoped to
the `agenttrace` project — which Muse does not hold.

## One-time setup (Andrew)

1. Create the PyPI account / project and an API token at
   https://pypi.org/manage/account/token/ (scope: project
   `agenttrace` once it exists; the first upload can use an
   account-scoped token, then replace it with a project-scoped
   one).
2. Hand the token to Muse through the secure vault flow — never
   paste it into chat or commit it.

## Upload (Muse, once the token exists)

```sh
cd agent-trace
.venv/bin/python -m pip install --upgrade build twine
.venv/bin/python -m build            # dist/agenttrace-0.1.0.tar.gz + .whl
.venv/bin/python -m twine check dist/*
TWINE_USERNAME=__token__ TWINE_PASSWORD=<token from vault> \
    .venv/bin/python -m twine upload dist/*
```

## After the first upload

- `pip install agenttrace` works from any machine; the README
  quickstart switches from the PYTHONPATH form to the pip form.
- Replace the account-scoped token with a project-scoped one.
- Bump `version` in pyproject.toml for every subsequent release;
  PyPI never accepts a re-upload of the same version.
