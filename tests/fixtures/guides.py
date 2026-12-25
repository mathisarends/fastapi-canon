import re
from functools import cache
from pathlib import Path


@cache
def guide_anchors(guide: Path) -> set[str]:
    prose = re.sub(r"^```.*?^```", "", guide.read_text("utf-8"), flags=re.M | re.S)
    headings = re.findall(r"^#+ (.+)$", prose, flags=re.M)
    return {
        re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        for heading in headings
    } | set(re.findall(r'<a (?:id|name)="([^"]+)"', prose))
