"""SQLite databases (the files many apps keep their data in) as tables you can open.

- xlsx: one sheet per table
- csv:  one CSV per table, in a new folder
- db:   the other way: a CSV or TSV table -> a new SQLite database with one table,
        an Excel workbook -> one table per sheet (read without Excel), and a JSON
        list of records (or JSON Lines) -> one table

The database is opened read-only, without even a lock file: the original can't
change. Pictures and other binary values are written as "(binary, N bytes)".
Every table is read back from the new file(s) and compared, row by row.

A CSV becomes a database the careful way: a column holds numbers only when
every value in it reads back exactly as written (so 007, 1.50, +44 and long
IDs stay text), empty cells are left empty (NULL), and every cell is read back
from the finished database and compared with the CSV.
"""

from __future__ import annotations

import csv
import re
import sqlite3
from pathlib import Path

from ..errors import ConversionError, VerificationError
from ..paths import long_path
from . import progress

EXCEL_MAX_ROWS = 1_048_575  # plus the header row
SQLITE_MAX_COLUMNS = 2000  # SQLite's own limit on columns in a table
INT_RE = re.compile(r"0|-?[1-9]\d*")  # "-0", "007" and "+5" stay text
REAL_RE = re.compile(r"-?(0|[1-9]\d*)\.\d*[1-9]")  # "1.50" stays text: a number would read back as 1.5


def _connect(src: Path) -> sqlite3.Connection:
    with open(long_path(src), "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise ConversionError("This isn't a SQLite database (some apps use .db for other kinds of data).")
    uri = Path(src).absolute().as_uri() + "?mode=ro&immutable=1"
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.Error as e:
        raise ConversionError(f"This database can't be opened ({e}).") from e


def _value(v):
    if isinstance(v, bytes):
        return f"(binary, {len(v):,} bytes)"
    if isinstance(v, int) and not isinstance(v, bool) and abs(v) >= 10 ** 15:
        return str(v)  # Excel keeps 15 digits: longer numbers stay exact as text
    if isinstance(v, str):
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v)  # control characters Excel can't store
    return v


def read_tables(src: Path) -> list[tuple[str, list[str], list[list]]]:
    con = _connect(src)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if not names:
            raise ConversionError("This database has no tables.")
        out = []
        for name in names:
            cur = con.execute(f'SELECT * FROM "{name.replace(chr(34), chr(34) * 2)}"')
            cols = [d[0] for d in cur.description]
            rows = [[_value(v) for v in row] for row in cur]
            out.append((name, cols, rows))
        return out
    except sqlite3.DatabaseError as e:
        raise ConversionError(f"This database is damaged or encrypted ({e}).") from e
    finally:
        con.close()


def _sheet_names(names: list[str]) -> list[str]:
    used, out = set(), []
    for n in names:
        base = re.sub(r"[\[\]:*?/\\]", "_", n)[:31] or "Table"
        name, k = base, 2
        while name.lower() in used:
            tail = f" ({k})"
            name, k = base[:31 - len(tail)] + tail, k + 1
        used.add(name.lower())
        out.append(name)
    return out


def _file_names(names: list[str]) -> list[str]:
    """Table names as file names Windows accepts (no <>:"/\\|?*, no trailing dot, not CON or NUL...)."""
    used, out = set(), []
    for n in names:
        base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", n).strip().rstrip(".")[:100] or "Table"
        if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", base, re.I):
            base = "_" + base
        name, k = base, 2
        while name.lower() in used:
            name, k = f"{base} ({k})", k + 1
        used.add(name.lower())
        out.append(name)
    return out


