"""Spreadsheet-formula sanitizer for campaign_list.csv, tested on its own. Quoting does not stop a spreadsheet from evaluating a
cell, so the sanitizer must. ASSUMPTION (not verifiable offline): common spreadsheet apps show a leading apostrophe as a text
marker and do not evaluate the cell. These tests prove OUR output never leaves a formula start in any cell; they do not run a spreadsheet."""
from __future__ import annotations
import csv
import io
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from engine.notify import lists  # noqa: E402

FORMULA = ["=1+1", "+1", "-1", "@SUM(A1)", "=cmd|' /C calc'!A0", '=HYPERLINK("http://x")', "-2+3", "+cmd"]
LEADERS = ["", " ", "  ", "\t", "\n", "\r", "\r\n", "\x00", "\x01", "\x0b", "\x0c", "\x1f", "\x7f", " ", " ", "​", "‎",
           "﻿", " ", " ", "　", " \t  ​"]


def starts_a_formula(cell: str) -> bool:
    """Independent check: would a spreadsheet see a formula? Skip invisible leaders, fold width, test = + - @ (or tab/CR first)."""
    if cell[:1] in ("\t", "\r"):
        return True
    for ch in cell:
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            continue
        return unicodedata.normalize("NFKC", ch)[:1] in ("=", "+", "-", "@")
    return False


@pytest.mark.parametrize("lead", LEADERS)
@pytest.mark.parametrize("body", FORMULA)
def test_formula_hidden_behind_whitespace_control_or_invisible_characters_is_neutralised(lead, body):
    out = lists._safe_cell(lead + body)
    assert out.startswith("'") and out[1:] == lead + body            # the original text is kept, only prefixed


@pytest.mark.parametrize("ch", ["＝", "＋", "－", "＠", "﹦", "﹢", "﹣", "﹫"])
def test_full_width_and_small_form_lookalikes_are_neutralised(ch):
    assert lists._safe_cell(ch + "1") == "'" + ch + "1"


@pytest.mark.parametrize("ok", ["Northbridge Capital LLP", "A=B Ltd", "Smith & Co - Partners", "3i Group", "O'Neil Capital", "", "x+y", "a@b",
                                "Élan Capital", "'already text", "#hash", "(=bracket)"])
def test_ordinary_text_is_not_altered(ok):
    assert lists._safe_cell(ok) == ok


def test_none_and_non_strings_are_text():
    assert lists._safe_cell(None) == "" and lists._safe_cell(5) == "5" and lists._safe_cell(-5) == "'-5"


def test_every_column_is_sanitised_not_only_the_name():
    row = {c: "=1+1" for c in lists.COLUMNS}
    row["sources"] = ["=a", "b"]
    out = lists.to_csv({"eligible": [row], "as_of": "=1+1", "pair_id": "=1+1"})   # list_as_of and list_id come from the list itself, so they are crafted here
    cells = list(csv.reader(io.StringIO(out)))[1]
    assert len(cells) == len(lists.COLUMNS) and all(c.startswith("'") for c in cells)
    header = list(csv.reader(io.StringIO(out)))[0]
    for name in ("list_id", "list_as_of"):                                    # the integrity columns are really present AND really sanitised
        assert name in lists.COLUMNS and header.index(name) == lists.COLUMNS.index(name)
        assert cells[header.index(name)] == "'=1+1"
    assert not any(starts_a_formula(c) for c in cells if not c.startswith("'"))


def test_header_is_fixed_text_and_quoting_is_not_relied_on():
    out = lists.to_csv({"eligible": [{c: "-x" for c in lists.COLUMNS} | {"sources": ["-y"]}]})
    cell = list(csv.reader(io.StringIO(out)))[1][1]
    assert cell == "'-x" and '"\'-x"' in out                  # quoted AND prefixed: quoting alone would not have been enough


def test_round_trip_through_a_csv_parser_keeps_the_text_after_the_apostrophe():
    out = lists.to_csv({"eligible": [{**{c: "ok" for c in lists.COLUMNS}, "name": "\t =evil"}]})
    assert list(csv.reader(io.StringIO(out)))[1][1] == "'\t =evil"


def test_random_strings_never_leave_a_formula_start_in_a_cell():
    import random
    rng = random.Random(11)
    pool = ["=", "+", "-", "@", " ", "\t", "\r", "\n", "\x00", " ", "​", "﻿", "＝", "a", "1", "'", " ", "x"]
    for _ in range(3000):
        s = "".join(rng.choice(pool) for _ in range(rng.randint(0, 8)))
        out = lists._safe_cell(s)
        assert out == s or out == "'" + s
        assert out.startswith("'") or not starts_a_formula(out)
