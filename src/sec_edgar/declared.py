"""What this version declares beside its role, `data`, built from code and
used twice: `__main__` registers with it, and `meridian plugin upload` reads
it from the built image (pyproject.toml's `[tool.meridian] declaration`).

**The catalogue: four datasets**, each as `edgar_filings` is declared:
`vendor` the SEC, through EDGAR, no aggregator; its day New York's (a
filing's date is EDGAR's, an Eastern day), no calendar, no venue; its terms
in plain words (`TERMS`) and no licence declared, a deployment admin setting
it on the Data sources page; a gap asked again (`gap_recovery` `backfill`):
EDGAR serves each company's whole history. Each `history` runs to this
version's release.

- `edgar_filings`: each filing, a `Filing` under its filer; pushed for the
  watchlist and pulled for any company; cadence 0, filings arrive when
  companies file; from 1994, when EDGAR's electronic filings begin.
- `edgar_facts`: each value a filing reports in XBRL, a `ReportedFact`
  under its filer, a restatement its next version; pushed for the watchlist
  after each periodic report, pulled for any company; cadence 0; from 2009.
- `edgar_13f`: each manager's 13F, a `HoldingsReport` and its `Holding`s;
  pushed for watched managers, pulled for any; a quarter's cadence; from
  mid-2013, when the information table became XML.
- `edgar_dividends`: each cash dividend an 8-K exhibit declares with all
  four dates, a `CorporateActionAnnounced`; pulled for a wanted security
  only; cadence 0; from 2001.

**Storage:** SEC's answers (raw.py), archivable, ten years by default.
"""

from __future__ import annotations

from datetime import date

from meridian import DatasetDeclaration
from meridian.declaration import RecordKind

from .raw import DEFAULT_WINDOW_DAYS, RESPONSES

FILINGS = "edgar_filings"
FACTS = "edgar_facts"
HOLDINGS = "edgar_13f"
DIVIDENDS = "edgar_dividends"
KEYS = (FILINGS, FACTS, HOLDINGS, DIVIDENDS)

VENDOR = "U.S. Securities and Exchange Commission (EDGAR)"
FILING = "meridian.v1.Filing"
FACT = "meridian.v1.ReportedFact"
REPORT = "meridian.v1.HoldingsReport"
HOLDING = "meridian.v1.Holding"
DIVIDEND = "meridian.v1.CorporateActionAnnounced"
#: The data types each dataset's rows are.
TYPES = {FILINGS: (FILING,), FACTS: (FACT,), HOLDINGS: (REPORT, HOLDING), DIVIDENDS: (DIVIDEND,)}
#: Event-driven: a filing arrives when a company files.
CADENCE = 0
#: A 13F each quarter: 90 days, in seconds.
QUARTER = 7_776_000
#: This version's release, to which each dataset's history runs.
RELEASED = date(2026, 12, 5)
#: The first day each dataset holds: EDGAR's electronic filings (1994), XBRL
#: company facts (2009), the XML information table of a 13F (mid-2013), and
#: the 8-Ks read for dividends (2001).
FIRST_DAYS = {
    FILINGS: date(1994, 1, 1),
    FACTS: date(2009, 1, 1),
    HOLDINGS: date(2013, 7, 1),
    DIVIDENDS: date(2001, 1, 1),
}
HISTORY = (RELEASED - FIRST_DAYS[FILINGS]).days
DAY_TIME_ZONE = "America/New_York"

#: SEC's terms, in plain words, as docs/terms.md summarises them.
TERMS = (
    "SEC EDGAR's filings: public, free, no key. SEC's fair-access policy asks every automated "
    "client to declare a User-Agent naming its company and a contact address, and to make at "
    "most 10 requests a second; a client that does not is refused for a while. Filings are "
    "public records and may be reused; the SEC's seal may not be used, and nothing here is "
    "endorsed by the SEC."
)

#: How each dataset arrives: dividends are pulled for a wanted security alone.
MODES = {FILINGS: ["push", "pull"], FACTS: ["push", "pull"], HOLDINGS: ["push", "pull"],
         DIVIDENDS: ["pull"]}  # fmt: skip
CADENCES = {FILINGS: CADENCE, FACTS: CADENCE, HOLDINGS: QUARTER, DIVIDENDS: CADENCE}

CATALOGUE = [
    DatasetDeclaration(
        key=key,
        vendor=VENDOR,
        data_types=list(TYPES[key]),
        modes=MODES[key],
        cadence=CADENCES[key],
        history=(RELEASED - FIRST_DAYS[key]).days,
        terms_and_pricing=TERMS,
        gap_recovery="backfill",
        day_time_zone=DAY_TIME_ZONE,
    )
    for key in KEYS
]

RESPONSES_KIND = RecordKind(RESPONSES, "Raw responses", window_days=DEFAULT_WINDOW_DAYS)
