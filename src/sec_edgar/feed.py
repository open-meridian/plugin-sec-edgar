"""SEC EDGAR into the lake: the watchlist's companies' filings, facts and
13F reports recorded as they arrive, and any company's recorded when the
lake wants them, through the SDK's filings helpers
(`meridian.roles.data.filings`).

**Four datasets.** `edgar_filings` (below); `edgar_facts`, a company's XBRL
facts (facts.py), read for a watched company after each new 10-K, 10-Q,
20-F or 40-F, or when wanted, at most 50,000 to one want, and the want's
companies past them declined `not_covered`; `edgar_13f`, a
manager's 13F report and its holdings (holdings.py), read for a watched
manager's new 13F-HR, or when wanted, each security resolved by its FIGI or
else its CUSIP as a key and never minted, and the CUSIP never put on a row;
`edgar_dividends`, the cash dividends an 8-K's exhibit 99 declares by the
rule (dividends.py), only when a security is wanted: its record's one ticker
or symbol, through SEC's ticker map to its issuer's CIK, then that issuer's
8-Ks under item 8.01 or 7.01.

**Push.** At start and every few minutes, each company kept current -- the
`edgar_watchlist` setting's, by CIK or by the ticker SEC maps to one, and a
standing want's -- has its submissions read, and each filing not yet sent in
this process is recorded. The lake answers a filing it holds unchanged, so
nothing is kept between starts but the answers in storage: a restart sends
the recent filings again, each naming the answer it was first read from, and
the lake changes nothing.

**A filing.** One `Filing` row under its filer, keyed by its accession
number: the form as EDGAR states it, a kind from the platform's short list
(`kind_of`), an 8-K's items, the period it reports on, the date it was
filed, and SEC's acceptance as both its valid and its published time. EDGAR
states the acceptance in UTC (its trailing `Z`); only a filing's day is New
York's, as EDGAR's filing date states it.

**The filer.** A company is named by its CIK, ten digits, and resolved to
the deployment's company record (`ENT-`) by that CIK, once per process; a
ticker only helps find the CIK. A filer the deployment does not hold is
reported missing, as any miss is, kept as reported on the row (its CIK and
name), and its filings recorded all the same. EDGAR's former names are shown on the Filers tab; the
platform's company record keeps them as dated changes.

**Wants.** The lake asks `edgar_filings` for companies: filings on a
business date, over a range of time, or the latest. Each company whose
record carries a CIK is answered from EDGAR, reading the older pages of its
submissions only where the range reaches back past the recent ones;
declined `not_covered` where no CIK, `beyond_history` before its first
filing on EDGAR, `source_silent` where it filed nothing then, and every
company `not_entitled` while the User-Agent is missing or malformed.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import meridian
from meridian.errors import CallFailed, NotGranted
from meridian.operations import (
    CorporateActionAnnounced,
    Filing,
    Holding,
    Money,
    ReportedFact,
    UnitValue,
)
from meridian.plugin.v1 import operations_pb2 as ops
from meridian.roles import Latency, data
from meridian.roles.data import filings

from . import dividends, edgar, facts, holdings
from .declared import (
    DAY_TIME_ZONE,
    DIVIDENDS,
    FACTS,
    FILINGS,
    FIRST_DAYS,
    HOLDINGS,
    KEYS,
    TYPES,
)
from .raw import RawStore

log = logging.getLogger("sec_edgar")

NEW_YORK = ZoneInfo(DAY_TIME_ZONE)
#: The source this plugin names on what it reports missing.
SOURCE = "sec-edgar"
#: The day EDGAR's electronic filings begin: nothing is asked before it.
FIRST_DAY = date(1994, 1, 1)
#: How many arrival lags are kept for the Lag tab.
LAGS = 2000
#: The most filings one want is answered with.
MOST_FILINGS = 5000
#: How long the ticker map is kept before it is read again, in seconds.
TICKERS_SECONDS = 86_400
#: The most facts one want is answered with; the companies past them
#: declined `not_covered`.
MOST_FACTS = 50_000
#: The reports after which a watched company's facts are read again; an
#: amendment (`/A`) is its form's.
PERIODIC = ("10-K", "10-Q", "20-F", "40-F")
#: A manager's report of its holdings with an information table.
THIRTEEN_F = "13F-HR"
#: How many of a company's latest 8-Ks are read for its latest dividend.
LATEST_8KS = 8


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000) * 1000


def accepted_ns(text: str) -> int:
    """EDGAR's acceptance (`2026-10-30T20:30:12.000Z`), in UTC as its `Z`
    says, in nanoseconds; 0 where it does not read."""
    try:
        moment = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return 0
    return _ns(moment.replace(tzinfo=UTC))


#: Each kind on the platform's short list, by the forms that are it; an
#: amendment (`/A`) is its form's kind.
_KINDS: dict[str, tuple[str, ...]] = {
    "FILING_KIND_ANNUAL_REPORT": ("10-K", "10-K405", "10-KT", "20-F", "40-F", "10-KSB"),
    "FILING_KIND_QUARTERLY_REPORT": ("10-Q", "10-QT", "10-QSB"),
    "FILING_KIND_CURRENT_REPORT": ("8-K", "6-K", "8-K12B", "8-K12G3"),
    "FILING_KIND_PROXY": ("DEF 14A", "DEFA14A", "DEFM14A", "PRE 14A", "PREM14A", "DEF 14C"),
    "FILING_KIND_OWNERSHIP": ("3", "4", "5"),
    "FILING_KIND_HOLDINGS_REPORT": ("13F-HR", "13F-NT"),
    "FILING_KIND_BENEFICIAL_OWNERSHIP": (
        "SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G",
    ),
}  # fmt: skip
_REGISTRATION = ("S-1", "S-3", "S-4", "S-8", "S-11", "F-1", "F-3", "F-4", "424B")


def _base(form: str) -> str:
    """A form without its amendment's `/A`."""
    return form.strip().upper().removesuffix("/A")


