"""Tests for PromptLoader — multilingual agent prompts."""

from pathlib import Path

import yaml

from src.config.prompt_loader import PromptLoader
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, default_flow_style=False)


SAMPLE_EN = {
    "spec_agent": "You are a senior analyst.\nMethodology: {methodology_description}",
    "orchestrator": "You are an orchestrator.\nEvaluate round {round_num}.",
    "classifier": "Is this a requirement? Answer YES or NO.",
    "extractor": "Extract structured requirement from:\n{text}",
    "deprecation": "Find deprecated IDs in:\n{requirements}",
    "diff_engine": "Compare new vs existing requirements.",
    "helper_spawn": "You are a helper. Role: {role}. Task: {task}.",
}

SAMPLE_RU = {
    "spec_agent": "\u0422\u044b — \u0441\u0442\u0430\u0440\u0448\u0438\u0439 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a.\n\u041c\u0435\u0442\u043e\u0434\u043e\u043b\u043e\u0433\u0438\u044f: {methodology_description}",
    "orchestrator": "\u0422\u044b — \u043e\u0440\u043a\u0435\u0441\u0442\u0440\u0430\u0442\u043e\u0440.\n\u041e\u0446\u0435\u043d\u0438 \u0440\u0430\u0443\u043d\u0434 {round_num}.",
    "classifier": "\u042d\u0442\u043e \u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u0435? \u041e\u0442\u0432\u0435\u0442\u044c \u0414\u0410 \u0438\u043b\u0438 \u041d\u0415\u0422.",
    "extractor": "\u0418\u0437\u0432\u043b\u0435\u043a\u0438 \u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u0435 \u0438\u0437:\n{text}",
    "deprecation": "\u041d\u0430\u0439\u0434\u0438 ID \u0434\u043b\u044f deprecate:\n{requirements}",
    "diff_engine": "\u0421\u0440\u0430\u0432\u043d\u0438 \u043d\u043e\u0432\u044b\u0435 \u0438 \u0441\u0443\u0449\u0435\u0441\u0442\u0432\u0443\u044e\u0449\u0438\u0435 \u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f.",
    "helper_spawn": "\u0422\u044b — \u043f\u043e\u043c\u043e\u0449\u043d\u0438\u043a. \u0420\u043e\u043b\u044c: {role}. \u0417\u0430\u0434\u0430\u0447\u0430: {task}.",
}


