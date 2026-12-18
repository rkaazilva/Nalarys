import re
from typing import Tuple
from src.nlp.slang_dictionary import SLANG_DICTIONARY

class TextPreprocessor:
    def __init__(self, slang_map: dict = None):
        self.slang_map = slang_map or SLANG_DICTIONARY

        # Regex patterns
        self.url_pattern = re.compile(r"https?://\S+|www\.\S+")
        self.mention_pattern = re.compile(r"@[\w_]+")
        self.hashtag_pattern = re.compile(r"#\w+")
        self.emoji_symbols = re.compile(r"[^\w\s\.\,\?\!\-]")
        self.repeated_chars = re.compile(r"(.)\1{2,}")

        # Spam / Giveaway patterns
        self.giveaway_pattern = re.compile(
            r"\b(bismillah|giveaway|give away|tag \d+|semoga menang|wish me luck|done follow|dm min)\b",
            re.IGNORECASE
        )

    def is_spam_or_giveaway(self, text: str) -> bool:
        """Flags promotional spam, follow-for-follow bots, or giveaway entries."""
        if not text or len(text.strip()) < 2:
            return True
        return bool(self.giveaway_pattern.search(text))

    def clean_text(self, text: str) -> str:
        """General cleaning: lowercasing, stripping URLs, mentions, repetitive characters."""
        if not text or not isinstance(text, str):
            return ""

        text = text.lower()
        # Remove URLs
        text = self.url_pattern.sub(" ", text)
        # Remove mentions
        text = self.mention_pattern.sub(" ", text)
        # Remove hashtags
        text = self.hashtag_pattern.sub(" ", text)
        # Reduce repeated characters (e.g. bangeeet -> banget, benerrrr -> bener)
        text = self.repeated_chars.sub(r"\1\1", text)
        # Remove excessive weird symbols while keeping sentence punctuation
        text = self.emoji_symbols.sub(" ", text)
        # Collapse whitespace
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def normalize_slang(self, text: str) -> str:
        """Replaces informal Indonesian slang with standardized terms."""
        tokens = text.split()
        normalized_tokens = [self.slang_map.get(token, token) for token in tokens]
        return " ".join(normalized_tokens)

    def process(self, text: str) -> Tuple[str, bool]:
        """
        Executes full preprocessing pipeline.
        Returns: (cleaned_and_normalized_text, is_spam)
        """
        is_spam = self.is_spam_or_giveaway(text)
        if is_spam:
            return "", True

        cleaned = self.clean_text(text)
        normalized = self.normalize_slang(cleaned)
        return normalized, False

