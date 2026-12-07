"""The filings: the watchlist's pushed as they arrive, recorded once; any
company's pulled when wanted; each filer named by its CIK; and what is
declined, and why."""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from meridian.errors import NotGranted
from meridian.operations import as_decimal
from meridian.plugin.v1 import operations_pb2 as ops
from meridian.receive import Heard

from sec_edgar.edgar import DATA, WWW, SyntheticApi, submissions_path
from sec_edgar.feed import NEW_YORK, accepted_ns, kind_of, stated_in

from conftest import (
    ARRIVING,
    AT,
    CONTOSO,
    DIVIDEND,
    DIVIDENDS,
    FABRIKAM,
    FACT,
    FACTS,
    FILINGS,
    HOLDINGS,
    LITWARE,
    NORTHWIND,
    REPORT,
    TAILSPIN,
    UNHELD_CUSIP,
    Arriving,
    feed,
    lake,
    sent,
    sent_rows,
    want,
)


def _ns(moment: datetime) -> int:
    return int(moment.timestamp()) * 10**9


async def test_a_watchlist_companys_new_filing_is_recorded_once(tmp_path: Path) -> None:
    recorder = lake()
    api = Arriving()
    started = AT - timedelta(hours=3)
    work = feed(tmp_path, recorder, watchlist=[CONTOSO], api=api, at=started)
    first = await work.check()
    assert first.recorded == 3 and not first.restated
    # Contoso files an 8-K at 08:30 New York time; the next check sends it alone.
    api.arrived = True
    work.now = lambda: AT
    second = await work.check()
    assert (second.recorded, second.restated, second.unchanged) == (1, 0, 0)
    assert sent(recorder)[-1].filing.accession_number == ARRIVING
    # Read again, nothing is sent: the lake already holds it.
    before = len(sent(recorder))
    third = await work.check()
    assert (third.recorded, third.restated, third.unchanged) == (0, 0, 0)
    assert len(sent(recorder)) == before
    # Its arrival is the Lag tab's: accepted 13:30 UTC, recorded 15:00.
    assert work.status.lags == [90 * 60]


async def test_a_restart_reads_again_and_changes_nothing(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[NORTHWIND, CONTOSO]).check()
    # A new process, the same storage: each filing names the answer it was
    # first read from, so the lake answers every one unchanged.
    later = feed(tmp_path, recorder, watchlist=[NORTHWIND, CONTOSO], at=AT + timedelta(hours=1))
    again = await later.check()
    assert again.unchanged == 10 and not again.recorded and not again.restated


async def test_a_filing_as_recorded(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[NORTHWIND]).check()
    rows = {f.filing.accession_number: f for f in sent(recorder)}
    assert len(rows) == 7, "the recent filings: the older page is read only when wanted"
    eight_k = rows["0000900000-26-000041"]
    assert eight_k.filing.form == "8-K" and eight_k.kind == ops.FILING_KIND_CURRENT_REPORT
    assert list(eight_k.items) == ["2.02", "9.01"]
    assert eight_k.filed_date == "2026-11-20" and eight_k.period_of_report == "2026-11-19"
    meta = eight_k.meta
    assert meta.row_key == "0000900000-26-000041"
    assert meta.source.dataset == FILINGS
    assert [(s.entity_id, s.role) for s in meta.subjects] == [
        ("ENT-NORTHWIND", ops.SUBJECT_ROLE_FILER)
    ]
    # SEC accepted it at 16:05:31 New York time, its valid and published time.
    accepted = _ns(datetime(2026, 11, 20, 16, 5, 31, tzinfo=NEW_YORK))
    assert meta.valid_from_ns == accepted
    assert [(t.kind, t.at_ns) for t in meta.source_times] == [
        (ops.SOURCE_TIME_KIND_PUBLISHED, accepted)
    ]
    assert meta.raw.instance_id == "sec-edgar" and meta.raw.key.startswith("responses/2026-11/")
    assert meta.raw.key.endswith("-CIK0900000001.json.gz")
    assert work_kinds(rows) == {
        "10-Q": ops.FILING_KIND_QUARTERLY_REPORT,
        "4": ops.FILING_KIND_OWNERSHIP,
        "DEF 14A": ops.FILING_KIND_PROXY,
        "10-K": ops.FILING_KIND_ANNUAL_REPORT,
        "SC 13G/A": ops.FILING_KIND_BENEFICIAL_OWNERSHIP,
        "8-K": ops.FILING_KIND_CURRENT_REPORT,
    }
    # No 13G states a period, and none is made up.
    assert rows["0000950103-26-002210"].period_of_report == ""


