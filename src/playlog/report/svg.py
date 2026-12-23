"""A deliberately small SVG writer.

The report needs four simple chart forms. Writing the SVG directly, instead of going through a
plotting library, buys three things that matter for charts that live in a README:

* one file adapts to light and dark mode by itself (``prefers-color-scheme``), so there is no
  pair of images to keep in sync;
* the output is plain text with real ``<text>`` elements: it diffs in git, stays sharp at any
  size and uses the reader's system font;
* no numpy and no plotting stack to install, pin and upgrade.

Colours are referenced by role (``surface``, ``ink``, ``s1`` ...), never by hex value, so both
themes are defined in exactly one place: ``PALETTE``.
"""

from __future__ import annotations

from html import escape
from typing import Literal

FONT_FAMILY = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'

# role -> (light, dark). Both columns were chosen for their own background; dark is not an
# inverted light. The four series colours pass a colour-vision-deficiency check as neighbours,
# in this order.
PALETTE: dict[str, tuple[str, str]] = {
    "surface": ("#ffffff", "#191919"),
    "ink": ("#191919", "#efefef"),
    "ink2": ("#666666", "#9c9c9c"),
    "grid": ("#e7e7e7", "#303030"),
    "axis": ("#c2c2c2", "#474747"),
    # categorical: identity of a part
    "s1": ("#257de0", "#338ced"),
    "s2": ("#f47230", "#e76624"),
    "s3": ("#00b894", "#00a888"),
    "s4": ("#f2a600", "#d28e05"),
    # sequential: one hue, more is darker on light and lighter on dark
    "q1": ("#cce3fd", "#0e3d7e"),
    "q2": ("#84b9f3", "#1b64be"),
    "q3": ("#338ced", "#338ced"),
    "q4": ("#1b64be", "#84b9f3"),
    "q5": ("#0e3d7e", "#cce3fd"),
    # text printed inside a coloured block
    "on-s1": ("#ffffff", "#ffffff"),
    "on-s2": ("#ffffff", "#ffffff"),
    "on-s3": ("#ffffff", "#ffffff"),
    "on-s4": ("#0b0b0b", "#ffffff"),
}

SEQUENTIAL_STEPS = 5

Anchor = Literal["start", "middle", "end"]

_NARROW = frozenset("iIjl.,:;'|!()[]ftr ")
_WIDE = frozenset("mwMW@%")


def text_width(text: str, size: float) -> float:
    """Estimate the rendered width of ``text`` in pixels.

    There is no font engine here, so this is an approximation from typical sans-serif glyph
    widths. It is only used to reserve room for labels, always with some margin on top.
    """
    ems = 0.0
    for char in text:
        if char in _NARROW:
            ems += 0.30
        elif char in _WIDE:
            ems += 0.88
        elif char.isupper() or char.isdigit():
            ems += 0.64
        else:
            ems += 0.54
    return ems * size


def truncate(text: str, max_width: float, size: float) -> str:
    """Shorten ``text`` with an ellipsis until it fits ``max_width``."""
    if text_width(text, size) <= max_width:
        return text
    shortened = text
    while shortened and text_width(shortened + "…", size) > max_width:
        shortened = shortened[:-1]
    return shortened.rstrip() + "…"


def _n(value: float) -> str:
    """A compact, stable number: at most two decimals, no trailing zeros."""
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _stylesheet() -> str:
    def rules(column: int) -> str:
        return "".join(
            f".f-{role}{{fill:{colours[column]}}}.k-{role}{{stroke:{colours[column]}}}"
            for role, colours in PALETTE.items()
        )

    return (
        f"text{{font-family:{FONT_FAMILY}}}"
        ".num{font-variant-numeric:tabular-nums}"
        f"{rules(0)}"
        f"@media (prefers-color-scheme:dark){{{rules(1)}}}"
    )


