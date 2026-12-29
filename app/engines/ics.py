"""Calendar files (.ics, from Google Calendar, Outlook, Apple Calendar...) as a table.

One row per event: title, start, end, all day, time zone, location, description,
organizer, repeats. Times are written as they are in the file (no time-zone
conversion), like 2026-11-11 09:30. The table is read back and compared.

And the other way: a CSV or TSV table of events (one row each, with a title and
a start) becomes a calendar file that Google Calendar, Outlook and Apple
Calendar import. Column names are matched loosely (Subject, Start Date, Start
Time, Location, Notes... as Google Calendar's own CSV uses them), dates can be
written 2026-11-20, 20/11/2026 or 20 Nov 2026, and the new calendar is read back
and compared event by event.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from ..errors import ConversionError, VerificationError
from ..paths import long_path

COLUMNS = ["Title", "Start", "End", "All day", "Time zone", "Location", "Description", "Organizer", "Repeats"]


def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _when(value: str, params: dict) -> tuple[str, bool, str]:
    """(readable time, all day, time zone)."""
    tz = params.get("TZID", "")
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", v):
        return f"{v[:4]}-{v[4:6]}-{v[6:8]}", True, tz
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z?)", v)
    if not m:
        return v, False, tz
    y, mo, d, h, mi, s, z = m.groups()
    text = f"{y}-{mo}-{d} {h}:{mi}" + (f":{s}" if s and s != "00" else "")
    return text, False, "UTC" if z else tz


def _plus_duration(start: str, all_day: bool, duration: str) -> str:
    """The end, written like the start, from a start and an iCalendar DURATION (P1D, PT1H30M, P2W...)."""
    import datetime

    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", duration.strip())
    if not m or not any(m.groups()[1:]):
        return ""
    sign = -1 if m.group(1) == "-" else 1
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    delta = sign * datetime.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            begin = datetime.datetime.strptime(start, fmt)
        except ValueError:
            continue
        end = begin + delta
        if all_day and fmt == "%Y-%m-%d":
            return end.strftime("%Y-%m-%d")
        return end.strftime("%Y-%m-%d %H:%M" + (":%S" if end.second else ""))
    return ""


def read_events(text: str) -> list[dict]:
    lines = _unfold(text)
    if not any(line.strip().upper() == "BEGIN:VCALENDAR" for line in lines[:5]):
        raise ConversionError("This isn't a calendar file (.ics).")
    events: list[dict] = []
    cur: dict | None = None
    depth = 0  # alarms and other parts inside an event
    for line in lines:
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *rest = head.split(";")
        name = name.upper()
        params = {}
        for p in rest:
            if "=" in p:
                k, v = p.split("=", 1)
                params[k.upper()] = v.strip('"')
        if name == "BEGIN":
            if value.strip().upper() == "VEVENT":
                cur, depth = {c: "" for c in COLUMNS}, 0
            elif cur is not None:
                depth += 1
            continue
        if name == "END":
            if value.strip().upper() == "VEVENT" and cur is not None:
                duration = cur.pop("_duration", "")
                if not cur["End"] and duration and cur["Start"]:
                    cur["End"] = _plus_duration(cur["Start"], cur["All day"] == "yes", duration)
                events.append(cur)
                cur = None
            elif cur is not None:
                depth -= 1
            continue
        if cur is None or depth:
            continue
        if name == "SUMMARY":
            cur["Title"] = _unescape(value)
        elif name in ("DTSTART", "DTEND"):
            when, all_day, tz = _when(value, params)
            cur["Start" if name == "DTSTART" else "End"] = when
            if name == "DTSTART":
                cur["All day"] = "yes" if all_day else "no"
                cur["Time zone"] = tz
        elif name == "DURATION":
            cur["_duration"] = value
        elif name == "LOCATION":
            cur["Location"] = _unescape(value)
        elif name == "DESCRIPTION":
            cur["Description"] = _unescape(value)
        elif name == "ORGANIZER":
            cur["Organizer"] = params.get("CN") or re.sub(r"^mailto:", "", value, flags=re.I)
        elif name == "RRULE":
            m = re.search(r"FREQ=(\w+)", value)
            cur["Repeats"] = {"DAILY": "daily", "WEEKLY": "weekly", "MONTHLY": "monthly",
                              "YEARLY": "yearly"}.get(m.group(1).upper(), m.group(1).lower()) if m else "yes"
    if not events:
        raise ConversionError("There are no events in this calendar.")
    events.sort(key=lambda e: e["Start"])
    return events


def _read(src: Path) -> str:
    raw = Path(long_path(src)).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


# ---------------------------------------------------------------- a table of events -> .ics

FIELDS = {  # what a column can be called (lower case), for each part of an event
    "title": ("title", "summary", "subject", "event", "event name", "name", "what"),
    "start": ("start", "start date", "start time", "starts", "date", "begins", "begin", "when",
              "start date/time", "start datetime"),
    "end": ("end", "end date", "end time", "ends", "finish", "until", "end date/time", "end datetime"),
    "allday": ("all day", "all-day", "allday", "all day event"),
    "tz": ("time zone", "timezone", "tz", "tzid"),
    "location": ("location", "place", "venue", "where", "address"),
    "description": ("description", "notes", "note", "details"),
    "repeats": ("repeats", "repeat", "recurrence", "frequency"),
}
SPLIT = {"start date": "start", "start time": "start", "end date": "end", "end time": "end"}
FREQ = {"daily": "DAILY", "weekly": "WEEKLY", "monthly": "MONTHLY", "yearly": "YEARLY", "annually": "YEARLY",
        "every day": "DAILY", "every week": "WEEKLY", "every month": "MONTHLY", "every year": "YEARLY"}
YES = {"yes", "y", "true", "1", "x", "all day", "✓"}


def table_columns(header: list[str]) -> dict[str, list[int]] | None:
    """Which columns hold what. Google's CSV splits Start Date / Start Time: both are kept, date first.
    None when the table has no title or no start column (then it isn't a list of events)."""
    found: dict[str, list[int]] = {}
    names = [h.strip().lower().lstrip("\ufeff") for h in header]
    for i, h in enumerate(names):
        part = next((k for k, aliases in FIELDS.items() if h in aliases), None)
        if part is None:
            continue
        if h in SPLIT:
            found.setdefault(part, []).append(i)
        elif part not in found:
            found[part] = [i]
    for part in ("start", "end"):  # date before time
        if part in found:
            found[part].sort(key=lambda i: "time" in names[i])
    return found if "title" in found and "start" in found else None


_MONTH_FORMATS = ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y", "%d-%b-%Y", "%d-%b-%y")
_TIME_FORMATS = ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p", "%I %p", "%I:%M%p", "%I%p", "%H.%M")


def _slash_order(values: list[str]) -> str:
    """'dmy' or 'mdy' for dates like 05/11/2026, decided by the whole column; day first when nothing says."""
    for v in values:
        m = re.match(r"\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\b", v)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > 12 >= b:
                return "dmy"
            if b > 12 >= a:
                return "mdy"
    return "dmy"


def parse_when(text: str, order: str):
    """'2026-11-20', '2026-11-20 09:30', '20/11/2026 9:30 AM', '20 Nov 2026'... -> (date, time or None).
    Raises ValueError with the text it couldn't read."""
    import datetime

    v = " ".join(str(text).split())
    if re.match(r"\d{4}-\d{1,2}-\d{1,2}T\d", v):  # 2026-11-20T09:30
        v = v.replace("T", " ", 1)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?: (.+))?", v)
    if not m:
        m2 = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?: (.+))?", v)
        if m2:
            a, b, y, rest = m2.groups()
            y = int(y) + (2000 if len(y) == 2 else 0)
            d, mo = (int(a), int(b)) if order == "dmy" else (int(b), int(a))
            date = datetime.date(y, mo, d)
        else:
            date = rest = None
            for fmt in _MONTH_FORMATS:
                for cut in range(len(v), 0, -1):  # the date, then maybe a time after it
                    if cut < len(v) and v[cut] != " ":
                        continue
                    try:
                        date = datetime.datetime.strptime(v[:cut], fmt).date()
                    except ValueError:
                        continue
                    rest = v[cut:].strip() or None
                    break
                if date:
                    break
            if date is None:
                raise ValueError(text)
    else:
        y, mo, d, rest = m.groups()
        date = datetime.date(int(y), int(mo), int(d))
    return date, (parse_time(rest) if rest else None)