def work_kinds(rows: dict[str, ops.Filing]) -> dict[str, int]:
    return {f.filing.form: f.kind for f in rows.values()}


async def test_a_filer_is_named_by_its_cik_and_its_former_names_kept(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=["ZZNW"])
    await work.check()
    asked = recorder.on("ResolveCompany")
    assert [(i.scheme, i.value) for i in asked[0].identifiers] == [("cik", NORTHWIND)]
    held = work.status.filers[NORTHWIND]
    assert held.entry == "ZZNW" and held.company_id == "ENT-NORTHWIND"
    assert held.name == "Northwind Instruments Corp" and held.tickers == ("ZZNW",)
    assert held.former_names == (
        "NORTHWIND LABS INC (2004-06-01 to 2019-03-14)",
        "NORTHWIND LABORATORIES INC (1996-02-12 to 2004-05-28)",
    )
    assert WWW + "/files/company_tickers.json" in work.api.asked  # type: ignore[attr-defined]


async def test_a_filer_not_held_is_kept_as_reported(tmp_path: Path) -> None:
    recorder = lake(held={CONTOSO: "ENT-CONTOSO"})
    work = feed(tmp_path, recorder, watchlist=[NORTHWIND])
    done = await work.check()
    assert done.recorded == 7, "recorded all the same"
    row = sent(recorder)[0]
    assert not row.meta.subjects
    assert [(u.scheme, u.code, u.text) for u in row.meta.unconverted] == [
        ("cik", NORTHWIND, "Northwind Instruments Corp")
    ]
    assert work.status.filers[NORTHWIND].miss == "not held"
    # Reported missing, as any miss is, once.
    (missed,) = recorder.on("ReportMissingInstrument")
    assert [(i.scheme, i.value) for i in missed.identifiers] == [("cik", NORTHWIND)]
    assert missed.reason == ops.MISS_REASON_NOT_FOUND and missed.source == "sec-edgar"
    await work.check()
    assert len(recorder.on("ReportMissingInstrument")) == 1


async def test_an_entry_naming_no_company_is_said_and_skipped(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=["NOPE", "12345678901", CONTOSO])
    done = await work.check()
    assert done.recorded == 3
    assert work.status.unread == {
        "NOPE": "no ticker SEC maps to a CIK",
        "12345678901": "not a CIK: more than ten digits",
    }


async def test_a_non_watchlist_company_is_fetched_when_wanted(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[CONTOSO])
    await work.on_observations_wanted(want("w-day", ["ENT-FABRIKAM"], day="2026-11-12"))
    rows = sent(recorder)
    assert [r.filing.accession_number for r in rows] == ["0001628280-26-071510"]
    assert recorder.on("RecordFilings")[0].want_id == "w-day"
    assert DATA + submissions_path(FABRIKAM) in work.api.asked  # type: ignore[attr-defined]
    assert work.wants.sent_to("edgar_filings").recorded == 1
    # Its latest, asked with no date.
    await work.on_observations_wanted(want("w-latest", ["ENT-FABRIKAM"]))
    assert sent(recorder)[-1].filing.accession_number == "0001628280-26-071510"


