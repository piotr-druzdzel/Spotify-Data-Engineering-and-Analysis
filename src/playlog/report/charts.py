"""The chart forms of the report. Each function takes plain numbers and returns an SVG string.

The form follows the job the data has to do:

* ``ranked_bars``    compare unordered things (artists)            -> one colour, sorted bars
* ``columns``        compare ordered buckets (decades, durations)  -> one colour, natural order
* ``timeline``       a count over time, with honest gaps           -> thin columns, coverage strip
* ``heatmap``        magnitude on a grid (weekday x hour)          -> one hue, light to dark
* ``segmented_bar``  how one whole splits into a few parts         -> one bar, one colour per part

Shared rules: marks stay thin, bars are square at the baseline and rounded at the data end,
neighbouring marks are separated by a 2px gap instead of an outline, text is never drawn in a
series colour, and a bar chart whose bars all carry their value needs no value axis.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from playlog.report.svg import SEQUENTIAL_STEPS, Canvas, text_width, truncate

WIDTH = 720.0
PAD = 24.0
GAP = 2.0
MAX_BAR = 24.0
LABEL = 12.0
SMALL = 11.5

SERIES_ROLES = ("s1", "s2", "s3", "s4")

# A bucket counts as observed in full from here; below, the strip under the timeline is pale.
FULLY_OBSERVED = 0.999
PARTLY_OBSERVED_OPACITY = 0.4

Formatter = Callable[[float], str]


def format_int(value: float) -> str:
    return f"{round(value):,}"


def format_share(value: float) -> str:
    """0.1234 -> '12%'. Below one percent keep a decimal so small parts do not print as 0%.

    Halves round up (12.5% -> 13%). Python's own round() would send them to the nearest even
    number, so 12.5% and 13.5% would both print as neighbours of the wrong value.
    """
    percent = value * 100
    return f"{percent:.1f}%" if 0 < percent < 1 else f"{math.floor(percent + 0.5)}%"


def nice_ticks(maximum: float, target: int = 4) -> list[float]:
    """Round axis ticks from zero to just above ``maximum``, for values that are counts.

    Steps are 1, 2 or 5 times a power of ten and never smaller than one: half a play does not
    exist, so an axis must not suggest it.
    """
    if maximum <= 0:
        return [0.0]
    raw_step = maximum / target
    magnitude: float = 10.0 ** math.floor(math.log10(raw_step))
    step = max(1.0, next(m * magnitude for m in (1, 2, 5, 10) if m * magnitude >= raw_step))
    return [index * step for index in range(math.ceil(maximum / step) + 1)]


def ranked_bars(
    *,
    title: str,
    subtitle: str,
    description: str,
    rows: Sequence[tuple[str, float]],
    value_format: Formatter = format_int,
) -> str:
    """Horizontal bars, largest first, every bar labelled with its value."""
    row_height = 26.0
    thickness = 16.0
    gutter = min(220.0, max((text_width(label, LABEL) for label, _ in rows), default=0) * 1.06)
    values = [value_format(value) for _, value in rows]
    value_room = max((text_width(text, LABEL) for text in values), default=0) + 10

    canvas = Canvas(WIDTH, 74 + len(rows) * row_height + 14, title=title, description=description)
    top = canvas.header(title, subtitle)
    x0 = PAD + gutter + 10
    longest = WIDTH - PAD - value_room - x0
    maximum = max((value for _, value in rows), default=0) or 1

    for index, ((label, value), value_text) in enumerate(zip(rows, values, strict=True)):
        y = top + index * row_height
        length = max(2.0, value / maximum * longest) if value > 0 else 0.0
        canvas.text(PAD + gutter, y + thickness - 3.5, truncate(label, gutter, LABEL), anchor="end")
        canvas.bar(x0, y, length, thickness, "s1", rounded_end="right")
        canvas.text(x0 + length + 6, y + thickness - 3.5, value_text, role="ink2", numeric=True)
    canvas.line(x0, top - 4, x0, top + len(rows) * row_height - 6, "axis")
    return canvas.render()


def columns(
    *,
    title: str,
    subtitle: str,
    description: str,
    bars: Sequence[tuple[str, float]],
    value_format: Formatter = format_int,
) -> str:
    """Vertical bars for a handful of ordered buckets, in their natural order."""
    plot_height = 150.0
    canvas = Canvas(WIDTH, 74 + 20 + plot_height + 36, title=title, description=description)
    top = canvas.header(title, subtitle) + 20
    baseline = top + plot_height

    left, right = PAD + 8, WIDTH - PAD - 8
    slot = (right - left) / max(len(bars), 1)
    thickness = max(4.0, min(MAX_BAR, slot - GAP))
    maximum = max((value for _, value in bars), default=0) or 1

    value_texts = [value_format(value) for _, value in bars]
    every_value_fits = all(text_width(text, SMALL) <= slot - 4 for text in value_texts)
    widest_label = max((text_width(label, SMALL) for label, _ in bars), default=0)
    label_every = max(1, math.ceil((widest_label + 6) / slot))

    for index, ((label, value), value_text) in enumerate(zip(bars, value_texts, strict=True)):
        centre = left + (index + 0.5) * slot
        height = max(2.0, value / maximum * plot_height) if value > 0 else 0.0
        canvas.bar(
            centre - thickness / 2, baseline - height, thickness, height, "s1", rounded_end="top"
        )
        # A number on every bar only where each one fits; otherwise just the tallest.
        if every_value_fits or value == maximum:
            canvas.text(
                centre,
                baseline - height - 6,
                value_text,
                role="ink2",
                size=SMALL,
                anchor="middle",
                numeric=True,
            )
        if index % label_every == 0:
            canvas.text(centre, baseline + 17, label, role="ink2", size=SMALL, anchor="middle")
    canvas.line(left, baseline + 0.5, right, baseline + 0.5, "axis")
    return canvas.render()


def timeline(
    *,
    title: str,
    subtitle: str,
    description: str,
    values: Sequence[float],
    labels: Sequence[str],
    observed: Sequence[float],
    key: tuple[str, str, str],
) -> str:
    """One thin column per time bucket, above a strip that shows what was observed.

    A line would connect the points across the blind spots and suggest we know what happened
    in between. Columns leave a hole where there is no data, and the strip below the axis says
    what kind of hole it is: dark where the bucket was observed in full, pale where in part,
    and empty where nobody was looking. ``key`` names those three states. A history that was
    observed throughout gets neither strip nor key.
    """
    plot_height = 160.0
    has_gaps = any(share < FULLY_OBSERVED for share in observed)
    strip = 10.0 if has_gaps else 0.0
    ticks = nice_ticks(max(values, default=0))
    gutter = max(text_width(format_int(tick), SMALL) for tick in ticks) + 8

    canvas = Canvas(
        WIDTH,
        74 + 8 + plot_height + strip + 30 + (24 if has_gaps else 0),
        title=title,
        description=description,
    )
    top = canvas.header(title, subtitle) + 8
    baseline = top + plot_height
    left, right = PAD + gutter, WIDTH - PAD
    slot = (right - left) / max(len(values), 1)
    thickness = min(MAX_BAR, slot - GAP) if slot > 4 else slot * 0.7
    domain = ticks[-1] or 1.0

    for tick in ticks[1:]:
        y = baseline - tick / domain * plot_height
        canvas.line(left, y, right, y, "grid")
        canvas.text(
            left - 8, y + 4, format_int(tick), role="ink2", size=SMALL, anchor="end", numeric=True
        )
    for index, value in enumerate(values):
        if value > 0:
            height = max(1.5, value / domain * plot_height)
            canvas.bar(
                left + index * slot + (slot - thickness) / 2,
                baseline - height,
                thickness,
                height,
                "s1",
                rounded_end="top",
                radius=min(4.0, thickness / 2),
            )
    canvas.line(left, baseline + 0.5, right, baseline + 0.5, "axis")

    if has_gaps:
        for index, share in enumerate(observed):
            if share > 0:
                canvas.rect(
                    left + index * slot,
                    baseline + 4,
                    slot,
                    4,
                    "ink2",
                    opacity=None if share >= FULLY_OBSERVED else PARTLY_OBSERVED_OPACITY,
                )

    # Labels are placed from the left and one that would run into its neighbour is dropped.
    free_from = left
    for index, label in enumerate(labels):
        x = left + index * slot
        if label and x + 4 >= free_from:
            canvas.line(x, baseline + strip, x, baseline + strip + 5, "axis")
            canvas.text(x + 4, baseline + strip + 17, label, role="ink2", size=SMALL)
            free_from = x + 4 + text_width(label, SMALL) * 1.1 + 8

    if has_gaps:
        key_y = baseline + strip + 34
        full, partly, blank = key
        x = left
        for label, opacity in ((full, None), (partly, PARTLY_OBSERVED_OPACITY)):
            canvas.rect(x, key_y + 4, 14, 4, "ink2", opacity=opacity)
            canvas.text(x + 20, key_y + 10, label, role="ink2", size=SMALL)
            x += 20 + text_width(label, SMALL) * 1.1 + 18
        canvas.text(x, key_y + 10, blank, role="ink2", size=SMALL)
    return canvas.render()


def heatmap(
    *,
    title: str,
    subtitle: str,
    description: str,
    row_labels: Sequence[str],
    column_labels: Sequence[str],
    values: Sequence[Sequence[float | None]],
    legend_label: str,
    unobserved_label: str = "not observed",
    value_format: Formatter = format_int,
) -> str:
    """A grid of cells in one hue: the more, the stronger.

    Three states that must not be confused: a value (a shade of the hue), zero (a neutral
    cell: we looked, there was nothing) and ``None`` (a hollow cell: we did not look).
    """
    gutter = max(text_width(label, LABEL) for label in row_labels) + 10
    n_columns = len(column_labels)
    slot = math.floor((WIDTH - 2 * PAD - gutter) / n_columns)
    cell = slot - GAP

    grid_height = len(row_labels) * slot - GAP
    canvas = Canvas(WIDTH, 74 + grid_height + 22 + 34, title=title, description=description)
    top = canvas.header(title, subtitle)
    left = PAD + gutter
    known = [value for row in values for value in row if value is not None]
    maximum = max(known, default=0)
    has_unobserved = any(value is None for row in values for value in row)

    for r, (row_label, row) in enumerate(zip(row_labels, values, strict=True)):
        y = top + r * slot
        canvas.text(left - 10, y + cell / 2 + 4, row_label, role="ink2", anchor="end")
        for c, value in enumerate(row):
            x = left + c * slot
            if value is None:
                canvas.outline(x, y, cell, cell, "axis", radius=3)
            elif value <= 0 or maximum <= 0:
                canvas.rect(x, y, cell, cell, "grid", radius=3, opacity=0.5)
            else:
                step = min(SEQUENTIAL_STEPS, math.ceil(value / maximum * SEQUENTIAL_STEPS))
                canvas.rect(x, y, cell, cell, f"q{step}", radius=3)
    for c, column_label in enumerate(column_labels):
        if column_label:
            canvas.text(
                left + c * slot + cell / 2,
                top + grid_height + 17,
                column_label,
                role="ink2",
                size=SMALL,
                anchor="middle",
                numeric=True,
            )

    # The scale: without it a colour means "more than its neighbour" but not how much.
    key_y = top + grid_height + 34
    swatch, right = 18.0, left + n_columns * slot - GAP
    key_width = SEQUENTIAL_STEPS * (swatch + GAP) - GAP
    high = value_format(maximum)
    x = right - text_width(high, SMALL) * 1.1 - 6 - key_width
    canvas.text(x - 6, key_y + 10, "0", role="ink2", size=SMALL, anchor="end", numeric=True)
    for step in range(1, SEQUENTIAL_STEPS + 1):
        canvas.rect(x + (step - 1) * (swatch + GAP), key_y, swatch, 12, f"q{step}", radius=2)
    canvas.text(right, key_y + 10, high, role="ink2", size=SMALL, anchor="end", numeric=True)
    canvas.text(
        x - 6 - text_width("0", SMALL) - 10,
        key_y + 10,
        legend_label,
        role="ink2",
        size=SMALL,
        anchor="end",
    )
    if has_unobserved:
        canvas.outline(left, key_y, 12, 12, "axis", radius=2)
        canvas.text(left + 18, key_y + 10, unobserved_label, role="ink2", size=SMALL)
    return canvas.render()


def segmented_bar(
    *,
    title: str,
    subtitle: str,
    description: str,
    parts: Sequence[tuple[str, float]],
    value_format: Formatter = format_int,
) -> str:
    """One bar split into at most four parts, each printed with its share."""
    if len(parts) > len(SERIES_ROLES):
        raise ValueError("fold the smallest parts into 'Other': at most four parts are supported")
    total = sum(value for _, value in parts)
    left, width = PAD, WIDTH - 2 * PAD
    drawn = [(name, value) for name, value in parts if value > 0]
    usable = width - GAP * (len(drawn) - 1)

    # Work out every block and legend entry first: the legend may wrap, and the height of the
    # canvas depends on how many lines it takes.
    blocks: list[tuple[str, float, str | None]] = []
    legend: list[tuple[str, str, str, float, float]] = []
    x, row = left, 0
    for role, (name, value) in zip(SERIES_ROLES, drawn, strict=False):
        share = value / total
        block = usable * share
        share_text = format_share(share)
        fits = text_width(share_text, LABEL) + 16 <= block
        blocks.append((role, block, share_text if fits else None))
        # A share that does not fit inside its block moves next to the name.
        detail = value_format(value) if fits else f"{value_format(value)} · {share_text}"
        entry_width = 16 + (text_width(name, LABEL) + 6 + text_width(detail, LABEL)) * 1.12
        if x > left and x + entry_width > left + width:
            x, row = left, row + 1
        legend.append((role, name, detail, x, row))
        x += entry_width + 24

    canvas = Canvas(WIDTH, 74 + 28 + 16 + (row + 1) * 20 + 10, title=title, description=description)
    top = canvas.header(title, subtitle)
    x = left
    for role, block, inside_label in blocks:
        canvas.rect(x, top, block, 28, role, radius=4)
        if inside_label:
            canvas.text(
                x + 8, top + 18.5, inside_label, role=f"on-{role}", weight=600, numeric=True
            )
        x += block + GAP
    for role, name, detail, entry_x, entry_row in legend:
        key_y = top + 28 + 16 + entry_row * 20
        canvas.rect(entry_x, key_y, 10, 10, role, radius=2)
        canvas.text_runs(entry_x + 16, key_y + 9.5, [(name, "ink"), (detail, "ink2")], size=LABEL)
    return canvas.render()