def kind_of(form: str) -> str:
    """The platform's kind for an EDGAR form, by its name,
    `FILING_KIND_OTHER` for one not on the short list."""
    base = form.strip().upper().removesuffix("/A")
    for kind, forms in _KINDS.items():
        if base in forms:
            return kind
    if base.startswith(_REGISTRATION):
        return "FILING_KIND_REGISTRATION"
    return "FILING_KIND_OTHER"


@dataclass(frozen=True)
class Stated:
    """One filing as EDGAR states it in a company's submissions."""

    accession: str
    form: str
    filed: date
    report: str
    accepted_ns: int
    items: tuple[str, ...]


@dataclass(frozen=True)
class Page:
    """One older page of a company's submissions, as `filings.files` names it."""

    name: str
    count: int
    first: date
    last: date


@dataclass(frozen=True)
class Submissions:
    """A company's submissions: who it is, its recent filings, its older pages."""

    cik: str
    name: str
    tickers: tuple[str, ...]
    former_names: tuple[str, ...]
    filings: tuple[Stated, ...]
    pages: tuple[Page, ...]


def _day(text: object) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def stated_in(table: Mapping[str, Any]) -> list[Stated]:
    """The filings of one of EDGAR's column tables (`filings.recent`, or an
    older page), newest first, a row that does not read left out."""
    numbers = table.get("accessionNumber") or []
    held: list[Stated] = []
    for i, number in enumerate(numbers):

        def cell(column: str, i: int = i) -> str:
            values = table.get(column) or []
            return str(values[i]) if i < len(values) and values[i] is not None else ""

        filed = _day(cell("filingDate"))
        if not number or filed is None:
            continue
        items = tuple(x.strip() for x in cell("items").split(",") if x.strip())
        held.append(
            Stated(
                accession=str(number),
                form=cell("form"),
                filed=filed,
                report=cell("reportDate")[:10],
                accepted_ns=accepted_ns(cell("acceptanceDateTime")),
                items=items,
            )
        )
    return held


def _former(answer: Mapping[str, Any]) -> tuple[str, ...]:
    said = []
    for former in answer.get("formerNames") or []:
        name = str(former.get("name", "")).strip()
        since, until = str(former.get("from", ""))[:10], str(former.get("to", ""))[:10]
        if name:
            said.append(f"{name} ({since or '?'} to {until or '?'})")
    return tuple(said)


def submissions_of(cik: str, answer: Mapping[str, Any]) -> Submissions:
    stated = answer.get("filings") or {}
    pages = []
    for page in stated.get("files") or []:
        first, last = _day(page.get("filingFrom")), _day(page.get("filingTo"))
        if first and last and page.get("name"):
            pages.append(Page(str(page["name"]), int(page.get("filingCount", 0)), first, last))
    return Submissions(
        cik=cik,
        name=str(answer.get("name", "")),
        tickers=tuple(str(t) for t in answer.get("tickers") or []),
        former_names=_former(answer),
        filings=tuple(stated_in(stated.get("recent") or {})),
        pages=tuple(pages),
    )


@dataclass
class FilerState:
    """One company as the plugin last saw it, for the Filers tab."""

    cik: str
    entry: str = ""
    name: str = ""
    tickers: tuple[str, ...] = ()
    former_names: tuple[str, ...] = ()
    #: The deployment's company record for it, or why there is none.
    company_id: str = ""
    miss: str = ""
    latest_form: str = ""
    latest_filed: date | None = None
    sent: int = 0
    calls: int = 0
    error: str = ""


@dataclass(frozen=True)
class Outcome:
    recorded: int = 0
    restated: int = 0
    unchanged: int = 0


@dataclass
class Status:
    """What the plugin last did, for its pages; held in memory, lost on a
    restart and read again by the first check."""

    mode: str = "live"
    #: Why the User-Agent will not do, while it will not; empty once it will.
    waiting: str = ""
    started_at: datetime | None = None
    checked_at: datetime | None = None
    read_at: datetime | None = None
    error: str = ""
    fetches: int = 0
    ticker_calls: int = 0
    ticker_error: str = ""
    #: Each company seen, by CIK.
    filers: dict[str, FilerState] = field(default_factory=dict)
    #: Each watchlist entry that names no company, with why.
    unread: dict[str, str] = field(default_factory=dict)
    #: Seconds from SEC's acceptance to the plugin's recording, for filings
    #: that arrived while it ran.
    lags: list[int] = field(default_factory=list)
    #: Each other source read -- companies' facts, filings' documents -- by
    #: name: its calls and its last error.
    calls: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    #: What was read and not recorded since start, each document counted
    #: once however often read: facts in a unit not read, and 13F rows for a
    #: put or a call.
    unread_units: int = 0
    put_call_rows: int = 0
    #: 8-K exhibits read that mention a dividend and state none by the rule.
    without_terms: int = 0