def to_xlsx(src: Path, out: Path, notes: list[str]) -> None:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font

    tables = read_tables(src)
    big = [n for n, _c, rows in tables if len(rows) > EXCEL_MAX_ROWS]
    if big:
        raise ConversionError(f"The table {big[0]} has more rows than Excel holds. Use CSV per table instead.")
    names = _sheet_names([t[0] for t in tables])
    wb = Workbook(write_only=True)
    bold = Font(bold=True)
    from openpyxl.cell import WriteOnlyCell

    for sheet, (_n, cols, rows) in zip(names, tables):
        ws = wb.create_sheet(sheet)
        ws.freeze_panes = "A2"
        head = []
        for c in cols:
            cell = WriteOnlyCell(ws, value=str(c))
            cell.font = bold
            head.append(cell)
        ws.append(head)
        for r in rows:
            cells = []
            for v in r:
                cell = WriteOnlyCell(ws, value=v)
                if isinstance(v, str):
                    cell.data_type = "s"  # never a formula
                cells.append(cell)
            ws.append(cells)
    wb.save(long_path(out))

    def norm(row) -> list:
        row = [None if v == "" else v for v in row]
        while row and row[-1] is None:
            row.pop()
        return row

    back = load_workbook(long_path(out), read_only=True)
    try:
        if len(back.worksheets) != len(tables):
            raise VerificationError("a table is missing from the workbook")
        for ws, (name, cols, rows) in zip(back.worksheets, tables):
            got = [norm(r) for r in ws.iter_rows(values_only=True)]
            want = [norm(cols)] + [norm(r) for r in rows]
            while got and not got[-1]:
                got.pop()
            while want and not want[-1]:
                want.pop()
            if got != want:
                raise VerificationError(f"the table {name} doesn't match the database")
    finally:
        back.close()
    _note(tables, notes, "one sheet each")


