"""Damaged or hostile files and pages, and settings that must never hold a password (found in a code review of
1.16.0)."""

from __future__ import annotations

import struct
import time
import zlib
from pathlib import Path

import pytest

from app.errors import ConversionError


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------- Kindle books

def test_kindle_extra_info_with_a_huge_count_and_an_empty_entry_stops_at_once():
    from app.engines.kindle import _exth

    header_len = 0xE8
    rec0 = bytearray(16 + header_len)
    rec0 += b"EXTH" + struct.pack(">II", 12 + 8, 0xFFFFFFFF)  # "4 billion entries"
    rec0 += struct.pack(">II", 503, 0)  # ... the first of which says it's 0 bytes long
    start = time.monotonic()
    out = _exth(bytes(rec0), header_len)
    assert time.monotonic() - start < 1 and sum(len(v) for v in out.values()) <= 1


# ---------------------------------------------------------------- SCC captions

def _scc_word(b1: int, b2: int) -> str:
    odd = lambda b: b | (0x80 if bin(b).count("1") % 2 == 0 else 0)  # noqa: E731 - each byte has odd parity
    return f"{odd(b1):02x}{odd(b2):02x}"


def _scc_text(s: str) -> list[str]:
    s = s + ("\0" if len(s) % 2 else "")
    return [_scc_word(ord(s[i]), ord(s[i + 1]) if s[i + 1] != "\0" else 0) for i in range(0, len(s), 2)]


def _scc(body: list[tuple[str, list[str]]]) -> str:
    lines = ["Scenarist_SCC V1.0", ""]
    for tc, words in body:
        lines += [f"{tc}\t{' '.join(words)}", ""]
    return "\n".join(lines)


def twice(c):
    return [_scc_word(*c), _scc_word(*c)]  # commands are sent twice


RDC, RU2, CR, EDM, PAC15 = (0x14, 0x29), (0x14, 0x25), (0x14, 0x2D), (0x14, 0x2C), (0x14, 0x70)


def test_scc_paint_on_captions_are_kept():
    from app.engines.scc import read_scc

    cues = read_scc(_scc([
        ("00:00:02:00", twice(RDC) + twice(PAC15) + _scc_text("Painted words")),
        ("00:00:05:00", twice(EDM)),
    ]))
    assert [c[2] for c in cues] == ["Painted words"]
    assert 1900 < cues[0][0] < 2400 and 4900 < cues[0][1] < 5300


def test_scc_roll_up_keeps_the_last_line_before_the_screen_clears():
    from app.engines.scc import read_scc

    cues = read_scc(_scc([
        ("00:00:10:00", twice(RU2) + _scc_text("FIRST LINE") + twice(CR)),
        ("00:00:12:00", _scc_text("LAST LINE")),
        ("00:00:15:00", twice(EDM)),
    ]))
    assert any("LAST LINE" in c[2] for c in cues)
    assert 14900 < cues[-1][1] < 15300  # shown until the erase, not dropped


# ---------------------------------------------------------------- fonts

def _woff(tag: bytes, packed: bytes, says_orig: int) -> bytes:
    head = struct.pack(">4s4sIHHIHHIIIII", b"wOFF", b"\x00\x01\x00\x00", 64 + len(packed), 1, 0, says_orig, 1, 0,
                       0, 0, 0, 0, 0)
    return head + struct.pack(">4sIIII", tag, 64, len(packed), says_orig, 0) + packed


def test_woff_table_that_swells_past_what_it_says_is_refused():
    from app.engines.font import _woff_tables

    bomb = zlib.compress(b"\0" * (20 * 1024 * 1024), 9)  # 20 MB of zeros in ~20 KB
    with pytest.raises(ConversionError, match="damaged"):
        _woff_tables(_woff(b"glyf", bomb, says_orig=len(bomb) + 100))


def test_woff_and_woff2_that_claim_an_impossible_size_are_refused():
    from app.engines.font import MAX_FONT_BYTES, _woff_tables, woff2_to_sfnt

    with pytest.raises(ConversionError, match="bigger than any real font"):
        _woff_tables(_woff(b"glyf", zlib.compress(b"x"), says_orig=MAX_FONT_BYTES + 1))
    woff2 = bytearray(48)
    woff2[0:4] = b"wOF2"
    struct.pack_into(">I", woff2, 16, MAX_FONT_BYTES + 1)
    with pytest.raises(ConversionError, match="bigger than any real font"):
        woff2_to_sfnt(bytes(woff2))


def test_a_damaged_font_name_never_fails_the_conversion():
    from app.engines.font import _name

    assert _name({b"name": b"\x00\x00\x00\x05\x00"}, 4) == ""  # says 5 names, holds none


