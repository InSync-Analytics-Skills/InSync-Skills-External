# Step 6 verification checklist

Referenced from SKILL.md Step 6.


No browser needed. Verify against `computed.json` (the single source of every cell)
and the docx text (unzip `word/document.xml` and grep, e.g.
Python's `zipfile` or any text extraction):
- compute_portal.py exited 0 and its WARN list is clean. **Which classes gate, and how each
  may be closed:**
  | class | closed by |
  |---|---|
  | `[completeness]` `[guidance-freshness]` | RE-FETCH only. Never ignored. |
  | `[valuation]` | **re-fetch OR disclose — read the warning's own remedy** |
  | `[price-currency]` | disclosure only: the price is never converted (house rule); set `meta.currency_price` only where the warning asks for it |
  | `[check]` `[coverage]` | re-fetch, OR explicit disclosure in the read-out where the data is genuinely thin |
  | `[reaction]` (unknown call timing) | disclosure: say which convention the table uses and that it could not be established |
  | `[guidance]` SAME CONCEPT, DIFFERENT LTCODE | confirm the two codes measure the same thing and bind in Step 0, or say they do not |
  | `[subrow]` `[absent]` `[polarity]` `[growth]` `[beat]` `[evolution]` `[revisions]` | disclosure |
  | `[scope]` "call(s) in meta.prints fall AFTER" the target quarter ended; `[currency]` "more than one currency basis remains" | **STOP — these say the INPUT is wrong, not the document** (a later quarter may already have reported; figures are on two currency bases) |
  | every other `[scope]` (some target-quarter actuals already in; expected date before prepared date), `[currency]` (non-USD reporting currency, converted-back or dropped figures, minor unit), `[units]` (bps converted, band unit changed) and `[ingest]` (foreign rows already dropped) | disclosure: these report a fix compute already made or a fact the reader needs; re-fetch where the warning names a fetch, then say it in the read-out or footer |
  | `[cadence]` `[frequency]` | confirm `meta.quarters`/`growth_bases` are the cadence you intend, then disclose which cadence the document is built on |
  | `[metricset]` `[market]` `[setup]` `[irr]` | disclosure, or re-fetch where the warning names one |
  | `[short-interest]` (no usable row, ADR % dropped, card price too old for Last Close) | informational only; never blocks. The top line drops the Short Interest part (or prints days only, or no Last Close); nothing to close |
  **`[ingest]`** reports foreign-ticker rows compute has ALREADY dropped (another issuer's
  figure would have shadowed the subject's own); disclose it and re-fetch one ticker per call if a
  dropped code leaves a gap. **`[cadence]` is among the most serious the pipeline raises:** it is the half-yearly/quarterly label collision that lifts a six-month figure
  into a quarterly column, a ~2x overstatement that renders perfectly. It is not a disclosure:
  the INPUT is wrong and the fix is upstream.

  **`[valuation]` is NOT re-fetch-only.** Several `[valuation]` warnings
  state in their own text that NO re-fetch will close them: the EV CHECK run note (the card
  prints InSync's EV; the note only records how far market cap + net debt sits from it), the
  lens cross-check NM, the exactly-zero dividend yield and the incl-lease basis of a
  calculated leverage ratio. An operator obeying "RE-FETCH only. Never ignored."
  re-fetches forever. **The warning text is the authority on how to close it**: if it names a
  fetch, fetch; if it says disclose, disclose in the read-out and the footer. The classes that
  are genuinely re-fetch-only are the two left in the row above.

  `[check]` and `[coverage]` gate too: an FCF row can contradict its own OCF and capex
  several-fold with the warning sitting unread in the stream.
- **Scan the revisions and guidance-evolution data in computed.json for nulls in
  cells that should hold data (a revisions row needs every DISTINCT bucket column filled —
  `revisions.columns` says how many there are, and it is fewer than 4 when two buckets
  resolve to one observation — unless the metric is genuinely un-estimated; every past evolution column with an Actual needs
  a Consensus) — if you see a gap that compute did not already flag, treat it as a
  completeness failure and re-fetch.**
- docx text contains: the company name + target quarter, all 10 section headings **minus any
  card STRICT RULE 3 or 4 legitimately omitted** (an annual-only guider has no Guidance
  Evolution; a no-consensus line has no Beat History) — and that omission must be disclosed in
  the footer or the evolution note. Requiring 10 unconditionally would fail a correct
  document,
  no "Peer Comps" / "Market Expectations" headings, and no template remnants of
  other tickers (grep the docx text for stray ticker symbols).
- The top line sits right-aligned directly above the orange rule under the masthead:
  `Last Close: … · Short Interest: …`, either part alone when the other has no data, or an empty
  rule paragraph with neither (never `n/a`); its figures
  match `computed.json` `valuation.last_close` and `valuation.short_interest`. The Valuation card
  carries no short-interest row.
- File size > 50KB and it unzips cleanly (valid OOXML).