def to_csvs(src: Path, out_dir: Path, notes: list[str]) -> None:
    tables = read_tables(src)
    out_dir.mkdir(parents=True, exist_ok=True)
    for file, (name, cols, rows) in zip(_file_names([t[0] for t in tables]), tables):
        path = out_dir / f"{file}.csv"
        with open(long_path(path), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows([["" if v is None else v for v in r] for r in rows])
        with open(long_path(path), encoding="utf-8-sig", newline="") as f:
            back = list(csv.reader(f))
        want = [[str(c) for c in cols]] + [["" if v is None else str(v) for v in r] for r in rows]
        if back != want:
            raise VerificationError(f"the table {name} doesn't match the database")
    _note(tables, notes, "one CSV each, in a new folder")


def _note(tables, notes: list[str], how: str) -> None:
    n_rows = sum(len(r) for _n, _c, r in tables)
    blobs = sum(1 for _n, _c, rows in tables for r in rows for v in r if isinstance(v, str)
                and v.startswith("(binary, "))
    notes.append(f"Checked: {len(tables)} table{'s' if len(tables) != 1 else ''}, {n_rows:,} rows, {how}. "
                 "The database was only read.")
    if blobs:
        notes.append(f"{blobs:,} binary values (like pictures) are shown as their size.")


# ---------------------------------------------------------------- CSV / TSV -> a new database

def _as_int(text: str) -> int | None:
    if INT_RE.fullmatch(text):
        n = int(text)
        if -(2 ** 63) <= n < 2 ** 63:  # what SQLite's INTEGER holds
            return n
    return None


def _as_real(text: str) -> float | None:
    if REAL_RE.fullmatch(text):
        f = float(text)
        if repr(f) == text:  # reads back character for character
            return f
    return None


def column_type(values: list[str]) -> str:
    """INTEGER, REAL or NUMERIC (a mix of both) when every filled value is a number that reads back exactly as
    written; TEXT otherwise. Empty values don't count: they're stored as NULL."""
    filled = [v for v in values if v != ""]
    if not filled:
        return "TEXT"
    ints = [_as_int(v) is not None for v in filled]
    if all(ints):
        return "INTEGER"
    if all(i or _as_real(v) is not None for i, v in zip(ints, filled)):
        return "REAL" if not any(ints) else "NUMERIC"
    return "TEXT"


def _cell(text: str, kind: str):
    if text == "":
        return None
    if kind == "TEXT":
        return text
    n = _as_int(text)
    return n if n is not None else _as_real(text)


def column_names(header: list[str], width: int) -> list[str]:
    """Names SQLite accepts once quoted: never empty, never repeated (SQLite compares them without case)."""
    used: set[str] = set()
    out = []
    for i in range(width):
        base = (header[i].strip() if i < len(header) else "") or f"column {i + 1}"
        name, k = base, 2
        while name.lower() in used:
            name, k = f"{base} ({k})", k + 1
        used.add(name.lower())
        out.append(name)
    return out


def table_name(stem: str) -> str:
    name = stem.strip() or "data"
    if name.lower().startswith("sqlite_"):  # SQLite keeps these names for itself
        name = "t_" + name
    return name


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _prepare(name: str, rows: list[list[str]]) -> tuple[str, list[str], list[str], list[list[str]], bool]:
    """(table name, column names, column types, rows of text) for one table; the first row names the columns.
    The last item says whether some names were empty or repeated."""
    header, body = rows[0], rows[1:]
    width = max(len(r) for r in rows)
    if width > SQLITE_MAX_COLUMNS:
        raise ConversionError(f"SQLite holds at most {SQLITE_MAX_COLUMNS:,} columns in a table; {name} has "
                              f"{width:,}.")
    cols = column_names(header, width)
    body = [r + [""] * (width - len(r)) for r in body]
    types = [column_type([r[i] for r in body]) for i in range(width)]
    return name, cols, types, body, cols[:len(header)] != header or width > len(header)


def write_database(tables: list[tuple[str, list[str], list[str], list[list[str]]]], out: Path) -> None:
    """Every table into one new database, then read back and compared cell by cell."""
    total = sum(len(t[3]) for t in tables) or 1
    done = 0
    # Built in memory and written in one go: no journal files next to it, and no limit on the folder's path.
    con = sqlite3.connect(":memory:")
    try:
        for name, cols, types, body in tables:
            con.execute(f"CREATE TABLE {_q(name)} ({', '.join(f'{_q(c)} {t}' for c, t in zip(cols, types))})")
            insert = f"INSERT INTO {_q(name)} VALUES ({', '.join('?' * len(cols))})"
            step = max(1, total // 50)
            for start in range(0, len(body), step):
                chunk = body[start:start + step]
                con.executemany(insert, [[_cell(v, t) for v, t in zip(r, types)] for r in chunk])
                done += len(chunk)
                progress.step(done, total)
        con.commit()
        data = con.serialize()
    except sqlite3.Error as e:
        raise ConversionError(f"The database couldn't be made ({e}).") from e
    finally:
        con.close()
    Path(long_path(out)).write_bytes(data)

    # Read the saved file back, as any app would open it, and compare every cell.
    back = sqlite3.connect(":memory:")
    try:
        back.deserialize(Path(long_path(out)).read_bytes())
        if back.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise VerificationError("the database is damaged")
        names = [r[0] for r in back.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid")]
        if names != [t[0] for t in tables]:
            raise VerificationError("a table is missing")
        for name, cols, types, body in tables:
            info = back.execute(f"PRAGMA table_info({_q(name)})").fetchall()
            if [(r[1], r[2]) for r in info] != list(zip(cols, types)):
                raise VerificationError(f"the columns of {name} don't match")
            got = [["" if v is None else str(v) for v in r] for r in back.execute(f"SELECT * FROM {_q(name)}")]
            if got != body:
                raise VerificationError(f"a value in {name} changed on the way into the database")
    except sqlite3.Error as e:
        raise VerificationError(f"the database can't be read back ({e})") from e
    finally:
        back.close()


def _numbers_note(tables, notes: list[str]) -> None:
    numeric = sum(1 for t in tables for kind in t[2] if kind != "TEXT")
    if numeric:
        notes.append(f"{numeric:,} column{'s hold' if numeric != 1 else ' holds'} numbers; the rest stay text, "
                     "so values like 007 or 1.50 are kept exactly as written.")


def from_table(src: Path, out: Path, notes: list[str]) -> None:
    from .data import _read_table

    name, cols, types, body, renamed = _prepare(table_name(src.stem), _read_table(src, notes))
    write_database([(name, cols, types, body)], out)
    notes.insert(0, f"Checked: the table {name} with {len(body):,} row{'s' if len(body) != 1 else ''} and "
                    f"{len(cols):,} column{'s' if len(cols) != 1 else ''}, every cell read back from the database.")
    _numbers_note([(name, cols, types, body)], notes)
    if renamed:
        notes.append("Some column names were empty or repeated, so they were renamed.")


def from_records(src: Path, out: Path, notes: list[str]) -> None:
    """A JSON list of records (or JSON Lines, one record per line) as one table named after the file."""
    from decimal import Decimal

    from .data import _json_cell_text, _json_table, _load_structured

    _text, data = _load_structured(src, notes)
    raw = _json_table(data)
    rows = [[_json_cell_text(v) for v in r] for r in raw]
    if len(rows) < 2:
        raise ConversionError("This JSON has no records to put in a table.")
    name, cols, types, body, renamed = _prepare(table_name(src.stem), rows)
    # A column holds numbers only when every value in it was a JSON number: "42" written as text stays text.
    for i, kind in enumerate(types):
        if kind != "TEXT" and any(v is not None and (isinstance(v, bool) or not isinstance(v, (int, Decimal)))
                                  for v in (r[i] if i < len(r) else None for r in raw[1:])):
            types[i] = "TEXT"
    write_database([(name, cols, types, body)], out)
    notes.insert(0, f"Checked: the table {name} with {len(body):,} row{'s' if len(body) != 1 else ''} and "
                    f"{len(cols):,} column{'s' if len(cols) != 1 else ''}, every value read back from the "
                    "database.")
    _numbers_note([(name, cols, types, body)], notes)
    nested = any(isinstance(v, (dict, list)) for r in raw[1:] for v in r)
    if nested:
        notes.append("Nested values (lists and objects) are kept as JSON text in their cell.")
    if any(isinstance(v, bool) for r in raw[1:] for v in r):
        notes.append("true and false are stored as the words true and false.")
    if any(v == "" for r in raw[1:] for v in r):
        notes.append("Empty text values are stored as empty cells (NULL), the same as missing ones.")
    if renamed:
        notes.append("Some field names were empty or repeated, so they were renamed.")


def _sheet_rows(ws) -> list[list[str]]:
    """A sheet's values as text, the way Excel shows them; empty rows and columns at the end left out."""
    from .data import _cell_text

    rows = [[_cell_text(v) for v in r] for r in ws.iter_rows(values_only=True)]
    rows = [[re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v) for v in r] for r in rows]
    while rows and not any(v.strip() for v in rows[-1]):
        rows.pop()
    width = max((i + 1 for r in rows for i, v in enumerate(r) if v != ""), default=0)
    return [r[:width] for r in rows] if width else []


def from_workbook(src: Path, out: Path, notes: list[str]) -> None:
    """Every sheet of an Excel workbook as its own table (named like the sheet), read without Excel."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(long_path(src), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - a damaged or locked workbook
        raise ConversionError(f"This workbook can't be opened ({e}).") from e
    try:
        sheets = [(ws.title, _sheet_rows(ws)) for ws in wb.worksheets]
    finally:
        wb.close()
    kept = [(title, rows) for title, rows in sheets if rows]
    if not kept:
        raise ConversionError("Every sheet in this workbook is empty.")
    used: set[str] = set()
    tables, renamed = [], False
    for title, rows in kept:
        base = table_name(title)
        name, k = base, 2
        while name.lower() in used:  # SQLite compares table names without case
            name, k = f"{base} ({k})", k + 1
        used.add(name.lower())
        name, cols, types, body, again = _prepare(name, rows)
        renamed |= again
        tables.append((name, cols, types, body))
    write_database(tables, out)
    n_rows = sum(len(t[3]) for t in tables)
    notes.insert(0, f"Checked: {len(tables)} table{'s' if len(tables) != 1 else ''} (one per sheet), "
                    f"{n_rows:,} row{'s' if n_rows != 1 else ''}, every cell read back from the database.")
    notes.append("Values are as Excel last calculated them; formulas and formatting aren't kept.")
    _numbers_note(tables, notes)
    if len(kept) < len(sheets):
        empty = len(sheets) - len(kept)
        notes.append(f"{empty} empty sheet{'s were' if empty != 1 else ' was'} left out.")
    if renamed:
        notes.append("Some column names were empty or repeated, so they were renamed.")


def convert(sources: list[Path], out: Path, fmt: str, opts: dict) -> list[str]:
    notes: list[str] = []
    if fmt == "xlsx":
        to_xlsx(sources[0], out, notes)
    elif fmt == "csv":
        to_csvs(sources[0], out, notes)
    elif fmt == "db" and sources[0].suffix.lower() in (".xlsx", ".xlsm"):
        from_workbook(sources[0], out, notes)
    elif fmt == "db" and sources[0].suffix.lower() in (".json", ".jsonl", ".ndjson"):
        from_records(sources[0], out, notes)
    elif fmt == "db":
        from_table(sources[0], out, notes)
    else:
        raise ConversionError(f"Unknown database conversion: {fmt}")
    return notes
