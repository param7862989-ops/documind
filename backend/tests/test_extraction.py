"""Facts in a document must survive extraction unchanged."""
from app.services.text_cleaner import clean_text


def test_hyphenated_words_are_rejoined_but_number_ranges_are_not():
    cleaned = clean_text("confiden-\ntiality for 2024-\n2026 at 10-\n20 percent")
    assert "confidentiality" in cleaned
    assert "20242026" not in cleaned
    assert "1020" not in cleaned
