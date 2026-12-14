# Generated regression tests

Written by `qa-scout` for every **confirmed** finding (`--format cypress` or `--format playwright`).
They are ordinary tests: review them, rename them, and move them into your suite.

The files committed here were generated from `eval/fixtures/reference_findings.json` (one reference
finding per planted bug in the demo shop). `eval/verify_generated_tests.py` checks that every one of
them **fails on the buggy shop and passes on the fixed shop**.

```bash
npm install
# Playwright: logs in once per role in a setup project and reuses storageState
BASE_URL=http://127.0.0.1:5000 APP_USER_CUSTOMER=... APP_PASSWORD_CUSTOMER=... npx playwright test
# Cypress: cy.loginAs(role) wraps cy.session so each role logs in once
BASE_URL=http://127.0.0.1:5000 APP_USER_CUSTOMER=... APP_PASSWORD_CUSTOMER=... npx cypress run
```
