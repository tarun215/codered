# TRACE — Verified AI modernization of legacy COBOL

TRACE is a runnable prototype for **behavioral verification** of AI-translated COBOL.
It does not ask you to trust a plausible-looking Python file. It executes the original
COBOL as the oracle, executes the translated Python on the same generated records,
diffs every PIC field, sends real mismatches back to Gemini for a bounded repair loop,
and ends with per-function **Verified / Failed / Untested** verdicts plus a human
accept / edit / reject decision.

The bundled module, feed, expected output and translations are self-written synthetic
code released under the MIT licence. Nothing proprietary is required.

```
COBOL + sample feed
   │
   ├─ Gemini: business rules with exact COBOL line refs
   ├─ Gemini: Decimal-only Python translation, source-line tags
   ├─ PIC-derived edge records (rounding, leap days, month ends, bounds, errors)
   ├─ GnuCOBOL oracle  ──┐
   ├─ translated Python ─┴─ field/record diff
   ├─ Gemini repair (max 3, only failing records)
   ├─ per-function verdicts + human review
   └─ baseline-vs-verified evaluation log + audit artifacts
```

## What the demo shows

On first load the UI starts the bundled synthetic module automatically:

1. Extracts 6 rules from `sample/interest_tax.cob` with COBOL line ranges.
2. Translates it to a Decimal-only Python module with source-line docstrings.
3. Generates 18 auditable edge records from the PIC clauses, plus the 16 sample rows.
4. Runs the original COBOL through GnuCOBOL and the Python translation on all 34 rows.
5. **Injects one clearly-labelled demo fault**: `ROUND_HALF_UP` is replaced with
   `ROUND_HALF_EVEN` (banker's rounding) on money. This produces 10 real field
   mismatches across 5 records, including the exact half-cent cases.
6. Feeds the failing records back to Gemini, re-runs all 34 rows, and verifies the
   repair. The UI lets you toggle **Before repair** and **After repair**.
7. Records 6 verified functions and 1 **Untested** function
   (`calculate_late_penalty`, a dead legacy paragraph that no batch input reaches).
8. Logs the verified run against a generic "translate this COBOL" baseline, which uses
   float arithmetic and a 30-day month approximation and fails the same records.

Fault injection is explicit, visible in the run strip and evidence panel, and can be
switched off in **New verification**. It is never silently passed off as model output.

## Quick start

Requirements: Python 3.10+, and one of:

- **Docker** (preferred demo runtime), or
- a local **GnuCOBOL** `cobc` on `PATH`, or
- on Windows, a portable GnuCOBOL distribution placed at `tools/gnucobol-portable`
  (auto-detected, but not committed because it is a binary distribution).

```powershell
git clone https://github.com/tarun215/codered.git
cd codered
python -m pip install -r requirements.txt
Copy-Item .env.example .env      # optional; blank key = deterministic offline fixtures
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. The pipeline starts automatically and streams progress
into the UI. `python -m app.main` is equivalent. Generated runs, the local Gemini cache,
the evaluation log, `.env`, and portable compiler binaries are gitignored; the app
creates the runtime folders on first launch.

### GnuCOBOL runtimes

`COBOL_RUNTIME=auto` (default) chooses:

| Mode | When selected | Meaning |
| --- | --- | --- |
| `docker` | image exists | Real GnuCOBOL in the pinned container |
| `native` | `cobc` found | Real local GnuCOBOL |
| `oracle` | nothing found | **Explicit fallback** for the bundled sample only |

The UI always shows the selected runtime. Docker is not available in every environment;
in that case the app uses native GnuCOBOL if present, otherwise a clearly-labelled
compatibility oracle. The oracle can only run the bundled sample (it refuses custom
uploads) and the run is marked degraded. Build the Docker image for a genuine run:

```powershell
powershell -File scripts/setup_docker.ps1
# or: sh scripts/setup_docker.sh
```

The image compiles the demo module **at image-build time**. The live demo runs the
prebuilt binary; only a custom uploaded module is compiled inside the pinned image.

### Gemini modes

| Mode | Trigger | Behaviour |
| --- | --- | --- |
| `live` | `GEMINI_API_KEY` set | Calls Gemini with bounded retries |
| cache | repeated prompt | Returns the cached response |
| `offline-fixture` | no API key | Seeded fixture for the bundled sample only |

Live HTTP 429/5xx responses are retried with exponential backoff and jitter. After the
bounded retries, the bundled sample may fall back to its fixture with a visible
degraded-state warning; a custom upload fails clearly instead of inventing results.

> **Privacy notice.** This prototype sends only open-source/synthetic COBOL and synthetic
> input records to Gemini. Free-tier Gemini data may be used by Google to improve its
> products. Do not upload proprietary source. The bundled sample is MIT-licensed.

## Evaluation, tests, audit

```powershell
python scripts/evaluate.py            # includes the injected fault + repair
python scripts/evaluate.py --no-injection
python -m pytest -q
```

Expected demo result:

```
=== baseline prompt ===
records matched : 14/34
field pass rate : 94.1%
verdict         : Fail

=== verified pipeline ===
records matched : 34/34
field pass rate : 100.0%
repair cycles   : 1
runtime         : GnuCOBOL 3.2 · native
functions       : 6 verified, 0 failed, 1 untested
```

Every run writes `runs/<run_id>/`:

- `translated_attempt0.py`, `translated_attempt1.py` — injected then repaired module
- `attempt0_output.dat`, `attempt1_output.dat`, `cobol_output.txt` — 90-byte rows
- `rules.json`, `edge_cases.json`, `verdicts.json`, `eval.json`
- `prompts/`, `responses/` — exact Gemini prompts and responses
- `log.jsonl` — timestamped audit events

`eval/runs.jsonl` is the append-only baseline-vs-verified comparison log with COBOL and
input hashes. The UI's **Audit & evaluation** tab exposes the same evidence and artifact
links, and shows each Gemini call's origin and cache state.

## Human review

Every translated function gets a verdict card and a side-by-side COBOL/Python view with
the relevant source lines highlighted. A reviewer can:

- **Accept** the machine verdict,
- **Edit Python** and re-run the entire record set against the captured COBOL oracle
  (float arithmetic is rejected by static checks), or
- **Reject** the function.

Decisions are persisted in `run.json` and the event log. The machine verdict covers only
exercised paths; `Untested` functions remain visible as coverage caveats rather than
being counted as passes.

## API surface

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Runtime, Gemini mode, sample metadata |
| `GET /api/sample` | Bundled COBOL and feed |
| `POST /api/runs` | Upload files / start a run (multipart) |
| `GET /api/runs/{id}` | Full live run state for polling |
| `GET /api/runs/{id}/log` | Audit events, evaluation record, runtime metadata |
| `GET /api/runs/{id}/artifacts` | Artifact listing |
| `GET /api/runs/{id}/artifacts/{path}` | Artifact download |
| `POST /api/runs/{id}/review` | Accept / reject / edit a function |

## Layout

```
app/
  main.py            FastAPI routes + static UI
  pipeline.py        end-to-end orchestration, bounded repair, review edits
  gemini.py          prompts, live calls, retries, cache, fixtures, static checks
  cobol_parser.py    PIC parsing, fixed-width layouts, byte formatting
  edge_cases.py      deterministic PIC/branch-derived records
  cobol_runtime.py   Docker / native GnuCOBOL / labelled oracle fallback
  python_runtime.py  isolated Python harness, Decimal lint, fault injector
  comparator.py      field and record diffs, per-function verdicts
  models.py, store.py, config.py
  fixtures/          MIT sample translations, rules, metadata, baseline
  static/            side-by-side UI
sample/              MIT synthetic COBOL, 16-row feed, authoritative output
docker/              prebuilt GnuCOBOL runner image + entrypoint
scripts/             Docker setup, reproducible evaluation
tests/               pipeline, artifacts, rounding and gate tests
```

## Known limits

- Offline fixture mode is intentionally restricted to the bundled synthetic sample.
- Human review is a prototype gate, not an identity-backed approval system.
- The baseline and verified prompts are calibration fixtures, not a benchmark across
  many programs. The logged hashes, prompts and attempts are there so the comparison is
  reproducible.
- The fallback oracle is a demo safety net, not a substitute for executing COBOL. The UI
  labels it and refuses custom modules without a real compiler.
