# qa-scout

**An AI agent that tests a web app the way a skilled manual tester would, including pages behind a
login, and turns what it finds into reproducible bug reports and ordinary Cypress or Playwright tests.**

![qa-scout demo: permissions run, report and generated test](docs/demo.gif)

*The GIF is a real `qa-scout permissions --no-llm` run on the bundled demo shop (no API key needed).*

---

## The problem

Three QA jobs eat hours and rarely leave anything reusable behind:

1. **Exploratory testing** of a new feature: trying happy paths, edge cases, bad input and boundary values.
2. **Permission checks**: can a customer open an admin-only page? Doing this by hand for every role and page is slow.
3. **Reproducing vague bug reports** like *"checkout total is wrong sometimes"*.

Even when someone finds a bug this way, it rarely becomes an automated test, so it comes back later.

qa-scout does these jobs with Claude driving a real browser. Each bug it finds is **confirmed by replay**
before it is reported, and becomes a normal regression test.

## Works with your existing suite

qa-scout **does not replace** your Cypress or Playwright suite.

| | Your regression suite | qa-scout |
|---|---|---|
| Purpose | Prove known behaviour still works | Find *new* bugs, check roles, reproduce vague reports |
| Speed | Fast, runs on every commit | Minutes per area, run on demand or nightly |
| Determinism | Deterministic | Exploration varies; **findings are verified deterministically** |
| Cost | Free to run | API cost per run (capped, shown in the report) |
| Output | Pass/fail | Bug reports **+ new tests for your suite** |

Every confirmed finding becomes a plain test in `tests/generated/`. It uses accessible locators and the
framework's standard login (`cy.session` / `storageState`), and it **fails while the bug exists and passes
once it is fixed**. Review it and move it into your suite like any other test. From then on, the bug is
covered by the fast, deterministic suite, not by the agent.

## How it works

```mermaid
flowchart LR
    subgraph Login
      ENV[Test credentials<br/>from env vars] --> L[login once per role]
      SSO[login-manual<br/>SSO / MFA by hand] --> S
      L --> S[(saved session<br/>storageState per role)]
    end
    S --> B[Browser for a role]
    subgraph Agent loop
      B -->|accessibility tree,<br/>test ids, screenshot| C{Claude}
      C -->|plan_tests| P[test ideas]
      C -->|navigate / click / fill| G[Safety guard<br/>allowed domains, dry-run,<br/>blocked payment/email URLs,<br/>step/time/cost budget]
      G --> B
      B --> O[Oracles<br/>5xx, JS errors,<br/>slow pages, alt text]
      C -->|report_bug + check| V
      O --> V[Replay in a fresh session<br/>and evaluate the check]
    end
    V -->|bug reproduced| F[Confirmed finding]
    V -->|behaved correctly| R[Disproved, not reported]
    F --> T[Cypress / Playwright test<br/>tests/generated/]
    F --> H[HTML report<br/>+ repro.md]
```

### How the agent decides what to try next

The agent is a simple loop: **observe → plan → act → check**.

1. **Observe.** It reads the page's accessibility tree (roles, names, labels) and the `data-test` ids,
   plus a screenshot when layout matters. This is how a screen reader sees the page, which makes it a
   compact and reliable view for a model.
2. **Plan.** It writes down concrete test ideas for the goal you gave it: happy paths, edge cases,
   invalid input and boundary values (0, 1, -1, empty, wrong case, very long), and things this role
   should not be able to do. The plan appears in the report.
3. **Act.** It runs the ideas one at a time with `navigate`, `click`, `fill` and `select`. These tools
   only accept role, label, test-id or text locators, never CSS selectors. Each action returns a step
   number, the new URL, and anything the automatic detectors noticed.
4. **Check.** It works out the correct result itself (for example, computing the discounted total by
   hand) and compares it with what the page shows. When something is wrong, it calls `report_bug` with
   the exact steps and a **machine-checkable expectation**, such as "`cart-total` shows `$54.00`".

Two things keep it honest:

- **Oracles.** Server errors, JavaScript errors, slow pages and missing alt text are detected by code
  after every action. That costs no tokens and doesn't depend on the model noticing. The model focuses
  on what only it can judge: wrong values, broken flows, missing validation, dead buttons.
- **Replay verification.** Every suspected bug, from the agent or an oracle, is replayed in a
  **fresh, logged-in session**, and its check is evaluated. It is reported only if the check fails. If
  the app behaves correctly, the suspicion goes into "Disproved by replay" in the report, and the agent
  is told so it can fix its steps or move on. This is the main defence against false alarms.

### How login and roles work

- **Credentials come from environment variables only**: `APP_USER_<ROLE>` / `APP_PASSWORD_<ROLE>`
  (falling back to `APP_USER` / `APP_PASSWORD`). See `.env.example`.
