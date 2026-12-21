"""The timing table has to line up whatever the command contains.

Every column is padded to a fixed width, and that width was counted in
characters. A CJK command (`点击 发送`) is twice as wide as it is long, so its
row pushed the numbers to the right and they sat under the wrong heading: the
reader takes the dispatch time for the inference time. Wide characters are
counted in columns now, and a long command is cut by columns, not characters.
"""

from __future__ import annotations

from freefall.brain import timing_table
from freefall.clock import ActionTiming
from freefall.console import display_width, pad, truncate

COMMAND_COLUMN = 34
CELLS = 8 * 7  # eight timing columns, seven wide each


def timing(command: str, turn: int = 1, index: int = 1) -> ActionTiming:
    return ActionTiming(
        turn=turn,
        index=index,
        command=command,
        frame_t=0.0,
        request_t=0.1,
        headers_t=0.2,
        line_start_t=0.3,
        line_done_t=0.4,
        dispatched_t=0.5,
        app_response_t=0.6,
        feedback_t=0.7,
    )


def row(command: str) -> str:
    return timing_table([timing(command)]).splitlines()[2]


def split_at(line: str, columns: int) -> tuple[str, str]:
    """`line` split where `columns` columns of it end. A character slice is not
    the same thing once a command is wide."""
    used = 0
    for i, ch in enumerate(line):
        if used >= columns:
            return line[:i], line[i:]
        used += display_width(ch)
    return line, ""


def test_display_width_counts_columns_not_characters():
    assert display_width("click 10 10") == 11
    assert display_width("点击") == 4
    assert display_width("e\u0301") == 1  # a combining accent takes no column
    assert display_width("\U0001fae5") == 2  # an emoji takes two


def test_every_row_is_the_same_width():
    table = timing_table([timing("click 10 10"), timing("点击 发送 按钮"), timing("\U0001fae5 press return")])
    widths = {display_width(line) for line in table.splitlines()}
    assert len(widths) == 1, table


def test_a_wide_command_keeps_the_numbers_where_they_belong():
    plain = row("click 10 10")
    wide = row("点击 发送")
    assert display_width(plain) == display_width(wide)
    # same timings, so the numeric cells are identical and start at the same column
    _, plain_cells = split_at(plain, 5 + 2 + COMMAND_COLUMN)
    _, wide_cells = split_at(wide, 5 + 2 + COMMAND_COLUMN)
    assert plain_cells == wide_cells


def test_a_long_wide_command_is_cut_to_the_column_not_the_character_count():
    prefix, _ = split_at(row("点击发送按钮" * 4), 5 + 2 + COMMAND_COLUMN)
    command = prefix[7:]
    assert command.rstrip().endswith("...")
    assert display_width(command) == COMMAND_COLUMN


def test_an_ascii_command_that_fills_the_column_is_left_alone():
    exact = "x" * COMMAND_COLUMN
    assert truncate(exact, COMMAND_COLUMN) == exact
    assert pad(exact, COMMAND_COLUMN) == exact


def test_the_bench_progress_line_lines_up_with_a_wide_name():
    from freefall.bench_live import RunResult, _progress

    plain = _progress(RunResult("live", 1, "headless"), 1)
    wide = _progress(RunResult("live", 1, "无头"), 1)
    assert display_width(plain) == display_width(wide)
    # the run number and everything after it start in the same column
    _, plain_rest = split_at(plain, 18)
    _, wide_rest = split_at(wide, 18)
    assert plain_rest == wide_rest
