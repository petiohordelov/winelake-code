import datetime as dt
import re
from pathlib import Path

import prompt
import tools
from format_bg import NBSP

REPO = Path(__file__).resolve().parents[2]
VIEWS = REPO / "terraform" / "services" / "marts" / "views"


def test_system_prompt_is_the_prompt_then_the_knowledge_in_order():
    text = prompt.fixed_text()
    assert text.startswith("# Winelake Справки")
    order = [text.index(marker) for marker in (
        prompt.KNOWLEDGE_HEADING,
        "## Фирмата и думите ѝ",
        "## Капани",
        "## Грозде, ведомости и проследимост",
        "## Продажби",
        "## Таблиците в curated",
        "## Какво още няма в езерото",
        "## Как изглежда една справка",
    )]
    assert order == sorted(order)


def test_every_mart_and_every_column_is_in_the_knowledge():
    # A mart the model has not been told about does not exist for it, and a
    # column it does not know it will guess. Adding a mart or a column means
    # adding it to knowledge/ in the same pull request.
    text = prompt.fixed_text()
    views = sorted(VIEWS.glob("*.yml"))
    assert views, "no mart definitions found"
    for view in views:
        assert f"marts.{view.stem}" in text, f"marts.{view.stem} is not described in knowledge/"
        columns = re.findall(r"\{name:\s*([a-z0-9_]+)\s*,", view.read_text(encoding="utf-8"))
        assert columns
        missing = [c for c in columns if f"`{c}`" not in text]
        assert not missing, f"marts.{view.stem}: columns not described in knowledge/: {missing}"


def test_the_prompt_names_every_tool_and_only_real_ones():
    text = prompt.fixed_text()
    names = {spec["name"] for spec in tools.TOOL_SPECS}
    for name in names:
        assert f"`{name}`" in text
    mentioned = set(re.findall(r"`((?:run|find|make|request|trace|work)_[a-z_]+)`", text))
    assert mentioned <= names
    # The original project's batch trace and work cards are not offered in winelake.
    assert not {"trace_batch", "work_card", "work_cards_on"} & names


def test_examples_in_the_knowledge_pass_the_sql_guard():
    from sql_guard import check_sql

    blocks = re.findall(r"```sql\n(.*?)```", prompt.fixed_text(), flags=re.S)
    assert len(blocks) >= 4
    for sql in blocks:
        check_sql(sql, ("marts", "curated"))


def test_placeholders_shown_in_the_knowledge_really_render():
    import format_bg

    text = prompt.fixed_text()
    shown = re.findall(r"\| `(\{\{[^`]+\}\})` \| ([^|(]+)", text)
    assert len(shown) >= 8
    for placeholder, result in shown:
        assert format_bg.render(placeholder).replace(NBSP, " ") == result.strip(), placeholder


def test_changing_lines_come_after_the_cache_point():
    blocks = prompt.system_blocks(data_as_of="2026-11-14", personal_data=False, today=dt.date(2026, 11, 15))
    assert [list(b) for b in blocks] == [["text"], ["cachePoint"], ["text"]]
    assert blocks[0]["text"] == prompt.fixed_text()
    tail = blocks[2]["text"].replace(NBSP, " ")
    assert "Днес е 15.11.2026 г." in tail
    assert "Данните са към 14.11.2026 г." in tail
    assert "няма право да вижда лични данни" in tail
    # The fixed part is the same for every user and every day.
    other = prompt.system_blocks(data_as_of=None, personal_data=True, today=dt.date(2027, 1, 1))
    assert other[0] == blocks[0]
    assert "Не е известно към коя дата" in other[2]["text"]
    assert "има право да вижда лични данни" in other[2]["text"]

    plain = prompt.system_blocks(data_as_of=None, personal_data=False, cache=False)
    assert all("cachePoint" not in b for b in plain)


def test_no_english_sentences_left_for_the_user():
    # Column and tool names are English and stay so; whole English sentences
    # in the prompt mean something was pasted in untranslated.
    text = re.sub(r"```.*?```", "", prompt.fixed_text(), flags=re.S)
    text = re.sub(r"`[^`]*`", "", text)
    assert not re.findall(r"\b(?:[A-Za-z]{3,}\s+){4,}[A-Za-z]{3,}\b", text)