def parse_time(text: str):
    import datetime

    v = " ".join(str(text).upper().split()).replace("A.M.", "AM").replace("P.M.", "PM")
    for fmt in _TIME_FORMATS:
        try:
            return datetime.datetime.strptime(v, fmt).time()
        except ValueError:
            continue
    raise ValueError(text)


def _lines(v: str) -> str:
    return v.replace("\r\n", "\n").replace("\r", "\n")


def _esc(v: str) -> str:
    return _lines(v).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Lines longer than 75 bytes continue on the next line after a space, never splitting a character."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode("utf-8")) > (75 if not out else 74):
            out.append(cur)
            cur = ""
        cur += ch
    out.append(cur)
    return "\r\n ".join(out)


def _tzid(tz: str) -> str:
    """A time-zone name as the calendar's TZID (Asia/Kolkata...), "UTC" for UTC, "" for local time."""
    tz = re.sub(r'[;:,"\\\s]', "", tz)
    return "UTC" if tz.upper() in ("UTC", "Z", "GMT") else tz


def _stamp(date, time) -> str:
    return date.strftime("%Y%m%d") + (time.strftime("T%H%M%S") if time is not None else "")


def table_events(rows: list[list[str]]) -> tuple[list[dict], list[str]]:
    """The events a table describes, each with the iCalendar values to write and the values read_events should
    give back. Rows with neither title nor start are skipped; a row with a start it can't read stops the job."""
    import datetime

    cols = table_columns(rows[0])
    if cols is None:
        raise ConversionError("This table has no title and start columns, so it isn't a list of events. Name the "
                              "columns like Title and Start (or Subject and Start Date).")
    body = [r + [""] * (len(rows[0]) - len(r)) for r in rows[1:]]

    def get(r, part) -> str:
        return " ".join(r[i].strip() for i in cols.get(part, []) if r[i].strip())

    order = _slash_order([get(r, p) for r in body for p in ("start", "end")])
    notes: list[str] = []
    events, one_hour, ends_on = [], 0, 0
    for n, r in enumerate(body, 2):
        title, start_text = get(r, "title"), get(r, "start")
        if not title and not start_text:
            continue
        if not start_text:
            raise ConversionError(f"Row {n} ({title}) has no start date.")
        try:
            sd, st = parse_when(start_text, order)
            end_text = get(r, "end")
            if end_text and re.fullmatch(r"[\d:. ]+(?:[AaPp]\.?[Mm]\.?)?", end_text) and ":" in end_text:
                ed, et = sd, parse_time(end_text)  # just a time: the same day
            elif end_text:
                ed, et = parse_when(end_text, order)
            else:
                ed = et = None
        except ValueError as e:
            raise ConversionError(f"Row {n}: “{e}” isn't a date or time Deskvert can read. Write it like "
                                  "2026-11-20 09:30.") from None
        all_day = get(r, "allday").lower() in YES or (st is None and et is None)
        tz = get(r, "tz")
        ev = {"title": _lines(title) or "(no title)", "location": get(r, "location"),
              "description": get(r, "description")}
        freq = FREQ.get(get(r, "repeats").lower(), "")
        if all_day:
            last = ed or sd
            if last < sd:
                raise ConversionError(f"Row {n} ({title}) ends before it starts.")
            ev["start"], ev["end"] = (sd, None), (last + datetime.timedelta(days=1), None)  # the day after: as .ics wants
            ends_on += 1 if ed else 0
        else:
            st = st or datetime.time(0, 0)
            begin = datetime.datetime.combine(sd, st)
            if ed is None:
                finish = begin + datetime.timedelta(hours=1)
                one_hour += 1
            else:
                finish = datetime.datetime.combine(ed, et or datetime.time(0, 0))
                if finish < begin:
                    raise ConversionError(f"Row {n} ({title}) ends before it starts.")
            ev["start"], ev["end"] = (sd, st), (finish.date(), finish.time())
        ev["tz"], ev["freq"], ev["all_day"] = tz, freq, all_day
        events.append(ev)
    if not events:
        raise ConversionError("There are no events in this table.")
    if any(re.match(r"\s*\d{1,2}[/.\-]\d{1,2}[/.\-]\d", get(r, p)) for r in body for p in ("start", "end")):
        notes.append("Dates like 05/11/2026 were read as " + ("day/month/year." if order == "dmy" else
                                                              "month/day/year."))
    if one_hour:
        notes.append(f"{one_hour} event{'s' if one_hour != 1 else ''} without an end got one hour.")
    if ends_on:
        notes.append("An all-day event's end date is its last day.")
    return events, notes