class Canvas:
    """Collects shapes and renders them as one self-contained SVG document."""

    def __init__(self, width: float, height: float, *, title: str, description: str) -> None:
        self.width = width
        self.height = height
        self._title = title
        self._description = description
        self._shapes: list[str] = []

    def rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        role: str,
        *,
        radius: float = 0.0,
        opacity: float | None = None,
    ) -> None:
        if width <= 0 or height <= 0:
            return
        extra = f' rx="{_n(radius)}"' if radius else ""
        extra += f' opacity="{_n(opacity)}"' if opacity is not None else ""
        self._shapes.append(
            f'<rect class="f-{role}" x="{_n(x)}" y="{_n(y)}" '
            f'width="{_n(width)}" height="{_n(height)}"{extra}/>'
        )

    def outline(
        self, x: float, y: float, width: float, height: float, role: str, *, radius: float = 0.0
    ) -> None:
        """A hollow rectangle: a hairline in the role's colour and nothing inside."""
        self._shapes.append(
            f'<rect class="k-{role}" x="{_n(x + 0.5)}" y="{_n(y + 0.5)}" '
            f'width="{_n(width - 1)}" height="{_n(height - 1)}" rx="{_n(radius)}" '
            f'fill="none" stroke-width="1"/>'
        )

    def bar(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        role: str,
        *,
        rounded_end: Literal["right", "top"],
        radius: float = 4.0,
    ) -> None:
        """A bar that is square where it meets its baseline and rounded at the data end."""
        if width <= 0 or height <= 0:
            return
        if rounded_end == "right":
            r = min(radius, width, height / 2)
            path = (
                f"M{_n(x)},{_n(y)}H{_n(x + width - r)}"
                f"A{_n(r)},{_n(r)} 0 0 1 {_n(x + width)},{_n(y + r)}"
                f"V{_n(y + height - r)}"
                f"A{_n(r)},{_n(r)} 0 0 1 {_n(x + width - r)},{_n(y + height)}"
                f"H{_n(x)}Z"
            )
        else:
            r = min(radius, height, width / 2)
            path = (
                f"M{_n(x)},{_n(y + height)}V{_n(y + r)}"
                f"A{_n(r)},{_n(r)} 0 0 1 {_n(x + r)},{_n(y)}"
                f"H{_n(x + width - r)}"
                f"A{_n(r)},{_n(r)} 0 0 1 {_n(x + width)},{_n(y + r)}"
                f"V{_n(y + height)}Z"
            )
        self._shapes.append(f'<path class="f-{role}" d="{path}"/>')

    def line(self, x1: float, y1: float, x2: float, y2: float, role: str) -> None:
        self._shapes.append(
            f'<line class="k-{role}" x1="{_n(x1)}" y1="{_n(y1)}" '
            f'x2="{_n(x2)}" y2="{_n(y2)}" stroke-width="1"/>'
        )

    def text(
        self,
        x: float,
        y: float,
        content: str,
        *,
        role: str = "ink",
        size: float = 12.0,
        anchor: Anchor = "start",
        weight: int | None = None,
        numeric: bool = False,
    ) -> None:
        classes = f"f-{role}" + (" num" if numeric else "")
        extra = f' text-anchor="{anchor}"' if anchor != "start" else ""
        extra += f' font-weight="{weight}"' if weight else ""
        self._shapes.append(
            f'<text class="{classes}" x="{_n(x)}" y="{_n(y)}" '
            f'font-size="{_n(size)}"{extra}>{escape(content)}</text>'
        )

    def text_runs(self, x: float, y: float, runs: list[tuple[str, str]], *, size: float) -> None:
        """One line of text in several colours: ``runs`` is a list of (content, role).

        The renderer places each run right after the previous one, so the runs can never
        overlap, however far off our own width estimate is.
        """
        spans = "".join(
            f'<tspan class="f-{role} num"{' dx="6"' if index else ""}>{escape(content)}</tspan>'
            for index, (content, role) in enumerate(runs)
        )
        self._shapes.append(f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}">{spans}</text>')

    def header(self, title: str, subtitle: str, *, x: float = 24.0) -> float:
        """Draw the title block and return the y coordinate where the chart may start."""
        self.text(x, 32, title, size=15, weight=600)
        if not subtitle:
            return 52
        self.text(x, 52, subtitle, role="ink2", size=12.5)
        return 74

    def render(self) -> str:
        w, h = _n(self.width), _n(self.height)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'width="{w}" height="{h}" role="img" aria-labelledby="chart-title chart-desc">'
            f'<title id="chart-title">{escape(self._title)}</title>'
            f'<desc id="chart-desc">{escape(self._description)}</desc>'
            f"<style>{_stylesheet()}</style>"
            f'<rect class="f-surface k-grid" x="0.5" y="0.5" width="{_n(self.width - 1)}" '
            f'height="{_n(self.height - 1)}" rx="8" stroke-width="1"/>'
            + "".join(self._shapes)
            + "</svg>\n"
        )
