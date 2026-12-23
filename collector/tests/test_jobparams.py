from datetime import date

import pytest

from finminer_collector.jobparams import resolve_range

D = date(2026, 12, 23)


def test_backfill_range_from_params():
    assert resolve_range({"from": "2004-01-02", "to": "2026-12-22"}, None, "t") == (date(2004, 1, 2), date(2026, 12, 22))


def test_target_date_alone_is_one_day():
    assert resolve_range({}, D, "t") == (D, D)


def test_lookback_days_from_target_date():
    assert resolve_range({"lookback_days": 14}, D, "t") == (date(2026, 12, 9), D)


@pytest.mark.parametrize("params", [{"lookback_days": -1}, {"lookback_days": 99999}, {"from": "2026-12-24"}])
def test_invalid_ranges_are_rejected(params):
    with pytest.raises(ValueError):
        resolve_range(params, D, "t")


def test_missing_end_is_rejected():
    with pytest.raises(ValueError):
        resolve_range({}, None, "t")
