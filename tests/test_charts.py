"""The charts are checked as documents: well-formed, on the canvas, in the palette."""

from __future__ import annotations

import itertools
import re
from typing import TypedDict
from xml.etree import ElementTree

import pytest

from playlog.report import charts, svg

NAMESPACE = {"svg": "http://www.w3.org/2000/svg"}


def parse(document: str) -> ElementTree.Element:
    return ElementTree.fromstring(document)  # noqa: S314 - our own output, not untrusted input


def texts(root: ElementTree.Element) -> list[str]:
    return ["".join(element.itertext()) for element in root.findall("svg:text", NAMESPACE)]


def bars(root: ElementTree.Element, role: str = "s1") -> list[ElementTree.Element]:
    return [
        path for path in root.findall("svg:path", NAMESPACE) if path.get("class") == f"f-{role}"
    ]


def rects(root: ElementTree.Element, role: str) -> list[ElementTree.Element]:
    return [
        rect for rect in root.findall("svg:rect", NAMESPACE) if rect.get("class") == f"f-{role}"
    ]


class Common(TypedDict):
    title: str
    subtitle: str
    description: str


COMMON: Common = {
    "title": "A title",
    "subtitle": "A subtitle",
    "description": "What the chart shows.",
}

EVERY_CHART = {
    "ranked_bars": lambda: charts.ranked_bars(
        **COMMON, rows=[("Maanam", 9), ("Enya", 3), ("Nobody", 0)]
    ),
    "columns": lambda: charts.columns(**COMMON, bars=[("1970s", 12), ("1980s", 0), ("1990s", 30)]),
    "timeline": lambda: charts.timeline(
        **COMMON,
        values=[0, 5, 152, 50, 0],
        labels=["Dec 2022", "", "Jan", "", ""],
        observed=[0.0, 1.0, 1.0, 0.4, 0.0],
        key=("day observed in full", "in part", "no mark: not observed"),
    ),
    "heatmap": lambda: charts.heatmap(
        **COMMON,
        row_labels=["Mon", "Tue"],
        column_labels=["00", "", "", "03"],
        values=[[0, 1, 2, 61], [5, None, 30, None]],
        legend_label="plays",
        unobserved_label="not observed",
    ),
    "segmented_bar": lambda: charts.segmented_bar(
        **COMMON, parts=[("Playlist", 1469), ("Artist", 366), ("Album", 93)]
    ),
    "empty ranked_bars": lambda: charts.ranked_bars(**COMMON, rows=[]),
    "empty columns": lambda: charts.columns(**COMMON, bars=[]),
    "all-zero heatmap": lambda: charts.heatmap(
        **COMMON,
        row_labels=["Mon"],
        column_labels=["00", "01"],
        values=[[0, 0]],
        legend_label="plays",
    ),
}


@pytest.mark.parametrize("name", EVERY_CHART)
def test_every_chart_is_a_well_formed_and_accessible_document(name: str) -> None:
    document = EVERY_CHART[name]()
    root = parse(document)

    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.get("role") == "img"
    assert root.findtext("svg:title", namespaces=NAMESPACE) == "A title"
    assert root.findtext("svg:desc", namespaces=NAMESPACE) == "What the chart shows."
    assert "nan" not in document.lower().replace("font-variant-numeric", "")
    assert "inf" not in re.sub(r"[a-z-]+:[^;}]+", "", document.lower())


@pytest.mark.parametrize("name", EVERY_CHART)
def test_every_colour_comes_from_the_palette_and_has_a_dark_variant(name: str) -> None:
    document = EVERY_CHART[name]()

    used = set(re.findall(r'class="(?:[^"]* )?[fk]-([a-z0-9-]+)', document))
    used |= set(re.findall(r" [fk]-([a-z0-9-]+)", document))
    assert used <= set(svg.PALETTE), f"undefined roles: {used - set(svg.PALETTE)}"
    assert "@media (prefers-color-scheme:dark)" in document
    assert not re.search(r'(fill|stroke)="#', document), (
        "colours must come from roles, not hex values"
    )


