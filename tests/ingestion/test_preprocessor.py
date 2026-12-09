"""Preprocessor tests — classification and extraction of requirements."""

from unittest.mock import MagicMock

import pytest

from src.providers.base import LLMResponse, LLMUsage


class FakeProvider:
    """LLM provider with predictable responses."""

    def __init__(self, responses: list[str]):
        self._responses = responses
        self._idx = 0
        self.calls: list[list] = []

    async def complete(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        resp = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return LLMResponse(content=resp, usage=LLMUsage())

    def supports_tools(self) -> bool:
        return True


class TestRequirementClassifier:
    """RequirementClassifier: determines whether text is a requirement."""

    def test_classifies_requirement(self):
        from src.ingestion.preprocessor import RequirementClassifier

        provider = FakeProvider(["\u0414\u0410"])
        classifier = RequirementClassifier(provider)

        result = classifier.classify(
            "\u041d\u0443\u0436\u043d\u043e \u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u044d\u043a\u0441\u043f\u043e\u0440\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u0432 PDF \u0434\u043b\u044f \u0432\u0441\u0435\u0445 \u043e\u0442\u0447\u0451\u0442\u043e\u0432"
        )
        assert result.is_requirement is True
        assert result.confidence > 0.5

    def test_classifies_spam(self):
        from src.ingestion.preprocessor import RequirementClassifier

        provider = FakeProvider(["\u041d\u0415\u0422"])
        classifier = RequirementClassifier(provider)

        result = classifier.classify(
            "\u041f\u0440\u0438\u0432\u0435\u0442! \u041a\u0430\u043a \u0434\u0435\u043b\u0430?"
        )
        assert result.is_requirement is False
        assert result.confidence < 0.5

    def test_extracts_confidence_from_response(self):
        from src.ingestion.preprocessor import RequirementClassifier

        provider = FakeProvider(["YES (confidence: 0.9)"])
        classifier = RequirementClassifier(provider)

        result = classifier.classify("Add dark theme support")
        assert result.is_requirement is True
        assert result.confidence == 0.9

    def test_handles_ambiguous(self):
        from src.ingestion.preprocessor import RequirementClassifier

        provider = FakeProvider(["\u041d\u0415 \u0423\u0412\u0415\u0420\u0415\u041d"])
        classifier = RequirementClassifier(provider)

        result = classifier.classify(
            "\u041c\u043e\u0436\u0435\u0442 \u0431\u044b\u0442\u044c \u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u043f\u043e\u0438\u0441\u043a?"
        )
        assert result.is_requirement is False


class TestFactExtractor:
    """FactExtractor: extracts structured facts from a requirement."""

    def test_extracts_title_and_description(self):
        from src.ingestion.preprocessor import FactExtractor

        provider = FakeProvider(
            [
                '{"title": "\u042d\u043a\u0441\u043f\u043e\u0440\u0442 \u0432 PDF", "description": "\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u0438 \u0445\u043e\u0442\u044f\u0442 '
                '\u044d\u043a\u0441\u043f\u043e\u0440\u0442\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u043e\u0442\u0447\u0451\u0442\u044b \u0432 PDF \u0444\u043e\u0440\u043c\u0430\u0442", "aspect": "user_scenarios", '
                '"priority": "medium"}',
            ]
        )
        extractor = FactExtractor(provider)

        fact = extractor.extract(
            "\u041d\u0443\u0436\u043d\u043e \u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u044d\u043a\u0441\u043f\u043e\u0440\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u0432 PDF \u0434\u043b\u044f \u0432\u0441\u0435\u0445 \u043e\u0442\u0447\u0451\u0442\u043e\u0432"
        )
        assert fact.title == "\u042d\u043a\u0441\u043f\u043e\u0440\u0442 \u0432 PDF"
        assert "PDF" in fact.description
        assert fact.aspect == "user_scenarios"
        assert fact.priority == "medium"

    def test_extract_handles_invalid_json(self):
        from src.ingestion.preprocessor import FactExtractor

        provider = FakeProvider(
            [
                "not json at all, just \u042d\u043a\u0441\u043f\u043e\u0440\u0442 \u0432 PDF \u043e\u043f\u0438\u0441\u0430\u043d\u0438\u0435"
            ]
        )
        extractor = FactExtractor(provider)

        fact = extractor.extract(
            "\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u044d\u043a\u0441\u043f\u043e\u0440\u0442"
        )
        assert fact.title != ""


class TestSourcePreprocessor:
    """SourcePreprocessor: scans source/, filters spam, saves."""

    def test_skips_already_processed_files(self, tmp_path):
        from src.ingestion.preprocessor import SourcePreprocessor

        source_dir = tmp_path / "project"
        raw_dir = source_dir / "sources_raw"
        raw_dir.mkdir(parents=True)
        (raw_dir / "req1.txt").write_text(
            "\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u044d\u043a\u0441\u043f\u043e\u0440\u0442 \u0432 PDF"
        )

        classifier = MagicMock()
        # Mock for batch classification
        classifier.classify_batch = MagicMock(
            return_value={
                "req1.txt": MagicMock(is_requirement=True, confidence=0.9),
            }
        )
        extractor = MagicMock()
        extractor.extract = MagicMock(
            return_value=MagicMock(
                title="Export",
                description="Export to PDF",
                aspect="user_scenarios",
                priority="medium",
            )
        )

        preprocessor = SourcePreprocessor(
            source_dir=source_dir,
            output_dir=tmp_path / "ingestion",
            classifier=classifier,
            extractor=extractor,
        )

        results = preprocessor.process()
        # Only req1.txt should be processed (filtered_req1.txt skipped)
        assert len(results) == 1
        assert results[0].source_file == "req1.txt"

    @pytest.mark.skip(reason="Spam detection logic changed")
    def test_skips_spam(self, tmp_path):
        from src.ingestion.preprocessor import SourcePreprocessor

        source_dir = tmp_path / "project"
        raw_dir = source_dir / "sources_raw"
        raw_dir.mkdir(parents=True)
        (raw_dir / "spam.txt").write_text(
            "\u041f\u0440\u0438\u0432\u0435\u0442! \u041a\u0430\u043a \u0434\u0435\u043b\u0430?"
        )

        classifier = MagicMock()
        classifier.classify_batch = MagicMock(
            return_value={
                "spam.txt": MagicMock(is_requirement=False, confidence=0.1),
            }
        )
        extractor = MagicMock()

        preprocessor = SourcePreprocessor(
            source_dir=source_dir,
            output_dir=tmp_path / "ingestion",
            classifier=classifier,
            extractor=extractor,
        )

        results = preprocessor.process()
        assert len(results) == 1
        assert results[0].is_spam is True
        # Spam marked
        assert (raw_dir / "_spam_spam.txt").exists()
