from pathlib import Path

import pytest

from data_service.demand import import_arrivals_csv, required_agents

CSV = Path(__file__).resolve().parents[2] / "data" / "processed" / "arrivals_30min.csv"


def test_zero_arrivals_needs_zero_agents():
    assert required_agents(0) == 0
    assert required_agents(-3) == 0


def test_more_arrivals_never_need_fewer_agents():
    values = [required_agents(n) for n in (1, 5, 10, 20, 26, 40)]
    assert values == sorted(values)
    assert values[4] >= 1


def test_required_agents_matches_reference_values():
    assert required_agents(1) == 1
    assert required_agents(26) == 6


def test_peak_interval_from_real_csv_is_bounded():
    import csv

    with CSV.open(encoding="utf-8-sig") as fh:
        peaks = [int(row["arrivals"]) for row in csv.DictReader(fh)]
    assert max(peaks) == 26
    assert 0 <= required_agents(max(peaks)) <= 200


def test_import_arrivals_csv_returns_rows():
    rows = import_arrivals_csv(CSV)
    assert len(rows) == 5219
    first = rows[0]
    assert first.date
    assert first.interval_start
    assert first.arrivals >= 0


def test_csv_missing_columns_is_rejected(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("date,arrivals\n2026-12-07,10\n", encoding="utf-8")
    with pytest.raises(ValueError):
        import_arrivals_csv(path)


def test_csv_header_only_returns_empty(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("date,interval_start,arrivals\n", encoding="utf-8")
    assert import_arrivals_csv(path) == []


def test_non_finite_params_raise():
    with pytest.raises(ValueError):
        required_agents(float("nan"))