async def test_a_range_reaching_back_reads_the_older_page(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    since = _ns(datetime(2019, 1, 1, tzinfo=NEW_YORK))
    until = _ns(datetime(2026, 1, 1, tzinfo=NEW_YORK))
    await work.on_observations_wanted(
        want("w-range", ["ENT-NORTHWIND"], valid_from_ns=since, valid_until_ns=until)
    )
    rows = sent(recorder)
    assert [r.filing.accession_number for r in rows] == [
        "0000900000-25-000044",
        "0000900000-19-000009",
    ]
    assert all("submissions-001" in r.meta.raw.key for r in rows)
    assert rows[1].items == ["5.03", "9.01"]


async def test_what_is_declined_and_why(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(
        want("w-1", ["ENT-UNKNOWN", "ENT-FABRIKAM", "ENT-CONTOSO"], day="2026-11-01")
    )
    await work.on_observations_wanted(want("w-2", ["ENT-NORTHWIND"], day="1995-06-01"))
    await work.on_observations_wanted(want("w-3", ["ENT-NORTHWIND"], day="1990-06-01"))
    await work.on_observations_wanted(
        want("w-4", ["ENT-CONTOSO"], data_type="meridian.v1.Price", day="2026-11-18")
    )
    declined = {
        (d.want_id, s.entity_id): d.reason for d in recorder.on("DeclineWant") for s in d.subjects
    }
    assert declined == {
        ("w-1", "ENT-UNKNOWN"): ops.UNANSWERED_REASON_NOT_COVERED,
        ("w-1", "ENT-FABRIKAM"): ops.UNANSWERED_REASON_SOURCE_SILENT,
        ("w-1", "ENT-CONTOSO"): ops.UNANSWERED_REASON_SOURCE_SILENT,
        ("w-2", "ENT-NORTHWIND"): ops.UNANSWERED_REASON_BEYOND_HISTORY,
        ("w-3", "ENT-NORTHWIND"): ops.UNANSWERED_REASON_BEYOND_HISTORY,
        ("w-4", "ENT-CONTOSO"): ops.UNANSWERED_REASON_NOT_COVERED,
    }
    assert not sent(recorder)


async def test_a_standing_want_keeps_a_company_current(tmp_path: Path) -> None:
    recorder = lake()
    api = Arriving()
    work = feed(tmp_path, recorder, api=api)
    await work.on_observations_wanted(want("w-standing", ["ENT-CONTOSO"], standing=True))
    assert work.standing == {"ENT-CONTOSO": CONTOSO}
    api.arrived = True
    done = await work.check()
    assert ARRIVING in {r.filing.accession_number for r in sent(recorder)}
    assert done.recorded >= 1
    # The lake withdraws it: Contoso is no longer kept current.
    await work.on_want_withdrawn(
        Heard(row="WantWithdrawn", message=ops.WantWithdrawnEvent(want_id="w-standing"))
    )
    assert work.standing == {} and await work.current() == []


async def test_a_missing_or_malformed_user_agent_asks_nothing(tmp_path: Path) -> None:
    for problem in ("is not set", "names no contact email address"):
        recorder = lake()
        api = SyntheticApi(lambda: AT)
        api.mode = "live"
        work = feed(tmp_path, recorder, watchlist=[CONTOSO], api=api, waiting=problem)
        assert (await work.check()).recorded == 0
        await work.on_observations_wanted(want("w-1", ["ENT-CONTOSO"], day="2026-11-18"))
        assert api.asked == [] and not sent(recorder)
        (declined,) = recorder.on("DeclineWant")
        assert declined.reason == ops.UNANSWERED_REASON_NOT_COVERED
        assert work.waiting == problem


def test_forms_kinds_and_acceptance() -> None:
    assert kind_of("10-K/A") == "FILING_KIND_ANNUAL_REPORT"
    assert kind_of("20-F") == "FILING_KIND_ANNUAL_REPORT"
    assert kind_of("6-K") == "FILING_KIND_CURRENT_REPORT"
    assert kind_of("424B2") == "FILING_KIND_REGISTRATION"
    assert kind_of("S-1/A") == "FILING_KIND_REGISTRATION"
    assert kind_of("13F-HR") == "FILING_KIND_HOLDINGS_REPORT"
    assert kind_of("SCHEDULE 13D/A") == "FILING_KIND_BENEFICIAL_OWNERSHIP"
    assert kind_of("CORRESP") == "FILING_KIND_OTHER"
    # EDGAR's acceptance is UTC, as its Z says.
    assert accepted_ns("2026-11-20T21:05:31.000Z") == _ns(
        datetime(2026, 11, 20, 16, 5, 31, tzinfo=NEW_YORK)
    )
    assert accepted_ns("") == 0


def test_acceptance_is_utc_and_the_day_is_new_yorks() -> None:
    """Two of Apple's filings (CIK 320193) as EDGAR states them: each filing's
    header gives its acceptance in Eastern time (20261119183021 and
    20261116164916), and the submissions JSON gives the same instants in
    UTC. Only the accession number, acceptance and filing day are theirs."""
    table = {
        "accessionNumber": ["0001140361-26-044952", "0001921094-26-001188"],
        "acceptanceDateTime": ["2026-11-19T23:30:21.000Z", "2026-11-16T21:49:16.000Z"],
        "filingDate": ["2026-11-19", "2026-11-16"],
    }
    late, earlier = stated_in(table)
    assert late.accepted_ns == _ns(datetime(2026, 11, 19, 23, 30, 21, tzinfo=UTC))
    assert late.accepted_ns == _ns(datetime(2026, 11, 19, 18, 30, 21, tzinfo=NEW_YORK))
    assert earlier.accepted_ns == _ns(datetime(2026, 11, 16, 16, 49, 16, tzinfo=NEW_YORK))
    # The business day is New York's: each filing's day is its acceptance's
    # day in Eastern time.
    for each in (late, earlier):
        accepted = datetime.fromtimestamp(each.accepted_ns / 1e9, NEW_YORK)
        assert accepted.date() == each.filed
    assert late.filed == date(2026, 11, 19)


RECORDED = Path(__file__).parent / "recorded" / "CIK0000320193.json"


def test_a_real_submissions_response_reads_whole_and_in_utc() -> None:
    """Apple's submissions (CIK 320193) as data.sec.gov answered on
    2026-11-24, kept as received: every row of `filings.recent` reads, and
    the two filings whose headers were checked (20261119183021 and
    20261116164916, Eastern) carry the same instants, stated in UTC."""
    recent = json.loads(RECORDED.read_text())["filings"]["recent"]
    held = {each.accession: each for each in stated_in(recent)}
    assert len(held) == len(recent["accessionNumber"])
    late = held["0001140361-26-044952"]
    earlier = held["0001921094-26-001188"]
    assert late.accepted_ns == _ns(datetime(2026, 11, 19, 18, 30, 21, tzinfo=NEW_YORK))
    assert earlier.accepted_ns == _ns(datetime(2026, 11, 16, 16, 49, 16, tzinfo=NEW_YORK))
    assert (late.filed, earlier.filed) == (date(2026, 11, 19), date(2026, 11, 16))


# ── edgar_facts ─────────────────────────────────────────────────────────

REVENUES = f"{NORTHWIND}:us-gaap:Revenues:USD:2025-07-01:2025-09-30"
NET_INCOME = f"{NORTHWIND}:us-gaap:NetIncomeLoss:USD:2025-01-01:2025-12-31"


def facts_of(recorder: object) -> list[ops.ReportedFact]:
    return sent_rows(recorder, "RecordReportedFacts")  # type: ignore[arg-type]


async def test_a_watched_companys_facts_follow_its_periodic_report(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[NORTHWIND])
    await work.check()
    facts = facts_of(recorder)
    # Five facts and a sixth occurrence: the unit EDGAR states in square feet
    # is not recorded, but counted.
    assert len(facts) == 6
    assert work.status.unread_units == 1
    assert {f.meta.source.dataset for f in facts} == {FACTS}
    assert all(
        [(s.entity_id, s.role) for s in f.meta.subjects]
        == [("ENT-NORTHWIND", ops.SUBJECT_ROLE_FILER)]
        for f in facts
    )
    # Read once: a second check finds no new 10-K or 10-Q, and asks no facts.
    await work.check()
    asked = [u for u in work.api.asked if "companyfacts" in u]  # type: ignore[attr-defined]
    assert asked == [DATA + "/api/xbrl/companyfacts/CIK0900000001.json"]


async def test_a_fact_restated_is_its_next_version_naming_its_filing(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[NORTHWIND]).check()
    revenues = [f for f in facts_of(recorder) if f.meta.row_key == REVENUES]
    # In filed order: the 10-Q of 2025 first, then the 10-Q of 2026 restating it.
    assert [f.filing.accession_number for f in revenues] == [
        "0000900000-25-000044", "0000900000-26-000038"
    ]  # fmt: skip
    assert [f.filing.form for f in revenues] == ["10-Q", "10-Q"]
    assert [as_decimal(f.amount.amount) for f in revenues] == [126_400_000, 125_000_000]
    assert {f.amount.currency_code for f in revenues} == {"USD"}
    first = revenues[0]
    assert first.concept == "us-gaap:Revenues"
    assert (first.period_start, first.period_end) == ("2025-07-01", "2025-09-30")
    # Published as filed: the day's start in New York.
    filed = _ns(datetime(2025, 11, 6, tzinfo=NEW_YORK))
    assert [(t.kind, t.at_ns) for t in first.meta.source_times] == [
        (ops.SOURCE_TIME_KIND_PUBLISHED, filed)
    ]
    assert first.meta.raw.key.endswith("-companyfacts-CIK0900000001.json.gz")


async def test_a_fact_repeated_is_still_a_version(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[NORTHWIND])
    await work.check()
    repeated = [f for f in facts_of(recorder) if f.meta.row_key == NET_INCOME]
    assert [f.filing.accession_number for f in repeated] == [
        "0000900000-26-000012", "0000900000-26-000038"
    ]  # fmt: skip
    assert repeated[0].amount == repeated[1].amount
    # Four keys recorded; the restatement and the repeat each a next version.
    counts = work.wants.sent_to("edgar_facts")
    assert (counts.recorded, counts.restated, counts.unchanged) == (4, 2, 0)


async def test_each_unit_as_its_value(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[NORTHWIND]).check()
    held = {f.concept: f for f in facts_of(recorder)}
    eps = held["us-gaap:EarningsPerShareBasic"]
    # A currency per share is an amount in that currency, never a UnitValue.
    assert eps.HasField("amount") and not eps.HasField("value")
    assert str(as_decimal(eps.amount.amount)) == "0.42"
    assert eps.amount.currency_code == "USD"
    assert (
        eps.meta.row_key
        == f"{NORTHWIND}:us-gaap:EarningsPerShareBasic:USD/shares:2026-07-01:2026-09-30"
    )
    shares = held["dei:EntityCommonStockSharesOutstanding"]
    assert shares.value.unit == ops.VALUE_UNIT_SHARES
    assert as_decimal(shares.value.value) == 52_000_000
    assert shares.period_start == "" and shares.period_end == "2026-10-31"
    assert "us-gaap:AreaOfRealEstateProperty" not in held


def test_units_read_and_not_read() -> None:
    from sec_edgar.facts import unit_of

    assert unit_of("USD") == ("amount", "USD")
    assert unit_of("EUR/shares") == ("amount", "EUR")
    assert unit_of("shares") == ("value", ops.VALUE_UNIT_SHARES)
    assert unit_of("pure") == ("value", ops.VALUE_UNIT_RATIO)
    assert unit_of("sqft") is None and unit_of("USD/EUR") is None and unit_of("usd") is None


async def test_a_companys_facts_are_read_when_wanted(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(
        want("w-facts", ["ENT-NORTHWIND", "ENT-CONTOSO"], dataset=FACTS, data_type=FACT)
    )
    assert len(facts_of(recorder)) == 6
    assert {p.want_id for p in recorder.on("RecordReportedFacts")} == {"w-facts"}
    assert not sent(recorder), "no filing was asked for"
    # Contoso reports no XBRL facts EDGAR holds; a day before 2009 is beyond them.
    await work.on_observations_wanted(
        want("w-old", ["ENT-NORTHWIND"], dataset=FACTS, data_type=FACT, day="2008-06-02")
    )
    declined = {
        (d.want_id, s.entity_id): d.reason for d in recorder.on("DeclineWant") for s in d.subjects
    }
    assert declined == {
        ("w-facts", "ENT-CONTOSO"): ops.UNANSWERED_REASON_SOURCE_SILENT,
        ("w-old", "ENT-NORTHWIND"): ops.UNANSWERED_REASON_BEYOND_HISTORY,
    }
    # A day: the facts filed that day alone.
    await work.on_observations_wanted(
        want("w-day", ["ENT-NORTHWIND"], dataset=FACTS, data_type=FACT, day="2026-02-26")
    )
    day = [f for p in recorder.on("RecordReportedFacts") if p.want_id == "w-day" for f in p.facts]
    assert {f.filing.accession_number for f in day} == {"0000900000-26-000012"} and len(day) == 1


async def test_a_want_past_the_facts_cap_declines_the_rest_not_covered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import sec_edgar.feed

    monkeypatch.setattr(sec_edgar.feed, "MOST_FACTS", 4)
    recorder = lake()
    work = feed(tmp_path, recorder)
    with caplog.at_level(logging.INFO, logger="sec_edgar"):
        await work.on_observations_wanted(
            want("w-cap", ["ENT-NORTHWIND", "ENT-CONTOSO"], dataset=FACTS, data_type=FACT)
        )
    # Northwind's first four facts fill the want; Contoso is never read, and
    # is declined as a company this want does not cover, not as a silent one.
    assert len(facts_of(recorder)) == 4
    declined = {
        (d.want_id, s.entity_id): d.reason for d in recorder.on("DeclineWant") for s in d.subjects
    }
    assert declined == {("w-cap", "ENT-CONTOSO"): ops.UNANSWERED_REASON_NOT_COVERED}
    said = [r.getMessage() for r in caplog.records if "w-cap" in r.getMessage()]
    assert any("not_covered" in s and "4 facts" in s and CONTOSO in s for s in said), said


def test_a_long_concept_keeps_its_period_in_the_key() -> None:
    from sec_edgar.facts import row_key

    concept = "us-gaap:" + "A" * 140
    key = row_key(NORTHWIND, concept, "USD", "2025-01-01", "2025-12-31")
    assert len(key) <= 128 and key.endswith(":USD:2025-01-01:2025-12-31")
    other = row_key(NORTHWIND, concept + "B", "USD", "2025-01-01", "2025-12-31")
    assert key != other


# ── edgar_13f ───────────────────────────────────────────────────────────

Q3_2026 = "0000900004-26-000011"
Q3_2022 = "0000900004-22-000009"


def reports_of(recorder: object) -> list[ops.HoldingsReport]:
    return sent_rows(recorder, "RecordHoldingsReports")  # type: ignore[arg-type]


def holdings_of(recorder: object, accession: str = Q3_2026) -> dict[str, ops.Holding]:
    rows = sent_rows(recorder, "RecordHoldings")  # type: ignore[arg-type]
    return {h.meta.row_key.split(":", 1)[1]: h for h in rows if h.report_row_key == accession}


async def test_a_watched_managers_13f_is_one_complete_report(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[TAILSPIN])
    await work.check()
    reports = {r.meta.row_key: r for r in reports_of(recorder)}
    # Its two 13F-HRs; the 13F-NT holds no table, so its filing row alone.
    assert set(reports) == {Q3_2026, Q3_2022}
    report = reports[Q3_2026]
    assert report.kind == ops.HOLDINGS_REPORT_KIND_FORM_13F and report.complete
    assert report.report_date == "2026-09-30"
    assert (report.filing.accession_number, report.filing.form) == (Q3_2026, "13F-HR")
    assert report.meta.source.dataset == HOLDINGS
    assert [(s.entity_id, s.role) for s in report.meta.subjects] == [
        ("ENT-TAILSPIN", ops.SUBJECT_ROLE_HOLDER)
    ]
    assert report.meta.raw.key.endswith(
        f"-{Q3_2026.replace('-', '')}-tailspin-13f-2026q3-xml.json.gz"
    )
    assert "0000900004-26-000004" in {f.filing.accession_number for f in sent(recorder)}
    # Read once: a second check reads no table again.
    await work.check()
    tables = [u for u in work.api.asked if u.endswith(".xml")]  # type: ignore[attr-defined]
    assert len(tables) == 2


async def test_one_holding_per_security_its_rows_summed(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[TAILSPIN])
    await work.check()
    held = holdings_of(recorder)
    # Alpine on two rows (by other manager): one holding, shares and value summed.
    alpine = held["INS-ALPINE"]
    assert alpine.report_row_key == Q3_2026
    assert [(s.entity_id, s.role) for s in alpine.meta.subjects] == [
        ("ENT-TAILSPIN", ops.SUBJECT_ROLE_HOLDER), ("INS-ALPINE", ops.SUBJECT_ROLE_HELD)
    ]  # fmt: skip
    assert alpine.quantity.unit == ops.VALUE_UNIT_SHARES
    assert as_decimal(alpine.quantity.value) == 30_000
    assert as_decimal(alpine.market_value.amount) == 1_500_000
    assert alpine.market_value.currency_code == "USD"
    # A note held in principal.
    note = held["INS-BLUEYONDER-NOTE"]
    assert note.quantity.unit == ops.VALUE_UNIT_PRINCIPAL
    assert as_decimal(note.quantity.value) == 1_000_000
    # The put row is not recorded, and counted; the FIGI row resolved by its FIGI.
    assert set(held) == {"INS-ALPINE", "INS-BLUEYONDER-NOTE", "INS-CONTOSO", "row6"}
    assert work.status.put_call_rows == 1
    asked = [[(i.scheme, i.value) for i in p.identifiers] for p in recorder.on("ResolveIdentifier")]
    assert [("figi", "BBG00000CT01")] in asked
    assert [("cusip", "000000CT3")] not in asked


async def test_a_value_before_2023_is_in_thousands(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[TAILSPIN]).check()
    alpine = holdings_of(recorder, Q3_2022)["INS-ALPINE"]
    assert as_decimal(alpine.market_value.amount) == 1_200_000


async def test_a_cusip_is_used_as_a_key_and_never_sent(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[TAILSPIN]).check()
    asked = [[(i.scheme, i.value) for i in p.identifiers] for p in recorder.on("ResolveIdentifier")]
    assert [("cusip", UNHELD_CUSIP)] in asked
    unheld = holdings_of(recorder)["row6"]
    assert [(s.entity_id, s.role) for s in unheld.meta.subjects] == [
        ("ENT-TAILSPIN", ops.SUBJECT_ROLE_HOLDER)
    ]
    assert [(u.scheme, u.code, u.text) for u in unheld.meta.unconverted] == [
        ("", "", "WIDE WORLD IMPORTERS INC, CL A")
    ]
    # No CUSIP anywhere in a sent report or holding.
    cusips = (b"000000AS1", b"000000BY7", b"000000CT3", UNHELD_CUSIP.encode())
    for row in (*reports_of(recorder), *sent_rows(recorder, "RecordHoldings")):
        assert not any(c in row.SerializeToString() for c in cusips)
    (missed,) = [
        m for m in recorder.on("ReportMissingInstrument") if m.identifiers[0].scheme == "cusip"
    ]
    assert [(i.scheme, i.value) for i in missed.identifiers] == [("cusip", UNHELD_CUSIP)]


async def test_a_managers_13f_is_read_when_wanted(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(
        want("w-13f", ["ENT-TAILSPIN", "ENT-CONTOSO"], dataset=HOLDINGS, data_type=REPORT)
    )
    # The latest alone.
    assert [r.meta.row_key for r in reports_of(recorder)] == [Q3_2026]
    assert {p.want_id for p in recorder.on("RecordHoldings")} == {"w-13f"}
    await work.on_observations_wanted(
        want("w-2022", ["ENT-TAILSPIN"], dataset=HOLDINGS, data_type=REPORT, day="2022-11-14")
    )
    assert reports_of(recorder)[-1].meta.row_key == Q3_2022
    await work.on_observations_wanted(
        want("w-old", ["ENT-TAILSPIN"], dataset=HOLDINGS, data_type=REPORT, day="2012-02-14")
    )
    declined = {
        (d.want_id, s.entity_id): d.reason for d in recorder.on("DeclineWant") for s in d.subjects
    }
    assert declined == {
        ("w-13f", "ENT-CONTOSO"): ops.UNANSWERED_REASON_SOURCE_SILENT,
        ("w-old", "ENT-TAILSPIN"): ops.UNANSWERED_REASON_BEYOND_HISTORY,
    }


def test_an_amendment_is_complete_only_as_a_restatement() -> None:
    from sec_edgar.holdings import complete_of

    def doc(kind: str) -> bytes:
        return (
            '<edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler"><formData>'
            "<coverPage><isAmendment>Y</isAmendment><amendmentInfo>"
            f"<amendmentType>{kind}</amendmentType></amendmentInfo></coverPage>"
            "</formData></edgarSubmission>"
        ).encode()

    assert complete_of("13F-HR", None)
    assert complete_of("13F-HR/A", doc("RESTATEMENT"))
    assert not complete_of("13F-HR/A", doc("NEW HOLDINGS"))
    assert not complete_of("13F-HR/A", None)


# ── edgar_dividends ─────────────────────────────────────────────────────

OCTOBER = "0000900005-26-000031"
SINCE_JULY = _ns(datetime(2026, 7, 1, tzinfo=NEW_YORK))
UNTIL_NOVEMBER = _ns(datetime(2026, 11, 1, tzinfo=NEW_YORK))


def actions_of(recorder: object) -> list[ops.CorporateActionAnnounced]:
    return sent_rows(recorder, "RecordCorporateActions")  # type: ignore[arg-type]


def dividends_wanted(want_id: str, subjects: list[str], **kw: object) -> Heard:  # type: ignore[type-arg]
    return want(want_id, subjects, dataset=DIVIDENDS, data_type=DIVIDEND, **kw)  # type: ignore[arg-type]


async def test_a_dividend_declared_with_its_four_dates(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(
        dividends_wanted(
            "w-div", ["INS-LITWARE-B"], valid_from_ns=SINCE_JULY, valid_until_ns=UNTIL_NOVEMBER
        )
    )
    # Two 8-Ks with item 8.01 read: July's states no ex-date, so records nothing.
    (row,) = actions_of(recorder)
    assert work.status.without_terms == 1
    assert row.kind == ops.CORPORATE_ACTION_KIND_CASH_DIVIDEND
    assert str(as_decimal(row.amount_per_share.amount)) == "0.36"
    assert row.amount_per_share.currency_code == "USD"
    assert (row.declared_date, row.ex_date, row.record_date, row.payment_date) == (
        "2026-10-21", "2026-11-19", "2026-11-19", "2026-12-10"
    )  # fmt: skip
    assert (row.rule.definition, row.rule.version) == ("edgar_8k_dividend", 1)
    assert (row.filing.accession_number, row.filing.form) == (OCTOBER, "8-K")
    assert row.meta.row_key == f"{OCTOBER}:INS-LITWARE-B"
    assert row.meta.source.dataset == DIVIDENDS
    assert [(s.entity_id, s.role) for s in row.meta.subjects] == [
        ("INS-LITWARE-B", ops.SUBJECT_ROLE_SUBJECT), ("ENT-LITWARE", ops.SUBJECT_ROLE_ISSUER)
    ]  # fmt: skip
    assert row.meta.raw.key.endswith("-000090000526000031-lw-ex991-20261021-htm.json.gz")
    assert {p.want_id for p in recorder.on("RecordCorporateActions")} == {"w-div"}
    # Its ticker, written as SEC's map writes a class, found the issuer's CIK.
    assert DATA + submissions_path(LITWARE) in work.api.asked  # type: ignore[attr-defined]
    # The latest: October's.
    await work.on_observations_wanted(dividends_wanted("w-latest", ["INS-LITWARE-B"]))
    assert actions_of(recorder)[-1].meta.row_key == f"{OCTOBER}:INS-LITWARE-B"


async def test_what_dividends_are_declined_and_why(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(
        dividends_wanted("w-1", ["INS-UNKNOWN", "INS-ALPINE"], day="2026-10-22")
    )
    await work.on_observations_wanted(dividends_wanted("w-2", ["INS-LITWARE-B"], day="2000-05-01"))
    await work.on_observations_wanted(dividends_wanted("w-3", ["INS-LITWARE-B"], day="2026-07-23"))
    declined = {
        (d.want_id, s.entity_id): d.reason for d in recorder.on("DeclineWant") for s in d.subjects
    }
    assert declined == {
        # No record; a record with no ticker or symbol.
        ("w-1", "INS-UNKNOWN"): ops.UNANSWERED_REASON_NOT_COVERED,
        ("w-1", "INS-ALPINE"): ops.UNANSWERED_REASON_NOT_COVERED,
        ("w-2", "INS-LITWARE-B"): ops.UNANSWERED_REASON_BEYOND_HISTORY,
        # July's 8-K states no ex-date: never inferred.
        ("w-3", "INS-LITWARE-B"): ops.UNANSWERED_REASON_SOURCE_SILENT,
    }
    assert not actions_of(recorder)


async def test_dividends_are_declined_not_covered_where_no_instrument_may_be_read(
    tmp_path: Path,
) -> None:
    recorder = lake()

    def refused(params: ops.ResolveInstrumentParams) -> ops.ResolveInstrumentResult:
        raise NotGranted("ResolveInstrument", "no instrument read granted")

    recorder.answer("ResolveInstrument", refused)
    work = feed(tmp_path, recorder)
    await work.on_observations_wanted(dividends_wanted("w-1", ["INS-LITWARE-B"]))
    (declined,) = recorder.on("DeclineWant")
    assert declined.reason == ops.UNANSWERED_REASON_NOT_COVERED
    assert not actions_of(recorder)


async def test_dividends_are_never_pushed(tmp_path: Path) -> None:
    recorder = lake()
    await feed(tmp_path, recorder, watchlist=[LITWARE]).check()
    assert not actions_of(recorder)


def test_the_rule_reads_one_paragraph_stating_all_four_dates() -> None:
    from sec_edgar.dividends import RULE, declared_in

    assert RULE == ("edgar_8k_dividend", 1)
    said = declared_in(
        "<p>On Feb. 3, 2026, the Board declared a dividend of $1.05 per common share, payable "
        "March 12, 2026 to stockholders of record on February 20, 2026. The ex-dividend date "
        "is February 20, 2026.</p><p>Revenue was a record.</p>"
    )
    assert said is not None
    assert (str(said.amount), said.declared, said.ex_date, said.record, said.payable) == (
        "1.05", date(2026, 2, 3), date(2026, 2, 20), date(2026, 2, 20), date(2026, 3, 12)
    )  # fmt: skip
    # The dates split across paragraphs: not one statement.
    assert (
        declared_in(
            "<p>The Board declared on May 1, 2026 a dividend of $0.10 per share, payable June 1, "
            "2026.</p><p>Record date: May 15, 2026; ex-dividend date: May 15, 2026.</p>"
        )
        is None
    )
    # Two amounts: which is the dividend is not stated plainly.
    assert (
        declared_in(
            "<p>On May 1, 2026 the Board declared a dividend of $0.10 per share, up from $0.08 per "
            "share, payable June 1, 2026 to holders of record on May 15, 2026; ex-dividend date "
            "May 15, 2026.</p>"
        )
        is None
    )


# ── what was not recorded ───────────────────────────────────────────────


async def test_a_document_read_again_is_not_counted_again(tmp_path: Path) -> None:
    recorder = lake()
    work = feed(tmp_path, recorder, watchlist=[NORTHWIND, TAILSPIN])
    await work.check()
    for again in ("a", "b"):
        await work.on_observations_wanted(
            want(f"w-13f-{again}", ["ENT-TAILSPIN"], dataset=HOLDINGS, data_type=REPORT)
        )
        await work.on_observations_wanted(
            want(f"w-fact-{again}", ["ENT-NORTHWIND"], dataset=FACTS, data_type=FACT)
        )
        await work.on_observations_wanted(
            want(f"w-div-{again}", ["INS-LITWARE-B"], dataset=DIVIDENDS, data_type=DIVIDEND,
                 valid_from_ns=SINCE_JULY, valid_until_ns=UNTIL_NOVEMBER)
        )  # fmt: skip
    # Each document's rows not recorded are counted once, however often read.
    assert work.status.put_call_rows == 1
    assert work.status.unread_units == 1
    assert work.status.without_terms == 1