class Failed(Exception):  # noqa: N818 - what an answer was
    """SEC refused or did not answer; its words."""


class Absent(Failed):
    """SEC holds nothing at the address (404): a company with no XBRL facts,
    a document not filed."""


#: The other sources, as the Connection page names them.
FACTS_SOURCE = "Company facts"
DOCUMENTS_SOURCE = "Filing documents"


class Feed(data.Role):
    """The plugin's data role class, its acts made on itself -- registered
    with `meridian.run`, or bound to the suite's `Recorder` in its tests --
    reading EDGAR, resolving filers, recording filings, answering wants."""

    def __init__(
        self,
        api: edgar.Api,
        raw: RawStore,
        now: Callable[[], datetime] = edgar.utc_now,
        watchlist: Sequence[str] = (),
        waiting: str = "",
    ) -> None:
        self.api = api
        self.raw = raw
        self.now = now
        self.watchlist = tuple(watchlist)
        clock = lambda: _ns(self.now())  # noqa: E731 - one clock for all
        self.wants = data.Wants(self, KEYS, clock_ns=clock)
        # Each filing recorded unasked or for a standing want has its age at
        # the edge recorded, by its acceptance, and reported (`__main__`).
        self.latency = Latency(self, clock_ns=clock)
        self.wants.latency = self.latency
        self.status = Status(mode=api.mode, waiting=waiting, started_at=now())
        #: Each filing sent in this process, by accession number.
        self.sent: set[str] = set()
        #: A standing want's companies, by record, with their CIKs: of
        #: edgar_filings, and of each other dataset kept current.
        self.standing: dict[str, str] = {}
        self.standing_of: dict[str, dict[str, str]] = {FACTS: {}, HOLDINGS: {}}
        #: The CIKs the watchlist names, as last read.
        self.watched: set[str] = set()
        self._ciks: dict[str, str] = {}
        self._filers: dict[str, str] = {}
        self._tickers: dict[str, str] = {}
        self._tickers_at: datetime | None = None
        #: How many more rows the want being answered may be sent.
        self._budget = MOST_FACTS
        #: Each security resolved, by the identifier a 13F names it with; and
        #: each identifier reported missing in this process.
        self._securities: dict[tuple[str, str], str] = {}
        self._missed: set[tuple[str, str]] = set()
        #: Each wanted security's code, by its record, once found.
        self._codes: dict[str, str] = {}
        #: Per status counter, each document's count of what it held and was
        #: not recorded; the counter is their sum.
        self._not_recorded: dict[str, dict[str, int]] = {}

    def use(self, api: edgar.Api, watchlist: Sequence[str], waiting: str) -> None:
        """Read from `api` from now on, keeping `watchlist` current: the
        settings changed."""
        if api.mode != self.api.mode:
            self.sent.clear()
        self.api = api
        self.watchlist = tuple(watchlist)
        self.status.mode = api.mode
        self.status.waiting = waiting

    @property
    def waiting(self) -> str:
        """Why SEC is not asked: the User-Agent's problem, live; empty where
        it may be asked."""
        return "" if self.api.mode == "synthetic" else self.status.waiting

    def filer(self, cik: str) -> FilerState:
        return self.status.filers.setdefault(cik, FilerState(cik))

    # ── Asking EDGAR ────────────────────────────────────────────────────

    async def ask(self, url: str, cik: str = "") -> tuple[dict[str, Any], str]:
        """One answer's JSON and its key in storage; Failed where SEC refused
        or did not answer."""
        held = self.filer(cik) if cik else None
        try:
            fetched = await self.api.get(url)
        except edgar.Unreachable as failed:
            if held is not None:
                held.error = str(failed)
            raise Failed(str(failed)) from failed
        self.status.fetches += 1
        if held is not None:
            held.calls += 1
        key = self.raw.keep(fetched)
        if fetched.status != 200:
            if held is not None:
                held.error = fetched.error
            raise Failed(fetched.error)
        if held is not None:
            held.error = ""
        return fetched.json(), key

    async def fetch(self, url: str, source: str) -> tuple[edgar.Fetched, str]:
        """One answer of another source and its key in storage; Absent where
        SEC holds nothing there, Failed where it refused or did not answer."""
        self.status.calls[source] = self.status.calls.get(source, 0) + 1
        try:
            fetched = await self.api.get(url)
        except edgar.Unreachable as failed:
            self.status.errors[source] = str(failed)
            raise Failed(str(failed)) from failed
        self.status.fetches += 1
        key = self.raw.keep(fetched)
        if fetched.status == 404:
            raise Absent(fetched.error)
        if fetched.status != 200:
            self.status.errors[source] = fetched.error
            raise Failed(fetched.error)
        self.status.errors[source] = ""
        return fetched, key

    async def tickers(self) -> dict[str, str]:
        """SEC's tickers, each to its CIK, read once a day."""
        now = self.now()
        if self._tickers_at and (now - self._tickers_at).total_seconds() < TICKERS_SECONDS:
            return self._tickers
        self.status.ticker_calls += 1
        try:
            answer, _ = await self.ask(edgar.WWW + edgar.TICKERS)
        except Failed as failed:
            self.status.ticker_error = str(failed)
            return self._tickers
        self.status.ticker_error = ""
        held: dict[str, str] = {}
        for row in answer.values():
            if isinstance(row, Mapping) and row.get("ticker") and row.get("cik_str") is not None:
                try:
                    held[str(row["ticker"]).upper()] = filings.cik(row["cik_str"])
                except ValueError:
                    continue
        self._tickers, self._tickers_at = held, now
        return held

    async def cik_of_entry(self, entry: str) -> str:
        """The CIK a watchlist entry names -- a CIK as given, or a ticker's --
        or empty, the reason noted."""
        digits = entry.upper().removeprefix("CIK")
        if digits.isdigit():
            try:
                found = filings.cik(digits)
            except ValueError:
                self.status.unread[entry] = "not a CIK: more than ten digits"
                return ""
            self.status.unread.pop(entry, None)
            return found
        mapped = (await self.tickers()).get(entry.upper(), "")
        if mapped:
            self.status.unread.pop(entry, None)
        else:
            self.status.unread[entry] = "no ticker SEC maps to a CIK"
        return mapped

    async def submissions(self, cik: str) -> tuple[Submissions, str]:
        """A company's submissions, and the answer's key in storage."""
        answer, key = await self.ask(edgar.DATA + edgar.submissions_path(cik), cik)
        read = submissions_of(cik, answer)
        held = self.filer(cik)
        held.name, held.tickers, held.former_names = read.name, read.tickers, read.former_names
        if read.filings:
            held.latest_form, held.latest_filed = read.filings[0].form, read.filings[0].filed
        return read, key

    async def older(self, cik: str, page: Page) -> tuple[list[Stated], str]:
        answer, key = await self.ask(edgar.DATA + edgar.page_path(page.name), cik)
        return stated_in(answer), key

    # ── Resolving and converting ────────────────────────────────────────

    async def filer_id(self, read: Submissions) -> str:
        """The deployment's company record for a filer, by its CIK, asked once
        per process; empty where none is held, reported missing as any miss
        is -- not found, or ambiguous where its CIK meets two records."""
        held = self.filer(read.cik)
        if read.cik in self._filers:
            return self._filers[read.cik]
        cik = ops.Identifier(scheme=filings.CIK, value=read.cik)
        found, reason = "", ops.MISS_REASON_NOT_FOUND
        try:
            found = (await self.resolve_company(identifiers=[cik])).company_id
        except CallFailed as failed:
            if "ambiguous" in f"{failed.kind} {failed.detail}".lower():
                reason = ops.MISS_REASON_AMBIGUOUS
        if not found:
            await self.report_missing_instrument(
                source=SOURCE, identifiers=[cik], as_of_ns=_ns(self.now()), reason=reason
            )
            log.info("filer CIK %s is not held", read.cik)
        self._filers[read.cik] = found
        held.company_id = found
        held.miss = (
            "" if found else "two records hold its CIK" if reason == ops.MISS_REASON_AMBIGUOUS
            else "not held"
        )  # fmt: skip
        return found

    async def convert(self, read: Submissions, stated: Sequence[Stated], key: str) -> list[Filing]:
        """`stated` as rows of `edgar_filings`, each naming the answer it was
        first read from, the filer as its record or, where none is held, as
        reported."""
        if not stated:
            return []
        company = await self.filer_id(read)
        unconverted = (
            [] if company else [ops.AsReported(scheme=filings.CIK, code=read.cik, text=read.name)]
        )
        rows = []
        for each in stated:
            first, _ = self.raw.first(each.accession, f"{each.filed:%Y-%m}", key)
            rows.append(
                filings.filing(
                    company,
                    each.accession,
                    each.form,
                    kind_of(each.form),
                    each.filed,
                    dataset=self.wants.dataset(FILINGS),
                    items=each.items,
                    period_of_report=each.report,
                    valid_from_ns=each.accepted_ns,
                    published_ns=each.accepted_ns,
                    raw=self.plugin.raw_record(first) if first else None,
                    unconverted=unconverted,
                )
            )
        self.raw.save_firsts()
        return rows

    async def record(self, rows: Sequence[Filing], want_id: str = "") -> Outcome:
        counts = self.wants.counts
        before = (counts.recorded, counts.restated, counts.unchanged)
        if rows:
            await self.wants.record("filings", rows, FILINGS, want_id)
        return Outcome(
            counts.recorded - before[0], counts.restated - before[1], counts.unchanged - before[2]
        )

    # ── Keeping the watchlist current ───────────────────────────────────

    async def current(self) -> list[str]:
        """The CIKs kept current: the watchlist's, then each standing want's."""
        held: list[str] = []
        for entry in self.watchlist:
            found = await self.cik_of_entry(entry)
            if found and found not in held:
                held.append(found)
                self.filer(found).entry = entry
        self.watched = set(held)
        for kept in (self.standing, *self.standing_of.values()):
            for found in kept.values():
                if found not in held:
                    held.append(found)
        return held

    def keeps(self, key: str, cik: str) -> bool:
        """Whether a company is kept current for a dataset: watched, or a
        standing want's for it."""
        kept = self.standing if key == FILINGS else self.standing_of[key]
        return cik in self.watched or cik in kept.values()

    async def check(self) -> Outcome:
        """Read every company kept current, recording each filing not yet
        sent in this process."""
        self.status.checked_at = self.now()
        if self.waiting:
            self.status.error = ""
            return Outcome()
        done = Outcome()
        errors: list[str] = []
        kept = await self.current()
        started = _ns(self.status.started_at) if self.status.started_at else 0
        for found in kept:
            try:
                read, key = await self.submissions(found)
            except Failed as failed:
                errors.append(f"CIK {found}: {failed}")
                continue
            fresh = [f for f in read.filings if f.accession not in self.sent]
            if any(_base(f.form) in PERIODIC for f in fresh) and self.keeps(FACTS, found):
                errors.extend(await self._push(found, self._record_facts(found, read)))
            reports = [f for f in fresh if _base(f.form) == THIRTEEN_F]
            if reports and self.keeps(HOLDINGS, found):
                errors.extend(await self._push(found, self._record_13f(found, read, reports)))
            if not self.keeps(FILINGS, found):
                self.sent.update(f.accession for f in fresh)
                continue
            rows = await self.convert(read, fresh, key)
            try:
                outcome = await self.record(rows)
            except meridian.MeridianError as refused:
                errors.append(f"CIK {found}: the deployment refused a recording: {refused}")
                continue
            self.sent.update(f.accession for f in fresh)
            self.filer(found).sent += len(fresh)
            now = _ns(self.now())
            arrived = [f for f in fresh if f.accepted_ns and f.accepted_ns >= started]
            self.status.lags[:] = [
                *self.status.lags,
                *((now - f.accepted_ns) // 10**9 for f in arrived),
            ][-LAGS:]
            done = Outcome(
                done.recorded + outcome.recorded,
                done.restated + outcome.restated,
                done.unchanged + outcome.unchanged,
            )
        self.status.error = errors[0] if errors else ""
        if kept and len(errors) < len(kept):
            self.status.read_at = self.now()
        if done.recorded or done.restated:
            log.info("%d filings recorded, %d restated", done.recorded, done.restated)
        return done

    # ── Wants ───────────────────────────────────────────────────────────

    async def on_observations_wanted(
        self, heard: meridian.Heard[ops.ObservationsWantedEvent]
    ) -> None:
        """Record what the lake wants of `edgar_filings`, or decline it (the
        SDK's `Wants.hear`, answered by `answer`)."""
        await self.wants.hear(heard, self.answer)

    async def _push(self, cik: str, recording: Any) -> list[str]:
        """A dataset's rows recorded unasked for a company kept current; the
        error to show, if any."""
        try:
            await recording
        except Absent:
            return []
        except Failed as failed:
            return [f"CIK {cik}: {failed}"]
        except meridian.MeridianError as refused:
            return [f"CIK {cik}: the deployment refused a recording: {refused}"]
        return []

    async def on_want_withdrawn(self, heard: meridian.Heard[ops.WantWithdrawnEvent]) -> None:
        """A standing want withdrawn: its companies no longer kept current for it."""
        held = self.wants.withdraw(heard.message.want_id)
        if held is not None:
            key = self.wants.key_of(held.dataset) or FILINGS
            kept = self.standing if key == FILINGS else self.standing_of.get(key, {})
            still = {
                s
                for w in self.wants.standing.values()
                if (self.wants.key_of(w.dataset) or FILINGS) == key
                for s in w.subjects
            }
            for subject in held.subjects:
                if subject not in still:
                    kept.pop(subject, None)
        log.info("standing want %s withdrawn", heard.message.want_id)

    async def cik_of(self, company_id: str) -> str:
        """The CIK the deployment's company record carries, or empty."""
        if company_id not in self._ciks:
            found = ""
            try:
                record = await self.resolve_company(company_id=company_id)
            except CallFailed:
                record = None
            for identifier in record.identifiers if record is not None else ():
                if identifier.scheme == filings.CIK and identifier.value:
                    try:
                        found = filings.cik(identifier.value)
                    except ValueError:
                        continue
                    break
            self._ciks[company_id] = found
        return self._ciks[company_id]

    async def answer(
        self,
        want: ops.ObservationsWantedEvent,
        key: str,
        subjects: list[str],
        kinds: tuple[int, ...],
    ) -> dict[str, str]:
        """One want answered from EDGAR: its filings recorded against it, and
        each company declined, with why."""
        if key not in KEYS or want.data_type not in ("", *TYPES[key]):
            return {s: "not_covered" for s in subjects}
        if self.waiting:
            return {s: "not_entitled" for s in subjects}
        if key == DIVIDENDS:
            return {
                s: reason for s in subjects if (reason := await self._wanted_dividends(want, s))
            }
        record = {
            FILINGS: self._record_company,
            FACTS: self._wanted_facts,
            HOLDINGS: self._wanted_13f,
        }.get(key)
        if record is None:
            return {s: "not_covered" for s in subjects}
        self._budget = MOST_FACTS
        declined: dict[str, str] = {}
        for subject in subjects:
            found = await self.cik_of(subject)
            if not found:
                declined[subject] = "not_covered"
                continue
            reason = await record(want, found)
            if reason:
                declined[subject] = reason
            elif want.standing:
                self.wants.stand(want, [subject], kinds)
                (self.standing if key == FILINGS else self.standing_of[key])[subject] = found
        return declined

    # ── edgar_facts ─────────────────────────────────────────────────────

    async def _wanted_facts(self, want: ops.ObservationsWantedEvent, cik: str) -> str:
        """Record a company's facts that a want asks for; the reason it is
        declined, or empty where a fact was recorded."""
        window = self._window(want)
        if window is not None and window[1] < FIRST_DAYS[FACTS]:
            return "beyond_history"
        if self._budget <= 0:
            log.info("want %s: CIK %s declined not_covered: the want was already sent the "
                     "%d facts one want is answered with", want.want_id, cik,
                     MOST_FACTS)  # fmt: skip
            return "not_covered"
        try:
            sent = await self._record_facts(cik, None, window, want.want_id)
        except Failed as failed:
            if not isinstance(failed, Absent):
                log.warning("want %s: CIK %s's facts not read: %s", want.want_id, cik, failed)
            return "source_silent"
        return "" if sent else "source_silent"

    def _count(self, counter: str, document: str, held: int) -> None:
        """Count what a document held and was not recorded, once: a document
        read again replaces its own count."""
        counts = self._not_recorded.setdefault(counter, {})
        counts[document] = held
        setattr(self.status, counter, sum(counts.values()))

    async def _record_facts(
        self,
        cik: str,
        read: Submissions | None,
        window: tuple[date, date] | None = None,
        want_id: str = "",
    ) -> int:
        """Record a company's facts -- those filed in `window`, or all --
        against `want_id` where they answer one, in filed order; how many."""
        fetched, key = await self.fetch(edgar.DATA + edgar.facts_path(cik), FACTS_SOURCE)
        answer = fetched.json()
        stated, unread = facts.stated_facts(answer)
        self._count("unread_units", cik, unread)
        if window is not None:
            stated = [f for f in stated if window[0] <= f.filed <= window[1]]
        if want_id:
            if len(stated) > self._budget:
                log.info("want %s: CIK %s: %d facts beyond the %d one want is sent", want_id,
                         cik, len(stated) - self._budget, MOST_FACTS)  # fmt: skip
            stated = stated[: max(self._budget, 0)]
            self._budget -= len(stated)
        if not stated:
            return 0
        filer = read or Submissions(cik, str(answer.get("entityName", "")), (), (), (), ())
        company = await self.filer_id(filer)
        unconverted = (
            [] if company else [ops.AsReported(scheme=filings.CIK, code=cik, text=filer.name)]
        )
        rows: list[ReportedFact] = []
        for each in stated:
            rows.append(self._fact(company, cik, each, key, unconverted))
        self.raw.save_firsts()
        await self.wants.record("reported_facts", rows, FACTS, want_id)
        return len(rows)

    def _fact(
        self,
        company: str,
        cik: str,
        each: facts.Stated,
        key: str,
        unconverted: Sequence[ops.AsReported],
    ) -> ReportedFact:
        row_key = facts.row_key(cik, each.concept, each.unit, each.start, each.end)
        first, _ = self.raw.first(f"{row_key}@{each.accession}", f"{each.filed:%Y-%m}", key)
        how, unit = facts.unit_of(each.unit) or ("value", None)
        filed = datetime(each.filed.year, each.filed.month, each.filed.day, tzinfo=NEW_YORK)
        return filings.fact(
            company,
            each.concept,
            each.end,
            filings.ref(each.accession, each.form),
            dataset=self.wants.dataset(FACTS),
            row_key=row_key,
            period_start=each.start,
            amount=Money(each.value, str(unit)) if how == "amount" else None,
            value=UnitValue(value=each.value, unit=unit) if how == "value" else None,
            published_ns=_ns(filed),
            raw=self.plugin.raw_record(first),
            unconverted=unconverted,
        )

    # ── The days a want asks for ────────────────────────────────────────

    def _window(self, want: ops.ObservationsWantedEvent) -> tuple[date, date] | None:
        """The days a want asks for, New York's; None for the latest."""
        if want.business_date:
            day = date.fromisoformat(want.business_date)
            return day, day
        if want.valid_from_ns or want.valid_until_ns:
            start = datetime.fromtimestamp(want.valid_from_ns / 1e9, NEW_YORK).date()
            until = want.valid_until_ns - 1 if want.valid_until_ns else _ns(self.now())
            return start, datetime.fromtimestamp(until / 1e9, NEW_YORK).date()
        return None

    @staticmethod
    def _asked(want: ops.ObservationsWantedEvent, each: Stated) -> bool:
        if want.business_date:
            return each.filed.isoformat() == want.business_date
        if want.valid_from_ns and each.accepted_ns < want.valid_from_ns:
            return False
        return not (want.valid_until_ns and each.accepted_ns >= want.valid_until_ns)

    async def _chosen(
        self,
        want: ops.ObservationsWantedEvent,
        cik: str,
        first_day: date = FIRST_DAY,
        forms: Callable[[Stated], bool] = lambda _: True,
        latest: int = 1,
    ) -> tuple[Submissions, list[tuple[Stated, str]]] | str:
        """A company's submissions and the filings of `forms` a want asks for,
        each with the answer it was read from -- the latest alone where it
        asks for the latest, reading older pages where its range reaches
        back -- or the reason it is declined."""
        try:
            read, key = await self.submissions(cik)
        except Failed as failed:
            log.warning("want %s: CIK %s not read: %s", want.want_id, cik, failed)
            return "source_silent"
        window = self._window(want)
        listed = [f for f in read.filings if forms(f)]
        if window is None:
            chosen = [(f, key) for f in listed[:latest]]
        else:
            start, end = window
            if end < first_day:
                return "beyond_history"
            chosen = [(f, key) for f in listed if self._asked(want, f)]
            oldest_recent = read.filings[-1].filed if read.filings else date.max
            if start < oldest_recent:
                for page in read.pages:
                    if page.last < start or page.first > end:
                        continue
                    try:
                        stated, page_key = await self.older(cik, page)
                    except Failed as failed:
                        log.warning("want %s: %s not read: %s", want.want_id, page.name, failed)
                        continue
                    chosen.extend(
                        (f, page_key) for f in stated if forms(f) and self._asked(want, f)
                    )
        if not chosen:
            first = min([p.first for p in read.pages] + [f.filed for f in read.filings[-1:]],
                        default=None)  # fmt: skip
            if window is not None and first is not None and window[1] < first:
                return "beyond_history"
            return "source_silent"
        return read, chosen

    async def _record_company(self, want: ops.ObservationsWantedEvent, cik: str) -> str:
        """Record a company's filings that a want asks for, against it; the
        reason it is declined, or empty where a filing was recorded."""
        found = await self._chosen(want, cik)
        if isinstance(found, str):
            return found
        read, chosen = found
        rows: list[Filing] = []
        by_key: dict[str, list[Stated]] = {}
        for each, held in chosen[:MOST_FILINGS]:
            by_key.setdefault(held, []).append(each)
        for held, stated in by_key.items():
            rows.extend(await self.convert(read, stated, held))
        await self.record(rows, want.want_id)
        return ""

    # ── edgar_13f ───────────────────────────────────────────────────────

    async def _wanted_13f(self, want: ops.ObservationsWantedEvent, cik: str) -> str:
        """Record a manager's 13Fs that a want asks for; the reason it is
        declined, or empty where a report was recorded."""
        found = await self._chosen(
            want, cik, FIRST_DAYS[HOLDINGS], lambda f: _base(f.form) == THIRTEEN_F
        )
        if isinstance(found, str):
            return found
        read, chosen = found
        try:
            sent = await self._record_13f(cik, read, [f for f, _ in chosen], want.want_id)
        except Failed as failed:
            log.warning("want %s: CIK %s's 13F not read: %s", want.want_id, cik, failed)
            return "source_silent"
        return "" if sent else "source_silent"

    async def _record_13f(
        self, cik: str, read: Submissions, stated: Sequence[Stated], want_id: str = ""
    ) -> int:
        """Record each 13F's report and holdings, against `want_id` where they
        answer one; how many reports."""
        sent = 0
        for each in stated:
            if await self._report(cik, read, each, want_id):
                sent += 1
        return sent

    async def _report(self, cik: str, read: Submissions, each: Stated, want_id: str) -> bool:
        """One 13F recorded: its report and a holding per security; False
        where it states no period or lists no information table."""
        index, _ = await self.fetch(
            edgar.WWW + edgar.filing_path(cik, each.accession), DOCUMENTS_SOURCE
        )
        name = holdings.table_of(index.json())
        if not name or not each.report:
            log.info("CIK %s: 13F %s lists no information table or period", cik, each.accession)
            return False
        table, key = await self.fetch(
            edgar.WWW + edgar.filing_path(cik, each.accession, name), DOCUMENTS_SOURCE
        )
        primary: bytes | None = None
        if each.form.strip().upper().endswith("/A"):
            try:
                doc, _ = await self.fetch(
                    edgar.WWW + edgar.filing_path(cik, each.accession, holdings.PRIMARY),
                    DOCUMENTS_SOURCE,
                )
                primary = doc.body
            except Absent:
                primary = None
        try:
            rows = holdings.table_rows(table.body)
        except ValueError as unread:
            log.warning("CIK %s: 13F %s's table not read: %s", cik, each.accession, unread)
            return False
        held, options = holdings.held_of(rows, each.filed)
        self._count("put_call_rows", each.accession, options)
        holder = await self.filer_id(read)
        first, _ = self.raw.first(f"13f:{each.accession}", f"{each.filed:%Y-%m}", key)
        self.raw.save_firsts()
        report = filings.holdings_report(
            holder,
            filings.ref(each.accession, each.form),
            "form_13f",
            each.report,
            dataset=self.wants.dataset(HOLDINGS),
            complete=holdings.complete_of(each.form, primary),
            valid_from_ns=each.accepted_ns,
            published_ns=each.accepted_ns,
            raw=self.plugin.raw_record(first),
            unconverted=(
                [] if holder else [ops.AsReported(scheme=filings.CIK, code=cik, text=read.name)]
            ),
        )
        lines: list[Holding] = []
        for row in held:
            security = await self._security(row)
            line = filings.holding(
                report,
                security,
                security or f"row{row.position}",
                shares=row.amount if row.kind != "PRN" else None,
                market_value=Money(row.value, "USD"),
                unconverted=(
                    [] if security else [ops.AsReported(text=f"{row.issuer}, {row.title}")]
                ),
            )
            if row.kind == "PRN":
                line = replace(
                    line, quantity=UnitValue(value=row.amount, unit=ops.VALUE_UNIT_PRINCIPAL)
                )
            lines.append(line)
        await self.wants.record("holdings_reports", [report], HOLDINGS, want_id)
        if lines:
            await self.wants.record("holdings", lines, HOLDINGS, want_id)
        return True

    async def _security(self, row: holdings.Row) -> str:
        """The deployment's record for a 13F's security: by its FIGI where the
        row states one, else by its CUSIP as a key; empty where none holds
        it, reported missing once, and never minted."""
        named = ("figi", row.figi) if row.figi else (filings.CUSIP, row.cusip)
        if not named[1]:
            return ""
        if named in self._securities:
            return self._securities[named]
        identifier = ops.Identifier(scheme=named[0], value=named[1])
        found, reason = "", ops.MISS_REASON_NOT_FOUND
        try:
            answer = await self.resolve_identifier(identifiers=[identifier])
            if answer.found:
                found = answer.instrument_id
            elif answer.miss_reason:
                reason = answer.miss_reason
        except CallFailed as failed:
            log.info("%s %s not resolved: %s", named[0], named[1], failed)
        if found:
            self._securities[named] = found
        elif named not in self._missed:
            self._missed.add(named)
            await self.report_missing_instrument(
                source=SOURCE, identifiers=[identifier], as_of_ns=_ns(self.now()), reason=reason
            )
        return found

    # ── edgar_dividends ─────────────────────────────────────────────────

    async def code_of(self, security: str, want_id: str) -> str:
        """A wanted security's one code, as SEC's ticker map writes it (a
        class `BRK-B`), from its record's tickers and symbols; empty, the
        reason logged, where it has none or several. NotGranted where the
        deployment lets this plugin read no instrument record."""
        if security in self._codes:
            return self._codes[security]
        why, code = "", ""
        try:
            answer = await self.resolve_instrument(instrument_id=security)
        except CallFailed as failed:
            answer, why = None, f"its record was not read: {failed.kind}"
        if answer is not None and not answer.found:
            why = "no record"
        elif answer is not None:
            codes = sorted(
                {
                    re.sub(r"[./]", "-", i.value.strip().upper())
                    for i in answer.instrument.identifiers
                    if i.scheme in ("ticker", "symbol") and i.value.strip()
                }
            )
            if len(codes) == 1:
                code = codes[0]
            else:
                why = f"several symbols {', '.join(codes)}" if codes else "no ticker or symbol"
        if not code:
            log.info("want %s: %s not covered: %s", want_id, security, why)
            return ""
        self._codes[security] = code
        return code

    async def _wanted_dividends(self, want: ops.ObservationsWantedEvent, security: str) -> str:
        """Record the dividends a security's issuer declared in the 8-Ks a want
        asks for; the reason it is declined, or empty where one was recorded."""
        window = self._window(want)
        if window is not None and window[1] < FIRST_DAYS[DIVIDENDS]:
            return "beyond_history"
        try:
            code = await self.code_of(security, want.want_id)
        except NotGranted:
            return "not_entitled"
        cik = (await self.tickers()).get(code, "") if code else ""
        if not cik:
            if code:
                log.info("want %s: %s not covered: SEC maps no CIK to %s", want.want_id,
                         security, code)  # fmt: skip
            return "not_covered"
        found = await self._chosen(
            want,
            cik,
            FIRST_DAYS[DIVIDENDS],
            lambda f: _base(f.form) == "8-K" and any(i in dividends.ITEMS for i in f.items),
            latest=LATEST_8KS,
        )
        if isinstance(found, str):
            return found
        read, chosen = found
        rows: list[CorporateActionAnnounced] = []
        for each, _ in chosen:
            try:
                row = await self._dividend(cik, read, each, security)
            except Failed as failed:
                log.warning("want %s: 8-K %s not read: %s", want.want_id, each.accession, failed)
                continue
            if row is not None:
                rows.append(row)
                if window is None:
                    break
        if not rows:
            return "source_silent"
        await self.wants.record("corporate_actions", rows, DIVIDENDS, want.want_id)
        return ""

    async def _dividend(
        self, cik: str, read: Submissions, each: Stated, security: str
    ) -> CorporateActionAnnounced | None:
        """The dividend an 8-K's exhibit 99 declares by the rule, or None,
        counted where it mentions one without its terms."""
        index, _ = await self.fetch(
            edgar.WWW + edgar.filing_path(cik, each.accession), DOCUMENTS_SOURCE
        )
        mentioned = False
        for name in dividends.exhibits_of(index.json()):
            exhibit, key = await self.fetch(
                edgar.WWW + edgar.filing_path(cik, each.accession, name), DOCUMENTS_SOURCE
            )
            said = dividends.declared_in(exhibit.text)
            if said is None:
                mentioned = mentioned or dividends.mentions(exhibit.text)
                continue
            issuer = await self.filer_id(read)
            first, _ = self.raw.first(f"8k:{each.accession}", f"{each.filed:%Y-%m}", key)
            self.raw.save_firsts()
            return filings.dividend(
                security,
                issuer,
                Money(said.amount, "USD"),
                dataset=self.wants.dataset(DIVIDENDS),
                row_key=f"{each.accession}:{security}",
                ex_date=said.ex_date,
                declared_date=said.declared,
                record_date=said.record,
                payment_date=said.payable,
                rule=dividends.RULE,
                filed_in=filings.ref(each.accession, each.form),
                valid_from_ns=each.accepted_ns,
                published_ns=each.accepted_ns,
                raw=self.plugin.raw_record(first),
                unconverted=(
                    [] if issuer else [ops.AsReported(scheme=filings.CIK, code=cik, text=read.name)]
                ),
            )
        self._count("without_terms", each.accession, 1 if mentioned else 0)
        return None
