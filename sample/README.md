# Bundled synthetic sample

`interest_tax.cob` is a self-written COBOL batch module used only for this prototype.
It reads an 80-byte account feed, validates rate/term/date fields, computes monthly
interest and withholding tax with explicit `ROUNDED` arithmetic, clamps maturity dates
to the destination month end, and writes a 90-byte result row for every input row.

It is released under the MIT licence in this directory. Do not replace it with
proprietary production source when using the free-tier Gemini demo.

- `sample_input.dat` — 16 fixed-width records (80 bytes each)
- `sample_output.dat` — authoritative output from GnuCOBOL for those records

The module deliberately contains a dead `2400-LATE-PENALTY` paragraph so the verifier
can demonstrate an **Untested** function instead of pretending every path was covered.
