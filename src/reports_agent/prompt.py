"""Builds the system prompt: prompt.bg.md, then every file in knowledge/ in
name order, then a few lines that change (today, the last loaded night, what
the user may see).

The knowledge files are what replaces "explaining the lake" to the model
(docs/reports-setup.md): the glossary, the traps, one section per mart, the
house style of a report. A new mart is a new file there, one small PR; the
number in front of the name sets the order.

The fixed part comes first with a cache point after it, so it is read at the
cached price on every call after the first; the changing lines come after
the cache point, or they would break the cache every day and per user.
"""

import datetime as dt
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import format_bg

HERE = Path(__file__).resolve().parent
KNOWLEDGE_HEADING = "# Какво знаете за данните"
SOFIA = "Europe/Sofia"  # the user's day, not UTC's: at 00:30 in Sliven it is still yesterday in UTC


@lru_cache(maxsize=1)
def fixed_text() -> str:
    parts = [(HERE / "prompt.bg.md").read_text(encoding="utf-8").strip(), KNOWLEDGE_HEADING]
    for path in sorted((HERE / "knowledge").glob("*.md")):
        parts.append(path.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts) + "\n"


def today_text(*, today: dt.date, data_as_of: str | None, personal_data: bool, confirmed: bool = False) -> str:
    if data_as_of:
        loaded = f"Данните са към {format_bg.date(data_as_of)} (последната заредена нощ)."
    else:
        loaded = "Не е известно към коя дата са данните; ако потребителят пита, кажете го."
    if personal_data and confirmed:
        rights = (
            "Потребителят има право да вижда лични данни и вече е потвърдил достъпа за този разговор: "
            "`find_person` работи, а страницата му показва имената на мястото на `[[контрагент:код]]`. "
            "Не го искайте отново. Вие и сега виждате само кодове."
        )
    elif personal_data:
        rights = "Потребителят има право да вижда лични данни, след потвърждение с причина."
    else:
        rights = "Потребителят няма право да вижда лични данни."
    return f"# Днес\n\nДнес е {format_bg.date(today)} {loaded} {rights}\n"


def system_blocks(*, data_as_of: str | None, personal_data: bool, confirmed: bool = False,
                  today: dt.date | None = None, cache: bool = True) -> list[dict]:
    """The `system` argument of Converse."""
    today = today or dt.datetime.now(ZoneInfo(SOFIA)).date()
    blocks = [{"text": fixed_text()}]
    if cache:
        blocks.append({"cachePoint": {"type": "default"}})
    blocks.append({"text": today_text(today=today, data_as_of=data_as_of, personal_data=personal_data,
                                       confirmed=confirmed)})
    return blocks
