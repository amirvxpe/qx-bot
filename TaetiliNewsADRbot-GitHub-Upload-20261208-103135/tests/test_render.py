from datetime import timedelta

from conftest import incoming

from bot.domain import PROVINCES
from bot.render import news_deliveries, news_pages, report_pages, split_blocks, telegram_length


def test_report_has_all_provinces_and_no_false_open(store, claim):
    pages = report_pages([], claim.day, "@testbot")
    text = "\n".join(pages)
    assert all(province in text for province in PROVINCES)
    assert "در منابع متصل اعلامی نداریم" in text
    assert "🟢" not in text
    assert all(len(page) <= 3500 for page in pages)


def test_dates_and_city_scope_preserved(store, claim):
    store.finish(incoming(store), [claim])
    report = "\n".join(report_pages(store.facts(), claim.day, "@testbot"))
    assert "مدارس" in report and "صبح" in report and "غیرحضوری" in report
    assert "سراسر استان" not in report
    wrong_day = "\n".join(report_pages(store.facts(), claim.day + timedelta(days=1), "@testbot"))
    assert claim.details not in wrong_day


def test_html_escaped_untrusted_source(store, claim):
    row = incoming(store)
    store.finish(row, [claim.model_copy(update={"details": "<script>bad</script>"})])
    text = "\n".join(news_pages(store.facts(), "@testbot"))
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "تأیید رسمی مستقل انجام نشده" in text


def test_splitter():
    assert split_blocks(["a" * 2000, "b" * 2000]) == ["a" * 2000, "b" * 2000]


def test_audience_explicit_even_if_details_incomplete(store, claim):
    store.finish(
        incoming(store),
        [claim.model_copy(update={"audience": "primary", "details": "مدارس غیرحضوری است."})],
    )
    assert "ابتدایی" in "\n".join(news_pages(store.facts(), "@testbot"))
    assert "ابتدایی" in "\n".join(report_pages(store.facts(), claim.day, "@testbot"))


def test_telegram_html_and_emoji_lengths():
    assert telegram_length("<b>&amp;😀</b>") == 3
    assert len(split_blocks(["😀" * 1000, "😀" * 1000])) == 2


def test_each_news_page_has_own_provenance(store, claim):
    for i in range(12):
        store.finish(
            incoming(store, text=f"خبر {i}", mid=i + 1),
            [claim.model_copy(update={"city": f"شهر {i}", "details": "شرح خبر آزمایشی " * 35})],
        )
    pages = news_deliveries(store.facts(), "@testbot")
    assert len(pages) > 1
    all_refs = []
    for text, refs in pages:
        assert telegram_length(text) <= 3500
        assert text.endswith("@testbot")
        assert refs
        all_refs.extend(refs)
    assert sorted(all_refs) == sorted(row["id"] for row in store.facts())
