"""The catalogue, from code, as the deployment approves it."""

from __future__ import annotations

from meridian.plugin.v1 import operations_pb2 as ops

from sec_edgar.declaration import DECLARATION
from sec_edgar.declared import TERMS

PUSH_PULL = ["OBSERVATION_MODE_PUSH", "OBSERVATION_MODE_PULL"]


def test_four_datasets_each_its_kind() -> None:
    held = {d.key: d for d in DECLARATION.catalogue}
    assert list(held) == ["edgar_filings", "edgar_facts", "edgar_13f", "edgar_dividends"]
    kinds = {key: list(d.data_types) for key, d in held.items()}
    assert kinds == {
        "edgar_filings": ["meridian.v1.Filing"],
        "edgar_facts": ["meridian.v1.ReportedFact"],
        "edgar_13f": ["meridian.v1.HoldingsReport", "meridian.v1.Holding"],
        "edgar_dividends": ["meridian.v1.CorporateActionAnnounced"],
    }
    modes = {key: [ops.ObservationMode.Name(m) for m in d.modes] for key, d in held.items()}
    assert modes == {
        "edgar_filings": PUSH_PULL,
        "edgar_facts": PUSH_PULL,
        "edgar_13f": PUSH_PULL,
        "edgar_dividends": ["OBSERVATION_MODE_PULL"],
    }
    # Filings, facts and dividends arrive when filed; a 13F each quarter.
    assert {key: d.cadence for key, d in held.items()} == {
        "edgar_filings": 0, "edgar_facts": 0, "edgar_13f": 7_776_000, "edgar_dividends": 0,
    }  # fmt: skip
    # From 1994, 2009 (XBRL), mid-2013 (the XML information table) and 2001.
    assert held["edgar_filings"].history > held["edgar_dividends"].history
    assert held["edgar_dividends"].history > held["edgar_facts"].history
    assert held["edgar_facts"].history > held["edgar_13f"].history > 4_800


def test_each_as_filings_is_declared() -> None:
    for each in DECLARATION.catalogue:
        assert each.vendor == "U.S. Securities and Exchange Commission (EDGAR)"
        assert each.day_time_zone == "America/New_York" and not each.calendar_id
        assert not each.venue_id and each.gap_recovery == "backfill"
        assert each.terms_and_pricing == TERMS


def test_secs_terms_in_words_and_no_licence() -> None:
    assert len(TERMS) <= 2000
    assert "User-Agent" in TERMS and "10 requests a second" in TERMS
    assert "seal" in TERMS


def test_the_answers_are_kept_in_storage() -> None:
    assert DECLARATION.storage is not None
    assert [k.name for k in DECLARATION.storage.kinds] == ["responses"]
