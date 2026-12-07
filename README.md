# SEC EDGAR plugin

An [Open Meridian](https://github.com/open-meridian) data plugin that records
what companies and fund managers file with the U.S. Securities and Exchange
Commission into a deployment's lake, read from EDGAR's public data.

- **`edgar_filings`:** each filing's accession number, form, kind of report,
  filing date, period, 8-K items and acceptance time, against the company it
  names, found by its CIK.
- **`edgar_facts`:** each value a company reports in XBRL, each restatement
  a new version naming its filing.
- **`edgar_13f`:** managers' 13F reports, and a holding per security.
- **`edgar_dividends`:** cash dividends declared in 8-K exhibits with all
  four dates stated, on request.
- **A watchlist** of CIKs or tickers whose filings, facts and 13F reports are
  recorded as they arrive; any other company's are fetched when a reader
  asks.
- **Polite to SEC:** it sends the User-Agent you set and asks nothing
  without one, keeps to the rate you set (never above SEC's 10 requests a
  second), and pauses when SEC refuses.
- **Traceable:** every row names the EDGAR response it was read from, kept
  in the plugin's storage.

It shows none of what it records on its own pages, which show its
connection and its datasets. What it may publish and read comes from the role `pyproject.toml`
declares, `data`, once a deployment admin approves it.

## Use it

    meridian plugin upload
    meridian plugin launch sec-edgar 0.2.2 --instance sec-edgar

Then, in the dashboard: set **User-Agent** (`Example Co admin@example.com`,
your own), optionally the rate and the watchlist; license the datasets you
use (`sec-edgar:edgar_filings` and the others) on **Data sources**; and
entitle the plugins that read them. [docs/setup.md](docs/setup.md) walks through each step.

## Develop it

    pip install -e '.[dev]'
    python -m pytest
    meridian plugin check --verified --run-tests

The tests run offline against EDGAR responses committed under
`src/sec_edgar/responses/`; nothing in the tests or CI calls SEC. With the
**Sample data** setting on, a development deployment runs on the same
responses. `make ci-local` runs lint, the tests, the plugin check and the
image in containers.

| Module | What it does |
|---|---|
| `edgar.py` | EDGAR's requests, and the committed stand-in |
| `limits.py` | the request pace and the pause after a refusal |
| `feed.py` | turns EDGAR's answers into rows, the watchlist, readers' wants |
| `facts.py` | XBRL company facts, their units and row keys |
| `holdings.py` | a 13F's information table, one holding per security |
| `dividends.py` | the rule that reads a dividend from an 8-K's exhibit |
| `raw.py` | EDGAR's answers as received, and their window |
| `settings.py`, `declared.py` | the settings and the datasets' declaration |
| `page.py`, `records.py`, `templates/` | the Connection and Datasets pages, and their tools |

`AGENTS.md` is for coding agents working on the plugin.

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Not affiliated with
or endorsed by the U.S. Securities and Exchange Commission.
