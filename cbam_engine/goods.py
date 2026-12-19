"""Which CBAM good a CN code is, and what a report must say about it.

The codes are Table 1 in Annex I, point 2, of (EU) 2025/2547. What to report is Annex IV, point 2,
of the same regulation. Iron and steel only, like the rest of the app."""

from typing import NamedTuple


class Category(NamedTuple):
    name: str
    cn: tuple[str, ...]  # how its codes start
    alloys: tuple[str, ...] = ()  # mass % to report
    scrap: bool = False  # tonnes of scrap per tonne, and the part that is pre-consumer
    # The main reducing agent. "known" means only if the plant knows it.
    reducing_agent: str = ""


_STEEL = ("manganese", "chromium", "nickel", "other_alloys")

CATEGORIES = (
    Category("Sintered ore", ("260112",)),
    Category("Pig iron", ("7201",), _STEEL, reducing_agent="required"),
    Category("Ferro-manganese", ("72021",), ("manganese", "carbon")),
    Category("Ferro-chromium", ("72024",), ("chromium", "carbon")),
    Category("Ferro-nickel", ("72026",), ("nickel", "carbon")),  # the Journal drops "Ni"
    Category("Direct reduced iron", ("7203",), _STEEL, reducing_agent="required"),
    Category(
        "Crude steel", ("7206", "7207", "7218", "7224"), _STEEL, scrap=True, reducing_agent="known"
    ),
    Category(
        "Iron or steel products",
        (
            *("7205", "7208", "7209", "7210", "7211", "7212", "7213", "7214", "7215", "7216"),
            *("7217", "7219", "7220", "7221", "7222", "7223", "7225", "7226", "7227", "7228"),
            *("7229", "7301", "7302", "7303", "7304", "7305", "7306", "7307", "7308", "7309"),
            *("7310", "7311", "7318", "7326"),
        ),
        _STEEL,
        scrap=True,
        reducing_agent="known",
    ),
)


def category(cn_code: str) -> Category | None:
    """None if CBAM doesn't cover the code, such as 7315 for chains."""
    code = cn_code.replace(" ", "")
    return next((c for c in CATEGORIES if code.startswith(c.cn)), None)