- **Log in once, reuse the session.** `qa-scout login` logs in each role with Playwright and saves its
  cookies with `storageState` to `.qa-scout/auth/<role>.json` (git-ignored, `chmod 600`). Runs reuse
  that file instead of logging in again.
- **SSO / MFA.** `qa-scout login-manual --role admin` opens a real browser window. You log in by hand
  (SSO redirects and MFA prompts are fine), and the session is saved as soon as you are back in the app.
- **Expired sessions.** If the app bounces the browser to the login page mid-run, qa-scout logs in
  again, reopens the session and retries the action. A run doesn't fail because a cookie expired.
- **Roles are compared, not just used.** `permissions` mode crawls as the most privileged role and as
  every lower role, then opens each admin page **as each lower role**. Expected access comes from rules
  in `qa-scout.toml` (`"/admin/*" = ["admin"]`), from whether the role can find the page through its
  own links, or (for hidden pages without a rule) from Claude's judgement. The report includes a
  role × page access matrix.

Passwords are never sent to the model, written to session files, or shown in reports: login happens
outside the agent, and every trace and report is passed through a redaction step as a second safeguard.

## Quick start

```bash
git clone <this repo> && cd qa-scout
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m playwright install chromium

cp .env.example .env              # demo shop test accounts are pre-filled
ant auth login                    # or put ANTHROPIC_API_KEY in .env

python -m demo_shop.app &         # the demo shop on http://127.0.0.1:5000

qa-scout login                                       # save a session per role
qa-scout permissions --no-llm                        # free: crawler + oracles + role rules
qa-scout explore http://127.0.0.1:5000/products \
    --goal "Cart: change quantities and apply discount code SAVE10" --role customer
qa-scout reproduce "checkout total is wrong sometimes" --format playwright
open runs/*/report.html
```

| Command | What it does |
|---|---|
| `explore <url> --goal "<story>" --role R` | Plans and runs test ideas for one area |
| `permissions [url]` | Crawls per role and reports what a role should not see |
| `reproduce "<bug report>"` | Tries to reproduce it; writes `repro.md` with steps, expected vs actual, screenshots |
| `login [--role R]` / `login-manual --role R` | Save a session from env credentials / by hand |
| `gen-tests <results.json> --format F` | Regenerate tests from a saved run |
| `report <results.json>` | Rebuild the HTML report |

Common options: `--format cypress|playwright|both` (default `cypress`), `--dry-run`,
`--max-steps`, `--max-minutes`, `--max-cost`, `--effort low|medium|high`, `--allow-production`, `--headed`.

To test your own app, edit `qa-scout.toml`: `base_url`, `allowed_domains`, `roles`, the login form
labels, and any permission rules.

## Safety controls

All of these are enforced **in code**, not by asking the model:

