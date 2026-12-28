"""Write the README's picture of the bus, in a light and a dark variant: things happen in three
places, each is written once, and the subscribers that asked for it decide what follows.

    uv run python scripts/readme_assets/bus.py

Same blocks, colours and SMIL animation as flow.py: one thing happens at a time, and it reaches
those who asked for it, each at its own speed. Without animation the arrows say the same.
"""

from flow import OUT, THEMES

W, H = 960, 484
FROM = (
    (132, "Someone writes", "on a messaging app"),
    (244, "Your app does something", "a booking, a payment"),
    (356, "Another system", "someone enrolled there"),
)
# Examples, and room for more: what follows from an event is never a closed list.
TO = (
    (110, "Pick the moment", "answer now, wait, follow up"),
    (188, "Reach out first", "a touchpoint, on any channel"),
    (266, "Bring in a person", "the team's phones ring"),
    (344, "Teach the ads", "who came, not who clicked"),
    (422, "Anything else", "your own subscriber"),
)
HEAR = ((0, 2), (1, 3), (1, 3, 4))  # who asked for each of the three: never simply everyone
LEFT, MID, RIGHT, Y = 250, 460, 712, 244
BOX = (650, 22, 298, 448)  # the subscribers'
SMALL, BIG = (34, 20, 18), (92, 53, 24)  # half width, half height, side height
SLOT, DUR = 2.6, 7.8  # seconds for one thing, and for the three of them


def block(x: int, y: int, size: tuple[int, int, int], t: dict, open_: bool = False) -> str:
    w, h, d = size
    faces = {
        "left": f"{x - w},{y} {x},{y + h} {x},{y + h + d} {x - w},{y + d}",
        "right": f"{x + w},{y} {x},{y + h} {x},{y + h + d} {x + w},{y + d}",
        "top": f"{x},{y - h} {x + w},{y} {x},{y + h} {x - w},{y}",
    }
    dashes = 'stroke-dasharray="3 4" ' if open_ else ""  # a place still open
    return "".join(
        f'<polygon points="{p}" fill="{"none" if open_ else t[face]}" stroke="{t["edge"]}" '
        f'stroke-width="1" {dashes}stroke-linejoin="round"/>'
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
    # Each comes in at its own height on the square; what goes out leaves from one corner.
    ports, reach = (Y - 20, Y, Y + 42), (BIG[0] - 34, BIG[0], BIG[0] - 32)
    ends = [(MID - w - 6, p) for w, p in zip(reach, ports, strict=True)]
    in_ = [path(LEFT + 42, row[0], *end) for row, end in zip(FROM, ends, strict=True)]
    out = [path(MID + BIG[0] + 6, Y, RIGHT - 42, row[0]) for row in TO]
    x, y, w, h = BOX
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        "font-family=\"-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, "
        'sans-serif">',
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="none" '
        f'stroke="{t["line"]}" stroke-width="1.5"/>',
        label(x + 24, y + 28, "start", "Subscribers", "each decides what follows", t),
    ]
    for d, end in zip(in_, ends, strict=True):
        parts.append(arrow(d, *end, t))
    for d, row in zip(out, TO, strict=True):
        parts.append(arrow(d, RIGHT - 42, row[0], t))
    parts.append(block(MID, Y, BIG, t))
    parts.append(label(MID, Y + BIG[1] + BIG[2] + 28, "middle", "The bus", "written once", t))
    for row, name, note in FROM:
        parts.append(block(LEFT, row, SMALL, t))
        parts.append(label(LEFT - 50, row + 2, "end", name, note, t))
    for row, name, note in TO:
        parts.append(block(RIGHT, row, SMALL, t, open_=row == TO[-1][0]))
        parts.append(label(RIGHT + 50, row + 2, "start", name, note, t))
    for i, d in enumerate(in_):
        parts.append(dot(d, t["msg"], i * SLOT, 0.9))
        for n, who in enumerate(HEAR[i]):
            parts.append(dot(out[who], t["reply"], i * SLOT + 1.0, 0.8 + 0.3 * n))
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


if __name__ == "__main__":
    for name, theme in THEMES.items():
        path_ = OUT / f"bus-{name}.svg"
        path_.write_text(render(theme))
        print(path_.relative_to(OUT.parents[2]))
