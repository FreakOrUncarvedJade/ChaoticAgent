from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def escape_ics(value: str) -> str:
    text = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def fold_line(line: str) -> str:
    if len(line.encode("utf-8")) <= 75:
        return line
    parts: list[str] = []
    current = ""
    limit = 75
    for char in line:
        if len(current.encode("utf-8")) + len(char.encode("utf-8")) > limit:
            parts.append(current)
            current = char
            limit = 74  # continuation lines start with a space
        else:
            current += char
    parts.append(current)
    return "\r\n ".join(parts)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _local(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=tz)


def build_calendar(*, team_name: str, timezone: str, events: list[dict]) -> str:
    tz = ZoneInfo(timezone)
    now = datetime.now(UTC)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SSA//Workforce//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_ics(team_name)} 班表",
    ]
    for event in events:
        start = _local(event["date"], event["start_time"], tz)
        end = _local(event["date"], event["end_time"], tz)
        if end <= start:
            end += timedelta(days=1)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{event['employee_id']}-{event['date'].isoformat()}@ssa-workforce",
                f"DTSTAMP:{_stamp(now)}",
                f"DTSTART:{_stamp(start)}",
                f"DTEND:{_stamp(end)}",
                f"SUMMARY:班次 {escape_ics(event['shift_id'])}",
                f"DESCRIPTION:{escape_ics(team_name)} {event['start_time']}-{event['end_time']}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"
