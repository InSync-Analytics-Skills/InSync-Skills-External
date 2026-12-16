# Money units — the unit InSync returns most

`SKILL.md` rule 8 in full. Implemented in `money_unit.py` (shared), compute `units_for` /
`letter_of` / `_shown` / `_as_printed`, and render `rowName`, `fmtM`, `fmtPer`, `fmtMag`.

## The rule (house unit rule, 2026-11-20)

1. **The letter of a value** is the magnitude letter InSync gave it (`KRW175.2871T`,
   `$-60.0000M`, `KRW11.4620k`, none on `$0.27`), read as given. A figure compute derived itself
   (a sum, a calendarisation) takes InSync's size rule: |v| >= 1e12 T, >= 1e9 B, >= 1e6 M,
   >= 1e3 k, else none.
2. **One money unit per report.** The most common letter (k, M, B, T; a money value under 1,000
   counts as k) among every money value the document prints: Summary Financials cells and the
   guide cells it shows, Earnings Revisions buckets, Guidance Evolution money blocks and the
   valuation-card amounts. A tie goes to the smaller unit. Every table uses that unit.
3. **Where it shows.** Once, on each band: `Key Financial Metrics (₩T unless stated)`,
   `($M unless stated)`; a currency with no symbol uses its ISO code plus a space
   (`(CHF M unless stated)`). Cells are plain numbers. A Guidance Evolution money block head
   reads `Total Revenue (₩T)`.
4. **Decimals.** k and M whole with thousands separators; B and T at 2 dp (`1,035.67`). Rounded
   half-up once.
5. **Row exception.** A money row (or evolution block) whose values would print as `0`/`0.00` in
   the report's unit, or would need more than 9 digits before the decimal point, keeps its OWN
   most common letter, shown on the row name: `Smartphone EBIT (₩B)`. Its cells use that
   letter's decimals.
6. **Per-share, per-unit and counts** (`$` and `#` rows: EPS, DPS, ASP, deliveries, stores):
   one letter per row, the row's most common letter (tie -> the smaller), never the money unit.
   It shows on the row name with the currency when there is one: `Adjusted EPS (₩ k)`,
   `EPS ($)`, `Total Deliveries (k)`. Cells are plain numbers at 2 dp (`11.46`, `0.27`, `486.53`).
7. **The valuation card** prints each amount in the report's unit with the symbol and the
   letter in the box (`₩1,248.52T`, `$155,606M`); a box that would print as 0 or need more than 9
   digits keeps its own letter. Price, the 52-week range and Book Value/Share keep 2 dp in their
   own currency.
8. **Changes and deltas** print in their row's unit (`+4,180`, `+0.01` in a B report).
   **Printed changes come from printed levels** (compute `_as_printed`): a revisions Δ or vs-guide %
   whose two levels are both on the page is computed from them as printed, so the reader can
   re-derive it. A Y/Y, Q/Q, margin or % of revenue is InSync's own -Y/-Q/-M value wherever it
   exists (rule 5); only a cell InSync lacks is calculated this way; on a small base (money under $1bn or under one
   printed unit, per-share under 1.00 or under one printed letter) the full values are used. bps
   come from the full rates. Beat % and the beat-history tests stay on full values. Compute
   decides the units at the end of a first pass and runs a second pass with them whenever they
   differ from the first pass's defaults (M money, no letter per-share).
9. **Unchanged:** percentages 1 dp (2 dp on a rate row under 5%), bps whole, multiples 2 dp with
   `x`, the share price in its trading currency, negatives `−` (U+2212); colour and sign follow
   the PRINTED figure. Prose and charts keep their own format (`$22.97B`, `KRW 195.30T`);
   `validate_narrative.py` matches prose to the tables by VALUE, at the scale each row prints.
10. **No currency conversion**, ever.

Values stay on compute's internal `$M` basis (money) or absolute (per-share, counts); units are
display only and written to `computed.json`: `meta.money_unit`, each row's `unit` (+ `unit_own`),
each evolution block's `unit` (+ `unit_own`), `valuation.money_units`. `check_invariants.py`
INV-7 checks them.

## Why

InSync has no company-level unit: each value carries its own letter, chosen by its size. Printing
in the unit InSync uses most for the company keeps a trillion-scale issuer in T (or B) and a
mid-cap in M, one scale per report, while a row that would collapse to 0 or overflow keeps its own
letter rather than print a wrong-looking figure.