# ---------------------------------------------------------------- web pages

def test_article_never_takes_this_pcs_files_or_scripts():
    from app.engines.webextra import article

    words = "<p>" + "Plenty of real article text goes here, sentence after sentence. " * 40 + "</p>"
    page = (f"<html><head><title>Story</title></head><body><article><h1>Story</h1>{words}"
            '<img src="file:///C:/Users/someone/secret.png"><img src="pics/ok.jpg">'
            '<a href=" JavaScript:alert(1)">bad</a><a href="FILE:///C:/x.txt">local</a>'
            f'<a href="/next">next</a>{words}</article></body></html>')
    body = article(page, "https://news.example.org/story")[1].lower()
    assert "file:" not in body and "javascript:" not in body
    assert "https://news.example.org/pics/ok.jpg" in body and "https://news.example.org/next" in body


def test_odd_picture_sizes_from_a_page_dont_break_anything():
    from app.engines.webextra import _best_from_srcset

    best, _w = _best_from_srcset("a.jpg ..w, b.jpg 800w, c.jpg .5x", "https://x.example/")
    assert best == "https://x.example/b.jpg"


def test_picture_names_windows_keeps_for_devices_are_renamed():
    from app.engines.webextra import _name_for

    used: set[str] = set()
    assert _name_for("https://x.example/nul.jpg", ".jpg", used) == "picture nul.jpg"
    assert _name_for("https://x.example/COM1", ".png", used) == "picture COM1.png"
    assert _name_for("https://x.example/console.png", ".png", used) == "console.png"


# ---------------------------------------------------------------- DWG, history, "always do this"

def test_the_newest_oda_converter_is_used(tmp_path, monkeypatch):
    from app.engines import oda

    for v in ("25.9.0", "25.12.0", "24.10.0"):
        d = tmp_path / "ODA" / f"ODAFileConverter {v}"
        d.mkdir(parents=True)
        (d / "ODAFileConverter.exe").write_bytes(b"MZ")
    monkeypatch.delenv("DESKVERT_ODA", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", "")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "none"))
    assert "25.12.0" in oda.find_oda()


def test_a_damaged_history_file_is_read_safely(tmp_path, monkeypatch):
    import json

    from app import history

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    history.path().write_text(json.dumps([
        {"time": "yesterday", "outputs": ["a.jpg"]},
        {"time": 1.0, "outputs": [3]},
        {"time": 1.0, "outputs": ["b.jpg"], "sources": "b.heic"},
        {"time": 2.0, "label": "JPG", "outputs": ["c.jpg"], "sources": ["c.heic"], "failed": 0},
    ]), encoding="utf-8")
    assert [e["outputs"] for e in history.load()] == [["c.jpg"]]


def test_history_never_stops_a_conversion_when_its_folder_cant_be_made(monkeypatch):
    from app import history

    def broken():
        raise PermissionError("no")

    monkeypatch.setattr(history, "path", broken)
    history.add("JPG", ["a.heic"], ["a.jpg"])  # nothing raised


def test_password_tools_are_never_offered_as_always(qapp, tmp_path):
    from types import SimpleNamespace

    from app.jobs import Batch
    from app.main import Controller
    from app.settings import Settings
    from app.ui.panels import ProgressPanel

    a = tmp_path / "a.pdf"
    a.write_bytes(b"%PDF-1.4")
    panel = ProgressPanel()
    fake = SimpleNamespace(settings=Settings(), panel=panel, _one_kind=Controller._one_kind)
    action = {"key": "pdf.lock", "target": "pdf.lock", "label": "add password", "options": {"password": "hunter22"},
              "auto": False, "secret": True, "files": [str(a)]}
    ok = [{"ok": True, "output": str(tmp_path / "a (locked).pdf"), "sources": [str(a)]}]
    Controller._offer_always(fake, Batch("add password", [], action=action), ok)
    assert panel.extra_btn.isHidden() or "Always" not in panel.extra_btn.text()


def test_a_saved_rule_with_a_password_is_dropped(tmp_path, monkeypatch):
    import json

    from app.settings import Settings

    monkeypatch.setenv("APPDATA", str(tmp_path))
    p = Settings.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"settings_version": 3, "always": {
        ".pdf": {"key": "pdf.lock", "target": "pdf.lock", "label": "add password", "options": {"password": "x1234"}},
        ".heic": {"key": "image.jpg", "target": "image.jpg", "label": "JPG", "options": {"quality": 90}},
    }}), encoding="utf-8")
    s = Settings.load()
    assert list(s.always) == [".heic"]
    assert "x1234" not in Path(p).read_text(encoding="utf-8")


