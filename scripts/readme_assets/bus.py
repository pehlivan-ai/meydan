"""Write the README's picture of the bus, in a light and a dark variant: things happen in three
places, each is written once, and whoever cares hears of it.

    uv run python scripts/readme_assets/bus.py

Same blocks, colours and SMIL animation as flow.py: one thing happens at a time, and it reaches
the three who hear of it at three speeds. Without animation the arrows say the same.
"""

from flow import OUT, THEMES

W, H = 960, 372
ROWS = (64, 176, 288)
FROM = (
    ("Someone writes", "on a messaging app"),
    ("Your app does something", "a booking, a payment"),
    ("Another system", "someone enrolled there"),
)
TO = (
    ("Outcomes", "what it came to, for whom"),
    ("Marketing", "tells the ad networks"),
    ("Your own code", "whatever should follow"),
)
LEFT, MID, RIGHT = 262, 480, 698
SMALL, BIG = (34, 20, 18), (92, 53, 24)  # half width, half height, side height
SLOT, DUR = 2.6, 7.8  # seconds for one thing, and for the three of them


def block(x: int, y: int, size: tuple[int, int, int], t: dict) -> str:
    w, h, d = size
    faces = {
        "left": f"{x - w},{y} {x},{y + h} {x},{y + h + d} {x - w},{y + d}",
        "right": f"{x + w},{y} {x},{y + h} {x},{y + h + d} {x + w},{y + d}",
        "top": f"{x},{y - h} {x + w},{y} {x},{y + h} {x - w},{y}",
    }
    return "".join(
        f'<polygon points="{p}" fill="{t[face]}" stroke="{t["edge"]}" stroke-width="1" '
        f'stroke-linejoin="round"/>'
        for face, p in faces.items()
    )


def label(x: int, y: int, anchor: str, name: str, note: str, t: dict) -> str:
    return (
        f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="15" font-weight="600" '
        f'fill="{t["text"]}">{name}</text>'
        f'<text x="{x}" y="{y + 20}" text-anchor="{anchor}" font-size="12.5" '
        f'fill="{t["muted"]}">{note}</text>'
    )


def path(x0: int, y0: int, x1: int, y1: int) -> str:
    bend = (x1 - x0) // 2
    return f"M{x0},{y0} C{x0 + bend},{y0} {x1 - bend},{y1} {x1},{y1}"


def arrow(d: str, x: int, y: int, t: dict) -> str:
    return (
        f'<path d="{d}" fill="none" stroke="{t["line"]}" stroke-width="2"/>'
        f'<path d="M{x - 8},{y - 5} L{x},{y} L{x - 8},{y + 5}" fill="none" stroke="{t["edge"]}" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    )


def dot(d: str, color: str, start: float, seconds: float) -> str:
    """A dot that goes along `d` from `start` for `seconds`, hidden for the rest of the loop."""
    a, b = round(max(start, 0.01) / DUR, 4), round((start + seconds) / DUR, 4)
    return (
        f'<circle r="6" fill="{color}" opacity="0">'
        f'<animateMotion dur="{DUR}s" repeatCount="indefinite" calcMode="linear" path="{d}" '
        f'keyPoints="0;0;1;1" keyTimes="0;{a};{b};1"/>'
        f'<animate attributeName="opacity" dur="{DUR}s" repeatCount="indefinite" '
        f'calcMode="discrete" values="0;1;0" keyTimes="0;{a};{b}"/></circle>'
    )


def render(t: dict) -> str:
    y = ROWS[1]
    # Each comes in, and leaves, at its own height on the square.
    ports, reach = (y - 20, y, y + 42), (BIG[0] - 34, BIG[0], BIG[0] - 32)
    in_ = [path(LEFT + 42, r, MID - w - 6, p) for r, p, w in zip(ROWS, ports, reach, strict=True)]
    out = [path(MID + w + 6, p, RIGHT - 42, r) for r, p, w in zip(ROWS, ports, reach, strict=True)]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        "font-family=\"-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, "
        'sans-serif">'
    ]
    for d, p, w in zip(in_, ports, reach, strict=True):
        parts.append(arrow(d, MID - w - 6, p, t))
    for d, r in zip(out, ROWS, strict=True):
        parts.append(arrow(d, RIGHT - 42, r, t))
    parts.append(block(MID, y, BIG, t))
    parts.append(label(MID, y + BIG[1] + BIG[2] + 28, "middle", "The bus", "written once", t))
    for r, (name, note) in zip(ROWS, FROM, strict=True):
        parts.append(block(LEFT, r, SMALL, t))
        parts.append(label(LEFT - 50, r + 2, "end", name, note, t))
    for r, (name, note) in zip(ROWS, TO, strict=True):
        parts.append(block(RIGHT, r, SMALL, t))
        parts.append(label(RIGHT + 50, r + 2, "start", name, note, t))
    for i, d in enumerate(in_):
        parts.append(dot(d, t["msg"], i * SLOT, 0.9))
        for d_out, seconds in zip(out, (0.8, 1.1, 1.4), strict=True):
            parts.append(dot(d_out, t["reply"], i * SLOT + 1.0, seconds))
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


if __name__ == "__main__":
    for name, theme in THEMES.items():
        path_ = OUT / f"bus-{name}.svg"
        path_.write_text(render(theme))
        print(path_.relative_to(OUT.parents[2]))
