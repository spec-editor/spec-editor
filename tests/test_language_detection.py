"""Tests for language auto-detection in main.py."""

from src.main import _auto_detect_language


class TestAutoDetectLanguage:
    """Language auto-detection from source documents."""

    def test_russian_detected(self, tmp_path, monkeypatch):
        """Cyrillic > 30% → Russian prompts."""
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        (source_dir / "requirements.md").write_text(
            "\u0411\u0438\u0437\u043d\u0435\u0441-\u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f: \u041f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u0430 \u0443\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u0438\u044f \u0441\u0435\u0442\u044c\u044e \u0441\u0430\u0439\u0442\u043e\u0432 v1.0. "
            "\u041e\u0441\u043d\u043e\u0432\u043d\u0430\u044f \u0446\u0435\u043b\u044c: \u0441\u043e\u0437\u0434\u0430\u043d\u0438\u0435 \u0446\u0435\u043d\u0442\u0440\u0430\u043b\u0438\u0437\u043e\u0432\u0430\u043d\u043d\u043e\u0439 \u043f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u044b \u0434\u043b\u044f \u0433\u0435\u043d\u0435\u0440\u0430\u0446\u0438\u0438, "
            "\u043c\u0430\u0441\u0448\u0442\u0430\u0431\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044f \u0438 \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0438 \u0441\u0435\u0442\u0438 \u0441\u0430\u0439\u0442\u043e\u0432. \u041a\u0440\u0438\u0442\u0435\u0440\u0438\u0438 \u0443\u0441\u043f\u0435\u0445\u0430: "
            "\u0441\u043a\u043e\u0440\u043e\u0441\u0442\u044c \u0437\u0430\u043f\u0443\u0441\u043a\u0430. \u0420\u043e\u043b\u0438: \u041e\u043f\u0435\u0440\u0430\u0442\u043e\u0440, \u041c\u043e\u0434\u0435\u0440\u0430\u0442\u043e\u0440, SEO-\u0441\u043f\u0435\u0446\u0438\u0430\u043b\u0438\u0441\u0442.",
            encoding="utf-8",
        )

        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == ["ru"], f"Expected 'ru', got {called_lang}"

    def test_english_not_changed(self, tmp_path, monkeypatch):
        """English text → language stays unchanged."""
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        (source_dir / "requirements.md").write_text(
            "Business Requirements: Site Matrix Platform v1.0. "
            "The main goal is creating a centralized platform for generating "
            "and scaling a network of sites. Success criteria: launch speed.",
            encoding="utf-8",
        )

        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == [], (
            f"Should not change language for English text, got {called_lang}"
        )

    def test_no_source_dir(self, tmp_path, monkeypatch):
        """No source/ directory → no language change."""
        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == []

    def test_mixed_russian_dominates(self, tmp_path, monkeypatch):
        """Mixed text where Cyrillic > 30% of alpha chars → Russian."""
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        # ~50% Cyrillic, 50% Latin (some English tech terms)
        (source_dir / "requirements.md").write_text(
            "API \u0434\u043e\u043b\u0436\u043d\u043e \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0442\u044c REST \u0438 GraphQL. "
            "\u0411\u0430\u0437\u0430 \u0434\u0430\u043d\u043d\u044b\u0445 PostgreSQL \u0441 \u0440\u0435\u043f\u043b\u0438\u043a\u0430\u0446\u0438\u0435\u0439. "
            "Docker \u043a\u043e\u043d\u0442\u0435\u0439\u043d\u0435\u0440\u044b \u0434\u043b\u044f \u0434\u0435\u043f\u043b\u043e\u044f. "
            "\u041c\u043e\u043d\u0438\u0442\u043e\u0440\u0438\u043d\u0433 \u0447\u0435\u0440\u0435\u0437 Prometheus \u0438 Grafana. "
            "\u0422\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f \u043a \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\u0441\u0442\u0438: JWT, RBAC, CORS.",
            encoding="utf-8",
        )

        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == ["ru"], (
            f"Expected 'ru' for mixed Russian-dominant text, got {called_lang}"
        )

    def test_empty_source_dir(self, tmp_path, monkeypatch):
        """Empty source/ → no language change."""
        source_dir = tmp_path / "source"
        source_dir.mkdir()

        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == []

    def test_multiple_files(self, tmp_path, monkeypatch):
        """Language detection across multiple source files."""
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        (source_dir / "business.md").write_text(
            "\u0411\u0438\u0437\u043d\u0435\u0441-\u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f \u043a \u043f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u0435. \u0424\u0443\u043d\u043a\u0446\u0438\u043e\u043d\u0430\u043b\u044c\u043d\u044b\u0435 \u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f.",
            encoding="utf-8",
        )
        (source_dir / "technical.md").write_text(
            "\u0422\u0435\u0445\u043d\u0438\u0447\u0435\u0441\u043a\u0438\u0439 \u0434\u0438\u0437\u0430\u0439\u043d \u0441\u0438\u0441\u0442\u0435\u043c\u044b. \u0410\u0440\u0445\u0438\u0442\u0435\u043a\u0442\u0443\u0440\u0430 \u0438 \u043a\u043e\u043c\u043f\u043e\u043d\u0435\u043d\u0442\u044b.",
            encoding="utf-8",
        )

        from unittest.mock import MagicMock

        settings = MagicMock()
        settings.prompt_language = "en"

        called_lang = []

        def fake_set_lang(lang):
            called_lang.append(lang)

        monkeypatch.setattr("src.agents.prompts.set_prompt_language", fake_set_lang)

        _auto_detect_language(tmp_path, settings)
        assert called_lang == ["ru"]
