"""Tell a re-sent ticket apart from a changed one."""
import re

from dateutil.parser import parse as parse_date

_EMPTY = {"", "N/A", "NA", "NONE", "-"}


def _date(value):
    text = str(value or "").strip()
    if text.upper() in _EMPTY:
        return ""
    try:
        return parse_date(text, dayfirst=True).date().isoformat()
    except (ValueError, OverflowError):
        return text.lower()


def _time(value):
    match = re.search(r"(\d{1,2}):?(\d{2})", str(value or ""))
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else ""


def _flight(value):
    text = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return "" if text in _EMPTY else text


def flight_differences(new_segments, old_segments):
    """What differs between two tickets on the same sectors.

    A value missing on either side is not a difference.
    """
    found = set()
    for new, old in zip(new_segments or [], old_segments or []):
        new_dep, old_dep = new.get("departure") or {}, old.get("departure") or {}
        pairs = (
            ("date", _date(new_dep.get("date")), _date(old_dep.get("date"))),
            ("time", _time(new_dep.get("time")), _time(old_dep.get("time"))),
            ("flight number", _flight(new.get("flight_number")), _flight(old.get("flight_number"))),
        )
        found.update(label for label, a, b in pairs if a and b and a != b)
    return sorted(found)