def test_totals_come_from_the_query():
    # Dev test, 15.11.2026: the model added an "Общо" row itself and was 10 € off.
    text = prompt.fixed_text()
    assert "не ги събирайте от редовете" in text
    assert "GROUP BY ROLLUP" in text


def test_personal_data_is_asked_for_not_talked_about():
    # Dev test, 16.11.2026: with the right, the model asked "искате ли да
    # поискам достъп" instead of calling the tool; without it, it offered to.
    text = prompt.fixed_text()
    assert "не питайте дали да го поискате" in text
    assert "не предлагайте да поискате достъп" in text


def test_no_announcing_before_a_tool():
    # Seen since Task 4: "Ще извлека данните…", "Ето първите пет:" twice.
    assert "Не обявявайте какво ще направите" in prompt.fixed_text()


def test_the_smallest_sum_comes_from_a_query_too():
    # Still seen 18.11.2026: a difference or a share worked out by the model.
    assert "Това важи и за най-малката сметка" in prompt.fixed_text()


def test_breakdowns_come_from_the_query_too():
    # Prod check, 18.11.2026: the total was right, the lines under it were
    # summed by the model and ~531 € off ("≈ 530 €").
    text = prompt.fixed_text()
    assert "всеки ред е ред от заявка" in text
    assert "Не пишете „≈“" in text


def test_names_are_quoted_as_stored():
    assert "пишете точно както са в данните" in prompt.fixed_text()


def test_credit_notes_are_summed_as_stored():
    # The lesson of the original project: a credit note is negative and is never
    # subtracted again, and a sale abroad is not a credit note.
    text = prompt.fixed_text()
    assert "Кредитните известия са записани с **отрицателни** суми" in text
    assert "нищо не се изважда и знакът не се обръща" in text
    assert "обикновени фактури, не известия" in text


def test_sugar_is_averaged_by_weight_never_summed():
    text = prompt.fixed_text()
    assert "се осредняват, никога не се събират" in text
    assert "sum(sugar_brix * kg) / sum(kg)" in text


def test_nothing_left_from_the_original_project():
    text = prompt.fixed_text().lower()
    for word in ("мляко", "млеко", "кашкавал", "сирене", "експедиц", "obj"):
        assert word not in text, word


def test_coming_is_told_apart_from_never():
    text = prompt.fixed_text()
    assert "### Предстои: части от програмата, които още не са подредени" in text
    assert "### Няма и няма да дойде от програмата" in text
    assert "ще бъде добавено" in text
    assert "Не обещавайте дата" in text


def test_an_empty_period_is_not_called_coming():
    assert "важи само за областите по-горе, не за периоди" in prompt.fixed_text()


def test_every_table_the_model_is_shown_exists():
    # The jury, 05.12: the bot was shown marts.sales_lines, a table of the
    # project winelake was built from, and the "data as of" read a table that
    # isn't here either. Every table named in what the model reads, and the
    # one the app reads the night from, must exist in this repository.
    curated = set()
    for path in (REPO / "schemas").glob("*.yml"):
        found = re.search(r"^curated_table:\s*(\S+)", path.read_text(encoding="utf-8"), re.M)
        if found:
            curated.add(found.group(1))
    marts = {path.stem for path in VIEWS.glob("*.yml")}
    shown = prompt.fixed_text() + " ".join(spec["description"] for spec in tools.TOOL_SPECS)
    named = set(re.findall(r"\b(marts|curated)\.([a-z_][a-z0-9_]*)", shown))
    missing = sorted(f"{db}.{name}" for db, name in named
                     if name not in (marts if db == "marts" else curated))
    assert not missing, f"shown to the model, but not in this repository: {missing}"
    default = re.search(r'"FRESHNESS_TABLE", "([a-z_]+)"', (Path(__file__).parent / "app.py").read_text(encoding="utf-8"))
    assert default and default.group(1) in curated, "the app reads the night from a table that isn't here"
