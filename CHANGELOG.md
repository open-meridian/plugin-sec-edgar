# Changelog

## 0.2.3

- Fixed: a want is declined `not_covered`, not `not_entitled`, which the lake refuses: every company while the User-Agent is missing or malformed, and a dividends want's security whose record the plugin may not read.

## 0.2.2

- Changed: one facts want is answered with at most 50,000 facts; its companies past them are declined `not_covered`, not `source_silent`.

## 0.2.1

- Changed: the User-Agent setting's description is reworded.

## 0.2.0

SDK 0.38.0, contract 31: runs on a core of contract 31, which refuses older plugins.

- Added: companies' XBRL reported facts, as `edgar_facts`, each restatement a new version naming its filing.
- Added: managers' 13F holdings reports and holdings, as `edgar_13f`, for watched managers and on request.
- Added: cash dividends declared in 8-K exhibits with all four dates stated, as `edgar_dividends`, on request.

## 0.1.0

- First version: EDGAR filings recorded in the lake as `edgar_filings`, a watchlist's pushed as they arrive and any other company's fetched when asked.
