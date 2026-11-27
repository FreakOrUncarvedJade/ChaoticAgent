from datetime import date

import pytest
from zoneinfo import ZoneInfoNotFoundError

from workforce.ics import build_calendar, escape_ics, fold_line


def test_escape_ics_special_characters():
    assert escape_ics("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"


def test_fold_line_respects_75_bytes():
    line = "DESCRIPTION:" + "班次说明" * 30
    folded = fold_line(line)
    physical = folded.split("\r\n")
    assert all(len(part.encode("utf-8")) <= 75 for part in physical)
    assert physical[0].startswith("DESCRIPTION:")
    assert all(part.startswith(" ") for part in physical[1:])


def test_calendar_uses_utc_and_handles_night_shift():
    body = build_calendar(
        team_name="A店",
        timezone="Asia/Shanghai",
        events=[
            {
                "employee_id": "e1",
                "date": date(2026, 12, 7),
                "shift_id": "morning",
                "start_time": "08:00",
                "end_time": "16:00",
            },
            {
                "employee_id": "e1",
                "date": date(2026, 12, 8),
                "shift_id": "night",
                "start_time": "22:00",
                "end_time": "06:00",
            },
        ],
    )
    assert "DTSTART:20261207T000000Z" in body
    assert "DTEND:20261207T080000Z" in body
    assert "DTEND:20261208T220000Z" in body
    assert "SUMMARY:班次 night" in body
    assert body.endswith("END:VCALENDAR\r\n")


def test_calendar_invalid_timezone_raises():
    with pytest.raises(ZoneInfoNotFoundError):
        build_calendar(team_name="A店", timezone="Bad/Zone", events=[])
