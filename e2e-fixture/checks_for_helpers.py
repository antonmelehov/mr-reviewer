from helpers import format_currency, slugify


def check_slugify_basic():
    assert slugify("Hello World") == "hello-world"


def check_slugify_respects_max_length():
    assert len(slugify("a very long title that keeps going", max_length=10)) <= 10


def check_format_currency_basic():
    assert format_currency(19.5, "USD") == "19.50 USD"
