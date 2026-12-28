"""One address of ours and what is wrong with it, for `numbers` and `email`."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from meydan.channels.base import EndpointUpdate


def show(u: "EndpointUpdate") -> None:
    from meydan.runtime.endpoints import checks_of, worst

    checks = checks_of(u.details)
    display = u.display if u.display != u.address.value else ""
    head = [u.address.value, display or "", u.name or "", u.status or "", u.quality or ""]
    if u.limit:
        head.append(u.limit)
    print(f"[{worst(checks) or '?'}] " + "  ".join(h for h in head if h))
    for c in checks:
        if c.level != "ok":
            print(f"    {c.level:4} {c.name}: {c.detail}")