| Control | How |
|---|---|
| Allowed domains | Every browser request goes through a route guard; anything off the list is aborted |
| Test/staging only | URLs that look like production (public host without `test/staging/dev/qa/...`) are refused unless `--allow-production` |
| No payments or emails | URL patterns such as `*/api/send-*`, `*stripe.com*` are always blocked (the demo's "Email me a receipt" button is blocked) |
| Dry-run | `--dry-run` aborts every POST/PUT/PATCH/DELETE at the network layer; the app is only read |
| Budgets | Hard limits on browser steps, wall-clock minutes and API cost per run; the agent is warned near the end |
| Cost visibility | Tokens and USD cost per run are in the report and the CLI summary |
| Secrets | Read from env vars only; session files hold cookies, not passwords; traces and reports are redacted |

## Evaluation

`eval/run_eval.py` runs qa-scout on fresh copies of the demo shop and scores the results against a
hidden answer key (`eval/answer_key.json`, never shown to the agent). The shop has **9 planted bugs**:

| Planted bug | Category |
|---|---|
| Checkout accepts an invalid email address | validation |
| SAVE10 discount is wrong when quantity > 1 | functional (wrong value) |
| "Clear cart" button does nothing | functional (dead button) |
| Empty search returns HTTP 500 | error |
| Product search is case-sensitive | functional |
| Product images have no alt text | accessibility |
| "My orders" takes ~3 s to load | performance |
| Customer can open the admin-only orders page | permissions |
| Cart accepts zero or negative quantities | validation (boundary) |

A finding counts when it is **confirmed** and matches a planted bug. A confirmed finding that matches
none is a **false alarm**.

| Run | Bugs found | False alarms | Cost | Time |
|---|---|---|---|---|
| Baseline: crawler + oracles + role rules, **no LLM** | **4 / 9** | 0 | $0.00 | ~17 s |
| Agent (Claude): permissions + 4 explore areas + reproduce | *run `python eval/run_eval.py`* | | | |

The baseline is measured (also run in CI). It finds the permission bug, the 500 on empty search, the
slow page and the missing alt text, and misses the five bugs that need judgement: wrong totals, missing
validation, the dead button and case-sensitive search. Those are the agent's job.

The agent row needs Claude credentials, and was not measured in the environment this repo was built in.
Run `python eval/run_eval.py --repeats 3` and paste the printed table here. It reports bugs found, false
alarms, duplicates and cost per run, and writes `eval/results/latest.json`.

**Generated tests are checked too.** `eval/verify_generated_tests.py` generates a test for every
finding, then runs each one against the buggy shop (it must fail) and the fixed shop (`SHOP_FIXED=1`,
it must pass), in both Cypress and Playwright:

```
playwright: 9 generated tests
  test file                                                    buggy shop   fixed shop
  cart-accepts-a-negative-quantity-050be3.spec.ts              FAIL         PASS  ok
  checkout-accepts-an-invalid-email-address-5b0a3b.spec.ts     FAIL         PASS  ok
  ...
All generated tests fail on the bug and pass on the fix.
```

By default it uses `eval/fixtures/reference_findings.json`: one hand-written reference finding per
planted bug, shaped exactly like agent output, so the generator can be checked without an API key.
Pass `--findings runs/<id>/results.json` to check the tests from a real run.

## Testing qa-scout itself

```bash
ruff check . && ruff format --check .
pytest tests/unit          # models, safety, budget, scoring, test generation, prompts (LLM mocked, no browser)
pytest tests/integration   # real browser + demo shop + a scripted fake LLM: agent loop, replay, auth, CLI
python eval/run_eval.py --skip-llm
python eval/verify_generated_tests.py --format both
```

The integration tests drive the **real agent loop** with `ScriptedLLM`, a fake that returns
pre-written tool calls. They check that a real bug is confirmed by replay, that a false alarm is
rejected, that the step budget stops a run, that a CSS locator is refused, that dry-run blocks writes,
and that an expired session leads to a re-login. GitHub Actions runs lint, both test suites, the
evaluation baseline and the generated-test verification (Cypress included) on every push.

## Design decisions

- **Python for the tool, JS/TS for the generated tests.** Python keeps the agent, the eval scripts and
  the tests in one simple stack (pytest, easy mocking, first-class Playwright bindings, the official
  Anthropic SDK). The generated tests are JavaScript/TypeScript because that is what QE teams'
  Cypress and Playwright suites are written in. The tool and the tests it produces don't need to share
  a language.
- **A hand-written agent loop, not a framework.** It is about 100 lines. Every tool call passes through
  code we own: safety guard, budget, oracles, replay. That makes the control flow easy to explain and
  to test with a fake LLM.
- **Structured locators and checks instead of model-written code.** The model describes *what* to do
  and *what correct looks like* as data. That data is replayed to confirm the bug and rendered into
  tests from templates, so generated tests can't contain invented APIs or brittle selectors.
- **Deterministic where possible, model where necessary.** Oracles and the permission crawler cost
  nothing and are exact. Claude is used for planning, judging values and flows, and deciding whether a
  hidden page should be private.
- **Claude API settings.** `claude-opus-5-5` with adaptive thinking and an `effort` setting (default
  `medium`) as the cost/quality dial. Prompt caching covers the static system prompt and tool
  definitions, and server-side refusal fallback keeps a false-positive safety decline from ending a
  run. Everything sits behind a small `LLM` protocol (`qa_scout/llm.py`).

## Limitations

- The agent's coverage depends on the goal you give it and the step budget; it is not exhaustive. Use
  it to explore and reproduce, and rely on your suite for coverage.
- Replay needs the bug to be reproducible from a fresh session. Bugs that depend on timing, shared data
  or other users are kept as "suspected" (no test) or may be missed.
- Checks cover text, visibility, HTTP status, access, load time, alt text and console errors. Visual
  layout bugs and complex accessibility rules (contrast, focus order) are out of scope; pair it with
  axe-core or visual testing.
- Permission checks open pages (GET). They don't submit admin-only *actions* as lower roles, to avoid
  changing data.
- The production guard is a heuristic based on the host name. Use `allowed_domains` and test accounts
  as the real boundary.
- Login automation assumes a username/password form. Use `login-manual` for SSO/MFA.
- The no-LLM baseline is measured; agent scores vary between runs and models, so report them with
  `--repeats`.

## Project layout

```
qa_scout/      agent.py (loop + tools), browser.py, auth.py, oracles.py, verify.py (replay),
               permissions.py, testgen.py, report.py, llm.py, safety.py, config.py, models.py, cli.py
demo_shop/     Flask demo shop with 9 planted bugs (SHOP_FIXED=1 for the fixed build)
eval/          answer_key.json, score.py, run_eval.py, verify_generated_tests.py, fixtures/
tests/unit/    no browser, LLM mocked
tests/integration/  real browser + demo shop, scripted LLM
tests/generated/    generated Cypress + Playwright tests (from the reference findings)
```

All code in this repository was written from scratch for this project. MIT licensed.
