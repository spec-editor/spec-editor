""""""

import yaml
from click.testing import CliRunner

from src.methodology.content_language import (
    check_content_language,
    resolve_content_language,
)
from src.tracing import implements_module, verifies

implements_module("MOD-005.check_content_language")


def test_default_is_english(monkeypatch):
    monkeypatch.delenv("SPEC_EDITOR__CONTENT_LANGUAGE", raising=False)
    assert resolve_content_language() == "en"


def test_setting_overrides_default(monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR__CONTENT_LANGUAGE", "RU")
    assert resolve_content_language() == "ru"


def test_cyrillic_title_warns_under_default():
    (w,) = check_content_language(
        "COM-1",
        "\u041f\u0440\u043e\u043c\u043f\u0442 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a\u0430",
        language="en",
    )
    assert w.severity == "warning" and w.element_id == "COM-1"


def test_matching_language_is_silent():
    assert check_content_language("COM-1", "Analyst prompt", language="en") == []
    assert (
        check_content_language(
            "COM-1", "\u041f\u0440\u043e\u043c\u043f\u0442", language="ru"
        )
        == []
    )


def test_latin_title_warns_under_russian():
    assert check_content_language("COM-1", "Analyst prompt", language="ru")


@verifies("COM-859")
def test_init_proposes_project_text_language(tmp_path, monkeypatch):
    import src.cli.commands_init as commands_init

    monkeypatch.delenv("SPEC_EDITOR__CONTENT_LANGUAGE", raising=False)
    monkeypatch.delenv("SPEC_EDITOR__PROJECT_PATH", raising=False)
    monkeypatch.setattr(commands_init, "locale_language", lambda: "en")
    monkeypatch.setattr(commands_init, "_init_git_repo", lambda path: None)

    ru_readme = (
        "# \u041f\u0430\u043d\u0435\u043b\u044c \u0443\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u0438\u044f\n"
        "\u0412\u0438\u0434\u0436\u0435\u0442\u044b \u043c\u043e\u043d\u0438\u0442\u043e\u0440\u0438\u043d\u0433\u0430 "
        "\u0438 \u043e\u0442\u0447\u0451\u0442\u043d\u043e\u0441\u0442\u0438.\n"
    )

    # Non-interactive init detects Russian from project texts even under en locale.
    non_int_dir = tmp_path / "non_interactive"
    non_int_dir.mkdir()
    (non_int_dir / "README.md").write_text(ru_readme, encoding="utf-8")

    res = CliRunner().invoke(
        commands_init.init,
        ["--path", str(non_int_dir), "--non-interactive"],
    )
    assert res.exit_code == 0, res.output
    local = yaml.safe_load((non_int_dir / "local.yaml").read_text(encoding="utf-8"))
    assert local["content_language"] == "ru"
    assert resolve_content_language(project_path=non_int_dir) == "ru"

    # Interactive init proposes ru as the default for the Language prompt.
    int_dir = tmp_path / "interactive"
    int_dir.mkdir()
    (int_dir / "README.md").write_text(ru_readme, encoding="utf-8")

    proposed_defaults: dict[str, object] = {}
    orig_prompt = commands_init.click.prompt

    def _capture_prompt(text, *args, **kwargs):
        if "Language" in str(text):
            proposed_defaults["Language"] = kwargs.get("default")
            return kwargs.get("default")
        if "default" in kwargs:
            return kwargs["default"]
        return orig_prompt(text, *args, **kwargs)

    monkeypatch.setattr(commands_init.click, "prompt", _capture_prompt)
    monkeypatch.setattr(
        commands_init.click, "confirm", lambda *a, **kw: kw.get("default", True)
    )
    monkeypatch.setattr(
        "src.cli.commands_config.configure_hosts_interactive", lambda *a, **kw: None
    )

    res_int = CliRunner().invoke(
        commands_init.init, ["--path", str(int_dir)], input="\n"
    )
    assert res_int.exit_code == 0, res_int.output
    assert proposed_defaults.get("Language") == "ru"
    local_int = yaml.safe_load((int_dir / "local.yaml").read_text(encoding="utf-8"))
    assert local_int["content_language"] == "ru"
    assert resolve_content_language(project_path=int_dir) == "ru"