class TestPromptLoaderInit:
    def test_loads_default_language(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir)
        assert loader.language == "en"

    def test_loads_specified_language(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)
        _write_yaml(prompts_dir / "ru.yaml", SAMPLE_RU)

        loader = PromptLoader(prompts_dir=prompts_dir, language="ru")
        assert loader.language == "ru"

    def test_falls_back_to_en_when_missing(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir, language="fr")
        # Falls back to en silently
        assert loader.language == "fr"

    def test_raises_when_no_en_available(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        with __import__("pytest").raises(FileNotFoundError):
            PromptLoader(prompts_dir=prompts_dir)


class TestPromptLoaderGet:
    def test_get_prompt_english(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir)
        result = loader.get("spec_agent")
        assert "You are a senior analyst" in result
        assert "{methodology_description}" in result

    def test_get_prompt_russian(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)
        _write_yaml(prompts_dir / "ru.yaml", SAMPLE_RU)

        loader = PromptLoader(prompts_dir=prompts_dir, language="ru")
        result = loader.get("spec_agent")
        assert (
            "\u0441\u0442\u0430\u0440\u0448\u0438\u0439 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a"
            in result
        )

    def test_get_with_format_kwargs(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir)
        result = loader.get("spec_agent", methodology_description="Waterfall v1.0")
        assert "Waterfall v1.0" in result
        assert "You are a senior analyst" in result

    def test_get_missing_key_falls_back_to_en(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        en_data = dict(SAMPLE_EN)
        ru_data = dict(SAMPLE_RU)
        del ru_data["diff_engine"]  # missing in RU
        _write_yaml(prompts_dir / "en.yaml", en_data)
        _write_yaml(prompts_dir / "ru.yaml", ru_data)

        loader = PromptLoader(prompts_dir=prompts_dir, language="ru")
        result = loader.get("diff_engine")
        assert "Compare new vs existing" in result  # en fallback

    def test_get_nonexistent_key_raises(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir)
        with __import__("pytest").raises(KeyError):
            loader.get("nonexistent_key")


class TestPromptLoaderLanguages:
    def test_list_available_languages(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)
        _write_yaml(prompts_dir / "ru.yaml", SAMPLE_RU)
        _write_yaml(prompts_dir / "es.yaml", {})

        loader = PromptLoader(prompts_dir=prompts_dir)
        langs = loader.list_languages()
        assert "en" in langs
        assert "ru" in langs
        assert "es" in langs

    def test_set_language(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)
        _write_yaml(prompts_dir / "ru.yaml", SAMPLE_RU)

        loader = PromptLoader(prompts_dir=prompts_dir)
        loader.set_language("ru")
        assert loader.language == "ru"
        result = loader.get("spec_agent")
        assert (
            "\u0441\u0442\u0430\u0440\u0448\u0438\u0439 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a"
            in result
        )


class TestPromptKeys:
    def test_required_keys_present(self, tmp_path):
        """Verify all required prompt keys are in en.yaml."""
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)

        loader = PromptLoader(prompts_dir=prompts_dir)
        required = ["spec_agent", "orchestrator", "classifier", "extractor"]
        for key in required:
            result = loader.get(key)
            assert result, f"Key '{key}' should not be empty"


class TestRealPromptFiles:
    """Verify the bundled prompt YAML files are valid."""

    REQUIRED_KEYS = [
        "spec_agent",
        "orchestrator",
        "orchestrator_eval",
        "classifier",
        "classifier_batch",
        "extractor",
        "deprecation",
        "helper_spawn",
        "colleague_response",
        "answer_inject",
    ]

    def test_all_real_languages_load(self):
        """All 5 language files load without errors."""
        loader = PromptLoader()  # uses prompts/ in project root
        langs = loader.list_languages()
        assert "en" in langs
        assert "ru" in langs
        assert "es" in langs
        assert "fr" in langs
        assert "de" in langs

    def test_all_keys_present_in_all_languages(self):
        """Every key exists in every language file."""
        loader = PromptLoader()
        for lang in ["en", "ru", "es", "fr", "de"]:
            loader.set_language(lang)
            for key in self.REQUIRED_KEYS:
                result = loader.get(key)
                assert result, f"{lang}: key '{key}' is empty"
                assert len(result) > 20, (
                    f"{lang}: key '{key}' too short ({len(result)} chars)"
                )

    def test_format_variables_consistent(self):
        """All languages have the same format variables."""
        import re

        loader = PromptLoader()
        en_vars: dict[str, set[str]] = {}
        for key in self.REQUIRED_KEYS:
            template = loader.get(key)
            en_vars[key] = set(re.findall(r"\{(\w+)\}", template))

        for lang in ["ru", "es", "fr", "de"]:
            loader.set_language(lang)
            for key in self.REQUIRED_KEYS:
                template = loader.get(key)
                lang_vars = set(re.findall(r"\{(\w+)\}", template))
                assert en_vars[key] == lang_vars, (
                    f"{lang}/{key}: format vars differ. "
                    f"EN: {en_vars[key]}, {lang.upper()}: {lang_vars}"
                )


class TestMCPPromptDefinitions:
    """DSC-015: MCP prompt definitions are served without touching storage."""

    def test_list_keys(self, tmp_path):
        prompts_dir = tmp_path / "prompts"
        _write_yaml(prompts_dir / "en.yaml", SAMPLE_EN)
        loader = PromptLoader(prompts_dir=prompts_dir)
        assert set(loader.list_keys()) == set(SAMPLE_EN)

    def test_prompts_list_with_empty_project(self, tmp_path):
        import shutil

        from src.config._data_path import data_path
        from src.mcp.server import MCPHandler

        # Initialized project with no elements — storage is empty.
        shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
        handler = MCPHandler(project_path=tmp_path, writable=False)
        caps = handler.handle_request("initialize", {})["capabilities"]
        assert "prompts" in caps

        result = handler.handle_request("prompts/list", {})
        assert not result.get("isError"), result
        by_name = {p["name"]: p for p in result["prompts"]}
        assert "spec_agent" in by_name
        assert {a["name"] for a in by_name["spec_agent"]["arguments"]}

    def test_prompts_get_without_project(self):
        from src.mcp.server import MCPHandler

        handler = MCPHandler(writable=False)
        result = handler.handle_request("prompts/get", {"name": "classifier"})
        assert not result.get("isError"), result
        assert result["messages"][0]["content"]["text"]

        missing = handler.handle_request("prompts/get", {"name": "nope"})
        assert missing.get("isError") is True