def test_output_moved_across_drives_keeps_the_free_name(tmp_path, monkeypatch):
    """A cross-drive move is staged as a copy; it must still get photo.webp, not photo (1).webp."""
    import errno
    import os

    from app import safe_write

    tmp = tmp_path / "work" / "output.webp"
    tmp.parent.mkdir()
    tmp.write_bytes(b"picture")
    dest = tmp_path / "dest"
    dest.mkdir()
    real, first = os.rename, [True]

    def rename(a, b):
        if first[0]:
            first[0] = False
            raise OSError(errno.EXDEV, "not the same device")
        return real(a, b)

    monkeypatch.setattr(safe_write.os, "rename", rename)
    final = safe_write._place(tmp, dest, "photo", ".webp")
    assert final == dest / "photo.webp" and final.read_bytes() == b"picture"
    assert [p.name for p in dest.iterdir()] == ["photo.webp"]  # no staged copy left behind


def test_cancel_removes_a_scratch_folder_left_in_the_destination(tmp_path):
    from app.jobs import _remove_workdirs

    src = tmp_path / "photo.jpg"
    src.write_bytes(b"x")
    dest = tmp_path / "Converted"
    scratch = dest / ".deskvert-abc123"
    scratch.mkdir(parents=True)
    _remove_workdirs({"id": "abc123", "sources": [str(src)], "dest": str(dest)})
    assert not scratch.exists()


def test_a_page_cant_make_a_dragged_picture_come_from_this_pc():
    from app.dropread import biggest_picture

    frag = '<img src="a.jpg" srcset="file:///C:/Users/me/secret.jpg 4000w, big.jpg 1600w, ftp://x/y.jpg 3000w">'
    assert biggest_picture(frag, "https://example.com/page") == ("https://example.com/big.jpg", 1600)


def test_an_address_bar_with_a_port_gets_https():
    from app.browserurl import _normal

    assert _normal("localhost:3000/app") == "https://localhost:3000/app"
    assert _normal("example.com/a") == "https://example.com/a"
    assert _normal("http://example.com") == "http://example.com"


def test_archive_listing_sizes_are_read_for_the_space_check():
    from app.engines.archive import _listed_sizes

    listing = ("-rw-rw-rw-  0 0      0  5000000000 Jan 01  2020 big file.bin\n"
               "drwxrwxrwx  0 0      0           0 Jan 01  2020 folder/\n"
               "-rw-rw-rw-  0 0      0         12 Jan 01  2020 folder/a.txt\n")
    assert _listed_sizes(listing) == {"big file.bin": 5_000_000_000, "folder/a.txt": 12}


# --- found in a full read of 1.16.2 ----------------------------------------------------------------------------

def test_page_box_accepts_its_own_example_before_the_pdf_is_known():
    from app.toolbox import _v_pages, parse_pages

    assert _v_pages("1-3, 7, 10-end") is None  # the placeholder the box itself shows
    assert _v_pages("end") is None
    assert _v_pages("1-200000") == "That range is too large."
    assert parse_pages("2-end", 5) == [1, 2, 3, 4]


def test_mixed_data_files_get_one_entry_per_format(tmp_path):
    from app.toolbox import data_offers

    (tmp_path / "a.json").write_text('[{"a": 1}]', encoding="utf-8")
    (tmp_path / "b.yaml").write_text("a: 1\n", encoding="utf-8")
    (tmp_path / "c.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    for files in (["a.json", "b.yaml"], ["c.csv", "a.json"], ["a.json", "b.yaml", "c.csv"]):
        offers = data_offers([tmp_path / f for f in files], False)
        keys = [o.target.key for o in offers]
        assert len(keys) == len(set(keys)), keys
    csv_offer = next(o for o in data_offers([tmp_path / "a.json", tmp_path / "b.yaml"], False)
                     if o.target.key == "data.csv")
    assert sorted(p.name for p in csv_offer.sources) == ["a.json", "b.yaml"]


def test_a_contact_photo_ending_in_equals_signs_doesnt_swallow_the_contact():
    from app.engines.data import read_vcards

    text = ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ann\r\nTEL:111\r\nPHOTO;ENCODING=b;TYPE=JPEG:QUJD\r\n REVGRw==\r\n"
            "END:VCARD\r\nBEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=C3=89lise;=\r\n"
            "B=C3=A9\r\nTEL:222\r\nEND:VCARD\r\n")
    cards = read_vcards(text)
    assert [c["Name"] for c in cards] == ["Ann", "Bé Élise"]
    assert [c["Phone"] for c in cards] == [["111"], ["222"]]