@pytest.mark.parametrize("name", EVERY_CHART)
def test_nothing_is_drawn_outside_the_canvas(name: str) -> None:
    root = parse(EVERY_CHART[name]())
    width, height = float(root.get("width", 0)), float(root.get("height", 0))

    for element in root.iter():
        for attribute, limit in (
            ("x", width),
            ("y", height),
            ("x1", width),
            ("x2", width),
            ("y1", height),
            ("y2", height),
        ):
            value = element.get(attribute)
            if value is not None:
                assert 0 <= float(value) <= limit, (element.tag, attribute, value)


def test_ranked_bars_draw_one_bar_per_positive_value_and_label_each_with_its_value() -> None:
    root = parse(charts.ranked_bars(**COMMON, rows=[("Maanam", 1234), ("Enya", 3), ("Nobody", 0)]))

    assert len(bars(root)) == 2
    assert {"Maanam", "Enya", "Nobody", "1,234", "3", "0"} <= set(texts(root))


def test_a_long_label_is_shortened_instead_of_running_into_the_bars() -> None:
    name = "Dancing In The Moonlight (It's Caught Me In It's Spotlight) - Remastered 2011"

    root = parse(charts.ranked_bars(**COMMON, rows=[(name, 4)]))

    (label,) = [text for text in texts(root) if text.startswith("Dancing")]
    assert label.endswith("…")
    assert len(label) < len(name)
    assert svg.text_width(label, charts.LABEL) <= 220


def test_columns_label_every_bar_when_the_labels_fit() -> None:
    root = parse(
        charts.columns(
            **COMMON, bars=[("1970s", 0.12), ("1980s", 0.09)], value_format=charts.format_share
        )
    )

    assert {"12%", "9%", "1970s", "1980s"} <= set(texts(root))


def test_columns_label_only_the_tallest_bar_when_the_labels_would_collide() -> None:
    many = [(str(year), 1000 + year) for year in range(1960, 2027)]

    labels = texts(parse(charts.columns(**COMMON, bars=many)))

    assert charts.format_int(1000 + 2026) in labels
    assert charts.format_int(1000 + 1960) not in labels
    assert "1960" in labels
    assert "1961" not in labels  # axis labels thin out too


def strip(root: ElementTree.Element) -> list[ElementTree.Element]:
    """The marks under the axis that say what was observed (the two in the key included)."""
    return [rect for rect in rects(root, "ink2") if rect.get("height") == "4"]


def test_the_timeline_marks_what_was_observed_and_how_much() -> None:
    root = parse(EVERY_CHART["timeline"]())

    marks = strip(root)
    full = [mark for mark in marks if mark.get("opacity") is None]
    partial = [mark for mark in marks if mark.get("opacity") is not None]
    assert (len(full), len(partial)) == (2 + 1, 1 + 1)  # the buckets, plus one of each in the key
    assert {"day observed in full", "in part", "no mark: not observed"} <= set(texts(root))
    assert len(bars(root)) == 3  # a zero is a gap, not a bar


def test_the_timeline_needs_no_strip_when_everything_was_observed() -> None:
    root = parse(
        charts.timeline(
            **COMMON,
            values=[1, 2],
            labels=["Jan", ""],
            observed=[1.0, 1.0],
            key=("observed in full", "in part", "no mark: not observed"),
        )
    )

    assert strip(root) == []
    assert "observed in full" not in texts(root)


def test_timeline_labels_that_would_overprint_each_other_are_thinned_out() -> None:
    """A period that starts on 28 December has "Dec 2025" and "Jan" four days apart."""
    labels = ["Dec 2025", "", "", "", "Jan", *[""] * 30, "Feb", *[""] * 60]
    document = charts.timeline(
        **COMMON,
        values=[1] * len(labels),
        labels=labels,
        observed=[1.0] * len(labels),
        key=("a", "b", "c"),
    )
    root = parse(document)

    drawn = [
        (float(text.get("x", 0)), "".join(text.itertext()))
        for text in root.findall("svg:text", NAMESPACE)
        if "".join(text.itertext()) in {"Dec 2025", "Jan", "Feb"}
    ]
    assert [label for _, label in drawn] == ["Dec 2025", "Feb"]  # "Jan" had no room
    for (x, label), (next_x, _) in itertools.pairwise(drawn):
        assert x + svg.text_width(label, charts.SMALL) < next_x


