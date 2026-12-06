# Overview

This plugin records what companies and fund managers file with the U.S.
Securities and Exchange Commission into your deployment's lake, read from
EDGAR's public data. It is for anyone at your firm who reads filings: a
research page, a calendar of reports, an agent following a company's
disclosures or a manager's holdings.

## Filings

`edgar_filings`: one row per filing, as EDGAR lists it:

- the company that filed it, found in your deployment by its Central Index
  Key (CIK), SEC's number for every filer;
- its accession number, EDGAR's own identifier, which is also the row's key;
- its form as filed (10-K, 10-Q, 8-K, DEF 14A, S-1 and the rest), and the
  kind of report the form is: annual, quarterly, current, proxy,
  registration, ownership, holdings, beneficial ownership, or other;
- the date it was filed, the period it reports on, and an 8-K's items;
- when EDGAR accepted it, as the time it was published.

## Reported facts

`edgar_facts`: each value a company has reported in XBRL, such as
revenue for a quarter or shares outstanding on a date, with its concept
(`us-gaap:Revenues`), its period and the filing that reported it. An amount
of money is recorded in its currency, a per-share figure as an amount per
share, a count of shares or a ratio as a value. When a later filing reports
the same concept for the same period again, changed or not, it is recorded
as the next version of that row, naming the later filing.

## 13F holdings

`edgar_13f`: each Form 13F a fund manager files: one report for the
quarter, marked complete when it lists every holding, and one holding per
security, with its shares (or principal, for a bond) and its value in
dollars. A security listed on several rows of the filing is added up into
one holding. Each security is found in your deployment by the identifier the
filing gives it.

## Dividends

`edgar_dividends`: a cash dividend an issuer declares in a press release
filed with an 8-K, recorded only where one paragraph states the amount per
share in dollars and all four dates: declared, ex-dividend, record and
payment. No date is guessed. Each row names the rule that read it,
`edgar_8k_dividend`, version 1.

Every row of the four datasets names the response from EDGAR it was read
from, kept in the plugin's storage, so any row can be traced to what SEC
answered.

## How it decides what to read

- **Your watchlist** (a setting): those companies' filings are checked every
  five minutes and recorded as they arrive. A watched company's facts are
  read again after each annual or quarterly report it files, and a watched
  manager's 13F is read when it is filed.
- **Anything else** is fetched when a reader asks the lake: a company's
  filings or facts, a manager's 13F, or the dividends declared on a security.
  A reader asking to keep a company's filings, facts or 13F current is
  checked the same way as the watchlist until it stops asking.
- **Dividends are read only when asked for**, for a security your deployment
  holds with one ticker or symbol: the plugin finds its issuer through SEC's
  ticker list and reads that issuer's 8-Ks.
- History reaches back to 1994 for filings, 2009 for facts, mid-2013 for 13F
  holdings and 2001 for dividends.

The plugin never reads your positions or accounts to choose what to follow.

## Companies, not tickers

A company is identified by its CIK. A ticker is turned into a CIK with SEC's
own ticker list, and only as an aid: tickers move, CIKs do not. A company
that changed its name keeps its CIK, and its former names are shown beside
the current one.

## What it never does

- It shows no filing, fact, holding or dividend on its own pages: those show
  the connection and the datasets. The data is for the pages and agents that
  read the lake.
- It makes nothing up: a company or a security your deployment does not hold
  is reported as a miss, and its rows are recorded without it until it is
  added. It never creates an instrument record.
- It does not judge or rank filings, and generates no trading signal.