def test_minus_zero_stays_as_written(tmp_path):
    from app.engines.data import _number, convert

    assert _number("-0") is None and _number("0") == 0 and _number("-12") == -12
    src = tmp_path / "t.csv"
    src.write_text("a,b\n-0,1\n", encoding="utf-8")
    convert([src], tmp_path / "t.json", "json", {})  # used to fail its own check


def test_overlapping_subtitles_convert_to_lrc(tmp_path):
    from app.engines.subtitle import convert

    src = tmp_path / "talk.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:04,000\nA talks\n\n2\n00:00:02,000 --> 00:00:03,000\nB talks\n",
                   encoding="utf-8")
    convert([src], tmp_path / "talk.lrc", "lrc", {})
    assert "[00:02.00]B talks" in (tmp_path / "talk.lrc").read_text(encoding="utf-8")


def test_ttml_ticks_follow_the_files_tick_rate():
    from app.engines.subtitle import read_ttml

    x = ('<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttp="http://www.w3.org/ns/ttml#parameter" '
         'ttp:tickRate="1000"><body><div><p begin="2000t" end="3500t">Hi</p></div></body></tt>')
    assert read_ttml(x) == [(2000, 3500, "Hi")]


def test_database_tables_become_file_names_windows_accepts():
    from app.engines.sqlitedb import _file_names

    assert _file_names(["a<b", "con", "x.", "A", "a"]) == ["a_b", "_con", "x", "A", "a (2)"]


def test_dropped_files_never_get_a_device_name():
    from app.dropread import clean_name

    assert clean_name("CON.jpg", b"").lower() != "con.jpg"
    assert clean_name("nul", b"").startswith("_")
    assert clean_name("console.jpg", b"") == "console.jpg"


def test_a_web_clip_cant_run_scripts(tmp_path):
    from app.dropread import Dropped, _clip_file
    from app.toolbox import is_web_clip

    f = _clip_file(Dropped(html="<p>hi</p><script>alert(1)</script>", source="https://example.com/x"), tmp_path)
    head = f.read_text(encoding="utf-8")
    assert "script-src 'none'" in head and is_web_clip(f)


def test_an_update_without_a_published_checksum_is_never_downloaded(monkeypatch):
    from app import updater

    monkeypatch.setattr(updater, "updates_dir", lambda: (_ for _ in ()).throw(AssertionError("downloaded")))
    asset = updater.Asset("Deskvert-Setup-99.0.0.exe", "https://example.org/setup.exe", 1000, "")
    with pytest.raises(updater.UpdateError, match="checksum"):
        updater.download(asset)


def test_shifting_microdvd_keeps_its_frame_rate(tmp_path):
    from app.engines.subtitle import convert

    src = tmp_path / "film.sub"
    src.write_text("{1}{1}25\n{25}{50}Hello\n{100}{150}World\n", encoding="utf-8")
    convert([src], tmp_path / "out.sub", "shift", {"seconds": "+1"})
    assert (tmp_path / "out.sub").read_text(encoding="utf-8").splitlines() == [
        "{1}{1}25", "{50}{75}Hello", "{125}{175}World"]


def test_exact_numbers_cant_be_faked_by_text_in_the_data():
    from decimal import Decimal

    from app.engines.data import _dumps

    assert _dumps({"a": Decimal("2.50"), "b": "\x000\x00"}, indent=None) == '{"a": 2.50, "b": "\\u00000\\u0000"}'


def test_calendar_events_with_a_duration_get_an_end():
    from app.engines.ics import read_events

    text = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:A\nDTSTART:20261111T093000\nDURATION:PT1H45M\nEND:VEVENT\n"
            "BEGIN:VEVENT\nSUMMARY:B\nDTSTART;VALUE=DATE:20261231\nDURATION:P2D\nEND:VEVENT\nEND:VCALENDAR\n")
    assert [(e["Start"], e["End"]) for e in read_events(text)] == [
        ("2026-11-11 09:30", "2026-11-11 11:15"), ("2026-12-31", "2027-01-02")]


def test_renamed_files_never_get_a_device_name(tmp_path):
    from app.engines.rename import plan

    f = tmp_path / "nul.txt"
    f.write_text("x", encoding="utf-8")
    assert plan([f], "{name}", "name")[0][1].lower() != "nul.txt"


def test_single_file_archives_check_free_space(tmp_path, monkeypatch):
    import gzip

    from app.engines import archive

    src = tmp_path / "big.log.gz"
    src.write_bytes(gzip.compress(b"x" * 1000))
    monkeypatch.setattr(archive.shutil, "disk_usage", lambda _p: type("U", (), {"free": 1000})())
    with pytest.raises(ConversionError, match="free disk space"):
        archive._extract_single(src, tmp_path / "out")