def test_the_heatmap_tells_a_value_from_zero_and_zero_from_not_observed() -> None:
    root = parse(EVERY_CHART["heatmap"]())

    zeros = [r for r in rects(root, "grid") if r.get("opacity") == "0.5"]
    hollow = [r for r in root.findall("svg:rect", NAMESPACE) if r.get("fill") == "none"]
    assert len(zeros) == 1  # we looked, and there was nothing
    assert len(hollow) == 2 + 1  # we did not look: two cells, and the swatch that explains them
    assert all(r.get("class") == "k-axis" for r in hollow)
    assert len(rects(root, "q5")) == 1 + 1  # the cell with 61 and the last swatch of the scale
    assert {"0", "61", "plays", "not observed"} <= set(texts(root))  # what the colours mean


def test_a_heatmap_without_blind_spots_does_not_mention_them() -> None:
    document = charts.heatmap(
        **COMMON,
        row_labels=["Mon"],
        column_labels=["00", "01"],
        values=[[1, 2]],
        legend_label="plays",
        unobserved_label="not observed",
    )

    assert "not observed" not in texts(parse(document))
    assert 'fill="none"' not in document


def test_a_segmented_bar_prints_shares_inside_and_moves_one_that_does_not_fit_to_the_legend() -> (
    None
):
    document = charts.segmented_bar(
        **COMMON, parts=[("Playlist", 960), ("Album", 30), ("Radio", 10)]
    )
    labels = texts(parse(document))

    assert "96%" in labels  # fits inside its block
    assert "Playlist960" in labels  # the legend names the part and gives the count
    assert "Radio10 · 1%" in labels  # too narrow for a label: the share moves to the legend


def test_a_segmented_bar_refuses_more_parts_than_it_has_colours_for() -> None:
    with pytest.raises(ValueError, match="at most four"):
        charts.segmented_bar(**COMMON, parts=[(str(n), n) for n in range(1, 6)])


def test_a_long_legend_wraps_onto_a_second_line() -> None:
    wide = [(f"A very long name for part number {n} of this bar", 10) for n in range(1, 5)]

    one_line = parse(charts.segmented_bar(**COMMON, parts=[("A", 1), ("B", 1)]))
    wrapped = parse(charts.segmented_bar(**COMMON, parts=wide))

    assert float(wrapped.get("height", 0)) > float(one_line.get("height", 0))


def test_text_is_escaped() -> None:
    document = charts.ranked_bars(
        title="Rock & <Roll>", subtitle="", description="a < b", rows=[('AC/DC "live" & <more>', 1)]
    )

    root = parse(document)  # would raise on an unescaped & or <
    assert 'AC/DC "live" & <more>' in texts(root)


@pytest.mark.parametrize(
    ("maximum", "expected"),
    [
        (0, [0]),
        (1, [0, 1]),
        (3, [0, 1, 2, 3]),
        (7, [0, 2, 4, 6, 8]),
        (152, [0, 50, 100, 150, 200]),
        (2000, [0, 500, 1000, 1500, 2000]),
    ],
)
def test_axis_ticks_are_round_whole_numbers_that_cover_the_maximum(
    maximum: float, expected: list[float]
) -> None:
    assert charts.nice_ticks(maximum) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "0%"),
        (0.004, "0.4%"),
        (0.1234, "12%"),
        (0.125, "13%"),  # a half rounds up, where Python's round() would say 12
        (0.135, "14%"),
        (0.5, "50%"),
        (1, "100%"),
    ],
)
def test_a_share_is_rounded_the_way_people_expect(value: float, expected: str) -> None:
    assert charts.format_share(value) == expected


def test_shortening_keeps_text_that_already_fits() -> None:
    assert svg.truncate("Enya", 200, 12) == "Enya"
    assert svg.truncate("Enya", 0, 12) == "…"