def to_ics(src: Path, out: Path) -> list[str]:
    import datetime
    import uuid

    from .data import _read_table

    notes: list[str] = []
    events, more = table_events(_read_table(src, notes))
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Deskvert//Deskvert//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH"]
    for ev in events:
        lines += ["BEGIN:VEVENT", f"UID:{uuid.uuid4()}@deskvert", f"DTSTAMP:{now}"]
        tzid = _tzid(ev["tz"])
        for name, (d, t) in (("DTSTART", ev["start"]), ("DTEND", ev["end"])):
            if ev["all_day"]:
                lines.append(f"{name};VALUE=DATE:{_stamp(d, None)}")
            elif tzid == "UTC":
                lines.append(f"{name}:{_stamp(d, t)}Z")
            elif tzid:
                lines.append(f"{name};TZID={tzid}:{_stamp(d, t)}")
            else:
                lines.append(f"{name}:{_stamp(d, t)}")  # local time, wherever the calendar is opened
        lines.append("SUMMARY:" + _esc(ev["title"]))
        if ev["location"]:
            lines.append("LOCATION:" + _esc(ev["location"]))
        if ev["description"]:
            lines.append("DESCRIPTION:" + _esc(ev["description"]))
        if ev["freq"]:
            lines.append(f"RRULE:FREQ={ev['freq']}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    Path(long_path(out)).write_bytes(("\r\n".join(_fold(x) for x in lines) + "\r\n").encode("utf-8"))

    # read the calendar back the way the .ics -> table conversion does, and compare every event
    back = read_events(_read(out))

    def shown(d, t) -> str:
        return d.isoformat() + (t.strftime(" %H:%M") + (t.strftime(":%S") if t.second else "") if t is not None else "")

    want = sorted(({"Title": ev["title"], "Start": shown(*ev["start"]), "End": shown(*ev["end"]),
                    "All day": "yes" if ev["all_day"] else "no",
                    "Time zone": "" if ev["all_day"] else _tzid(ev["tz"]),
                    "Location": _lines(ev["location"]), "Description": _lines(ev["description"]),
                    "Organizer": "", "Repeats": ev["freq"].lower()} for ev in events),
                  key=lambda e: e["Start"])
    if len(back) != len(want) or sorted(map(repr, back)) != sorted(map(repr, want)):
        raise VerificationError("the calendar doesn't match the table")
    notes.insert(0, f"Checked: {len(events)} event{'s' if len(events) != 1 else ''}, each read back from the "
                    "calendar. Import it in Google Calendar, Outlook or Apple Calendar.")
    return notes + more


def convert(sources: list[Path], out: Path, fmt: str, opts: dict) -> list[str]:
    if fmt == "ics":
        return to_ics(sources[0], out)
    events = read_events(_read(sources[0]))
    rows = [[re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", e[c]) for c in COLUMNS] for e in events]
    if fmt == "csv":
        with open(long_path(out), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS)
            w.writerows(rows)
        with open(long_path(out), encoding="utf-8-sig", newline="") as f:
            back = list(csv.reader(f))
        if back != [COLUMNS] + rows:
            raise VerificationError("the table doesn't match the calendar")
    elif fmt == "xlsx":
        from openpyxl import Workbook, load_workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Font

        wb = Workbook(write_only=True)
        ws = wb.create_sheet("Events")
        ws.freeze_panes = "A2"
        for i, width in enumerate((34, 18, 18, 8, 16, 26, 50, 22, 10)):
            ws.column_dimensions[chr(65 + i)].width = width
        bold = Font(bold=True)
        head = []
        for c in COLUMNS:
            cell = WriteOnlyCell(ws, value=c)
            cell.font = bold
            head.append(cell)
        ws.append(head)
        for r in rows:
            cells = []
            for v in r:
                cell = WriteOnlyCell(ws, value=v or None)
                cell.data_type = "s"
                cells.append(cell)
            ws.append(cells)
        wb.save(long_path(out))
        back_wb = load_workbook(long_path(out), read_only=True)
        try:
            back = [[v or "" for v in r] for r in back_wb.worksheets[0].iter_rows(values_only=True)]
        finally:
            back_wb.close()
        back = [r + [""] * (len(COLUMNS) - len(r)) for r in back]
        if back != [COLUMNS] + rows:
            raise VerificationError("the table doesn't match the calendar")
    else:
        raise ConversionError(f"Unknown calendar conversion: {fmt}")
    repeating = sum(1 for e in events if e["Repeats"])
    notes = [f"Checked: {len(events)} event{'s' if len(events) != 1 else ''}, one row each, sorted by start. "
             "Times are as written in the file."]
    if repeating:
        notes.append(f"{repeating} repeating event{'s' if repeating != 1 else ''} appear once, with how often "
                     "they repeat.")
    return notes
