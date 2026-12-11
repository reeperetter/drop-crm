import pytest

from desktop_crm.crm_logic import matches_query


@pytest.mark.parametrize("q", ["", "   ", None])
def test_empty_query_matches_everything(q):
    assert matches_query(q, "будь-що", None)
    assert matches_query(q)


def test_case_insensitive_cyrillic_and_latin():
    assert matches_query("ІВАНОВ", "Іванов Іван")
    assert matches_query("iphone", "Apple iPhone 13")


def test_multiple_words_any_order_and_any_field():
    assert matches_query("чорний iphone", "iPhone 13", "чорний, 128GB")
    assert matches_query("128gb iphone", "iPhone 13", "чорний, 128GB")


def test_all_words_must_match():
    assert not matches_query("iphone червоний", "iPhone 13", "чорний")


def test_none_fields_are_ignored_and_numbers_are_searchable():
    assert matches_query("15", 15, None, "x")
    assert not matches_query("zzz", None, None)


@pytest.mark.parametrize(
    "query",
    ["050 123 45 67", "0501234567", "050-123-45-67", "(050) 123 45 67", "123 45 67"],
)
def test_phone_found_regardless_of_formatting(query):
    assert matches_query(query, "Іван Петренко", "+38 (050) 123-45-67, Київ")


def test_other_phone_is_not_found():
    assert not matches_query("050 999 99 99", "Іван", "+38 (050) 123-45-67")


def test_ttn_with_spaces_found_without_spaces_and_vice_versa():
    assert matches_query("20450012", "2045 0012 3456 7890")
    assert matches_query("2045 0012 3456 7890", "20450012345678900")


def test_digits_do_not_glue_across_fields():
    # «123» + «456» не повинні давати збіг із «23456»
    assert not matches_query("23456", "123", "456")


def test_short_numeric_query_is_plain_substring():
    assert matches_query("12", "ТТН 2012")
    assert not matches_query("99", "ТТН 2012")


def test_mixed_letters_and_digits_use_word_search():
    assert matches_query("ттн 2045", "ТТН 2045 0012")
    assert not matches_query("ттн 9999", "ТТН 2045 0012")


@pytest.mark.parametrize("q", ["a(b", "(((", "[x", "\\d+", ".*"])
def test_special_characters_are_not_regex(q):
    assert not matches_query(q, "звичайний текст")
    assert matches_query(q, f"прикріплено {q} тут")
