"""Unit tests for the deterministic UI checks."""

from datetime import UTC, datetime, timedelta

from src.tracing import implements_module
from src.ui.checks import (
    DEFAULT_LOADING_SOURCE,
    LOADING_STATE_DATA,
    LOADING_STATE_EMPTY,
    LOADING_STATE_LOADING,
    LOADING_STATE_TIMEOUT_ERROR,
    RETRY_MARKER,
    STAND_URL_ATTRIBUTE,
    VERDICT_EXTERNAL,
    VERDICT_SELF,
    VERDICT_UNKNOWN,
    VIOLATION_COMPARABLE_CONTROLS,
    VIOLATION_MIXED_SCREEN,
    label_language,
    loading_state_contract,
    stand_url_self_reference,
    timeout_error_payload,
    ui_language_consistency,
)

implements_module("REQ-054", "REQ-055", "CON-020")


APP_URL = "http://127.0.0.1:3080/?view=workspace&tab=stand"
SPEC_EDITOR_MARKUP = '<html><body><div data-spec-id="WID-065"></div></body></html>'


# =============================================================================
# (a) stand_url_self_reference — REQ-054
# =============================================================================


class TestStandUrlSelfReference:
    def test_same_origin_and_route_is_self(self):
        verdict = stand_url_self_reference("http://127.0.0.1:3080/", APP_URL)
        assert verdict.verdict == VERDICT_SELF
        assert verdict.attribute == STAND_URL_ATTRIBUTE
        assert not verdict.embeddable
        assert "127.0.0.1:3080" in verdict.reason
        assert STAND_URL_ATTRIBUTE in verdict.reason

    def test_self_reference_ignores_query_and_trailing_slash(self):
        verdict = stand_url_self_reference(
            "http://127.0.0.1:3080?view=agents", "http://127.0.0.1:3080/"
        )
        assert verdict.verdict == VERDICT_SELF

    def test_default_port_is_normalized(self):
        verdict = stand_url_self_reference(
            "http://localhost:80/app", "http://localhost/app"
        )
        assert verdict.verdict == VERDICT_SELF

    def test_nested_route_under_the_app_route_is_self(self):
        verdict = stand_url_self_reference(
            "http://127.0.0.1:3080/app/workspace", "http://127.0.0.1:3080/app"
        )
        assert verdict.verdict == VERDICT_SELF

    def test_relative_address_resolves_against_the_app(self):
        verdict = stand_url_self_reference("/", APP_URL)
        assert verdict.verdict == VERDICT_SELF
        assert verdict.checked_url == "http://127.0.0.1:3080/"

    def test_other_origin_is_external(self):
        verdict = stand_url_self_reference("https://stand.example.com/", APP_URL)
        assert verdict.verdict == VERDICT_EXTERNAL
        assert verdict.embeddable

    def test_same_origin_other_route_stays_embeddable(self):
        verdict = stand_url_self_reference("http://127.0.0.1:3080/stand/", APP_URL)
        assert verdict.verdict == VERDICT_EXTERNAL

    def test_fetched_document_is_the_app_even_on_another_origin(self):
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, SPEC_EDITOR_MARKUP
        )
        assert verdict.verdict == VERDICT_SELF
        assert verdict.depth == 0
        assert not verdict.embeddable
        assert STAND_URL_ATTRIBUTE in verdict.reason

    def test_innocent_document_stays_external(self):
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, "<html><h1>Product stand</h1></html>"
        )
        assert verdict.verdict == VERDICT_EXTERNAL

    def test_recursive_embedding_one_level_deep(self):
        document = {
            "url": "https://stand.example.com/",
            "markup": "<html><iframe></iframe></html>",
            "frames": [{"url": "http://127.0.0.1:3080/", "title": "Spec Editor"}],
        }
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, document
        )
        assert verdict.verdict == VERDICT_SELF
        assert verdict.depth == 1
        assert "1-\u043c \u0443\u0440\u043e\u0432\u043d\u0435" in verdict.reason

    def test_recursive_embedding_three_levels_deep(self):
        document = {
            "url": "https://stand.example.com/",
            "frames": [
                {
                    "url": "https://proxy.example.com/",
                    "frames": [
                        {
                            "url": "https://relay.example.com/",
                            "frames": [{"markup": SPEC_EDITOR_MARKUP}],
                        }
                    ],
                }
            ],
        }
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, document
        )
        assert verdict.verdict == VERDICT_SELF
        assert verdict.depth == 3

    def test_explicit_is_spec_editor_flag(self):
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, {"is_spec_editor": True}
        )
        assert verdict.verdict == VERDICT_SELF

    def test_deeply_nested_innocent_document_is_external(self):
        document = {"frames": [{"frames": [{"markup": "<html>ok</html>"}]}]}
        verdict = stand_url_self_reference(
            "https://stand.example.com/", APP_URL, document
        )
        assert verdict.verdict == VERDICT_EXTERNAL

    def test_empty_env_url_is_unknown(self):
        verdict = stand_url_self_reference("   ", APP_URL)
        assert verdict.verdict == VERDICT_UNKNOWN
        assert not verdict.embeddable
        assert verdict.attribute == STAND_URL_ATTRIBUTE

    def test_missing_env_url_with_app_document_is_self(self):
        verdict = stand_url_self_reference(None, APP_URL, SPEC_EDITOR_MARKUP)
        assert verdict.verdict == VERDICT_SELF

    def test_non_string_env_url_is_unknown(self):
        verdict = stand_url_self_reference(42, APP_URL)
        assert verdict.verdict == VERDICT_UNKNOWN

    def test_non_http_scheme_is_unknown(self):
        verdict = stand_url_self_reference("about:blank", APP_URL)
        assert verdict.verdict == VERDICT_UNKNOWN
        assert not verdict.embeddable

    def test_relative_url_without_app_url_is_unknown(self):
        verdict = stand_url_self_reference("/stand", None)
        assert verdict.verdict == VERDICT_UNKNOWN

    def test_unknown_app_url_leaves_absolute_env_url_external(self):
        verdict = stand_url_self_reference("https://stand.example.com/", None)
        assert verdict.verdict == VERDICT_EXTERNAL

    def test_unknown_document_value_is_ignored(self):
        verdict = stand_url_self_reference("https://stand.example.com/", APP_URL, 12345)
        assert verdict.verdict == VERDICT_EXTERNAL

    def test_payload_carries_the_attribute_to_fix(self):
        payload = stand_url_self_reference("http://127.0.0.1:3080/", APP_URL).payload()
        assert payload["verdict"] == VERDICT_SELF
        assert payload["attribute"] == STAND_URL_ATTRIBUTE
        assert payload["embeddable"] is False
        assert payload["checked_url"] == "http://127.0.0.1:3080/"

    def test_is_deterministic(self):
        first = stand_url_self_reference("http://127.0.0.1:3080/", APP_URL)
        second = stand_url_self_reference("http://127.0.0.1:3080/", APP_URL)
        assert first == second


# =============================================================================
# (b) ui_language_consistency — REQ-055
# =============================================================================


class TestLabelLanguage:
    def test_russian(self):
        assert (
            label_language(
                "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432"
            )
            == "ru"
        )

    def test_english(self):
        assert label_language("Show obsolete") == "en"

    def test_mixed_inside_one_label(self):
        assert (
            label_language("\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c obsolete")
            == "mixed"
        )

    def test_acronyms_do_not_make_a_russian_label_mixed(self):
        assert (
            label_language(
                "\u041e\u0442\u043a\u0440\u044b\u0442\u044c URL \u0441\u0442\u0435\u043d\u0434\u0430"
            )
            == "ru"
        )

    def test_identifiers_are_ignored(self):
        assert (
            label_language(
                "\u0422\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u0435 REQ-054"
            )
            == "ru"
        )

    def test_digits_only_is_unknown(self):
        assert label_language("2026") == "unknown"

    def test_non_string_is_unknown(self):
        assert label_language(None) == "unknown"


class TestUiLanguageConsistency:
    def test_single_language_screen_has_no_violations(self):
        assert (
            ui_language_consistency(
                {
                    "Inbox": [
                        "\u0412\u043e\u043f\u0440\u043e\u0441\u044b",
                        "\u041e\u0442\u0432\u0435\u0442\u0438\u0442\u044c",
                        "\u0410\u0440\u0445\u0438\u0432",
                    ]
                }
            )
            == []
        )

    def test_mixed_languages_on_one_screen(self):
        violations = ui_language_consistency(
            {
                "Workspace": [
                    "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                    "Show obsolete",
                ]
            }
        )
        assert len(violations) == 1
        assert violations[0].kind == VIOLATION_MIXED_SCREEN
        assert violations[0].screens == ("Workspace",)
        assert violations[0].languages == ("en", "ru")

    def test_one_label_mixing_languages_is_a_screen_violation(self):
        violations = ui_language_consistency(
            {"Agents": ["\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c obsolete"]}
        )
        assert [v.kind for v in violations] == [VIOLATION_MIXED_SCREEN]

    def test_comparable_controls_in_different_languages_across_screens(self):
        violations = ui_language_consistency(
            {
                "Inbox": [
                    {
                        "control": "archive",
                        "label": "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                    }
                ],
                "Workspace": [{"control": "archive", "label": "Show archive"}],
            }
        )
        kinds = [v.kind for v in violations]
        assert VIOLATION_COMPARABLE_CONTROLS in kinds
        comparable = next(
            v for v in violations if v.kind == VIOLATION_COMPARABLE_CONTROLS
        )
        assert comparable.meaning == "archive"
        assert comparable.screens == ("Inbox", "Workspace")
        assert comparable.languages == ("en", "ru")

    def test_explicit_meaning_wins_over_control_id(self):
        violations = ui_language_consistency(
            {
                "Inbox": [
                    {
                        "control": "btn-1",
                        "meaning": "Archive",
                        "label": "\u0410\u0440\u0445\u0438\u0432",
                    }
                ],
                "Agents": [
                    {"control": "btn-2", "meaning": "archive", "label": "Archive"}
                ],
            }
        )
        comparable = next(
            v for v in violations if v.kind == VIOLATION_COMPARABLE_CONTROLS
        )
        assert comparable.meaning == "archive"

    def test_control_to_label_mapping_is_accepted(self):
        violations = ui_language_consistency(
            {
                "Inbox": {
                    "archive": "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432"
                },
                "Workspace": {"archive": "Show archive"},
            }
        )
        assert any(v.kind == VIOLATION_COMPARABLE_CONTROLS for v in violations)

    def test_unknown_language_labels_are_ignored(self):
        assert (
            ui_language_consistency(
                {"Trace": ["\u041e\u0442\u0447\u0451\u0442", "—", "2026", "42"]}
            )
            == []
        )

    def test_unknown_input_shapes_are_ignored(self):
        assert ui_language_consistency(None) == []
        assert ui_language_consistency("Inbox") == []
        assert ui_language_consistency({"Inbox": 5}) == []
        assert ui_language_consistency({"Inbox": [None, 7, {"control": "x"}]}) == []

    def test_empty_input_has_no_violations(self):
        assert ui_language_consistency({}) == []

    def test_result_is_sorted_and_deterministic(self):
        labels = {
            "Workspace": [
                "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                "Show obsolete",
            ],
            "Inbox": [{"control": "archive", "label": "Archive"}],
            "Agents": [
                {"control": "archive", "label": "\u0410\u0440\u0445\u0438\u0432"}
            ],
        }
        first = ui_language_consistency(labels)
        second = ui_language_consistency(labels)
        assert first == second
        assert [v.kind for v in first] == sorted(v.kind for v in first)

    def test_payload_shape(self):
        violation = ui_language_consistency(
            {"Workspace": ["\u0410\u0440\u0445\u0438\u0432", "Archive"]}
        )[0]
        payload = violation.payload()
        assert payload["kind"] == VIOLATION_MIXED_SCREEN
        assert payload["screens"] == ["Workspace"]
        assert payload["languages"] == ["en", "ru"]
        assert payload["message"]


# =============================================================================
# (c) loading_state_contract — CON-020
# =============================================================================

START = datetime(2026, 9, 26, 12, 0, 0, tzinfo=UTC)


class TestLoadingStateContract:
    def test_pending_inside_the_limit_is_still_loading(self):
        state = loading_state_contract(0.0, 3.0)
        assert state.state == LOADING_STATE_LOADING
        assert not state.is_final
        assert state.elapsed_seconds == 3.0

    def test_pending_past_the_limit_is_a_timeout_error(self):
        state = loading_state_contract(0.0, 10.0)
        assert state.state == LOADING_STATE_TIMEOUT_ERROR
        assert state.is_final
        assert state.retry is True

    def test_timeout_names_the_source_and_carries_the_retry_marker(self):
        state = loading_state_contract(
            0.0,
            30.0,
            source="\u0421\u043f\u0438\u0441\u043e\u043a \u0430\u0433\u0435\u043d\u0442\u043e\u0432",
        )
        payload = state.payload()
        assert payload["state"] == LOADING_STATE_TIMEOUT_ERROR
        assert (
            payload["source"]
            == "\u0421\u043f\u0438\u0441\u043e\u043a \u0430\u0433\u0435\u043d\u0442\u043e\u0432"
        )
        assert payload["retry"] is True
        assert payload["retry_marker"] == RETRY_MARKER
        assert (
            "\u0421\u043f\u0438\u0441\u043e\u043a \u0430\u0433\u0435\u043d\u0442\u043e\u0432"
            in payload["reason"]
        )

    def test_datetime_moments_are_supported(self):
        state = loading_state_contract(START, START + timedelta(seconds=11))
        assert state.state == LOADING_STATE_TIMEOUT_ERROR

    def test_naive_datetime_is_read_as_utc(self):
        state = loading_state_contract(
            START.replace(tzinfo=None),
            START.replace(tzinfo=None) + timedelta(seconds=2),
        )
        assert state.state == LOADING_STATE_LOADING

    def test_custom_limit(self):
        assert loading_state_contract(0.0, 3.0, 2).state == LOADING_STATE_TIMEOUT_ERROR
        assert loading_state_contract(0.0, 3.0, 60).state == LOADING_STATE_LOADING

    def test_zero_limit_times_out_immediately(self):
        assert loading_state_contract(0.0, 0.0, 0).state == LOADING_STATE_TIMEOUT_ERROR

    def test_result_with_rows_is_data(self):
        state = loading_state_contract(0.0, 1.0, result=[{"id": "AGT-1"}])
        assert state.state == LOADING_STATE_DATA
        assert state.retry is False

    def test_empty_result_is_the_empty_state(self):
        for empty in ([], {}, "", None, set()):
            state = loading_state_contract(0.0, 1.0, result=empty)
            assert state.state == LOADING_STATE_EMPTY

    def test_result_past_the_limit_still_wins_over_the_timeout(self):
        state = loading_state_contract(0.0, 99.0, result=[1])
        assert state.state == LOADING_STATE_DATA

    def test_scalar_result_counts_as_data(self):
        assert loading_state_contract(0.0, 1.0, result=0).state == LOADING_STATE_DATA

    def test_unknown_moments_fail_closed_to_a_timeout(self):
        for started, now in ((None, 5.0), (0.0, None), (START, 5.0), ("now", "later")):
            state = loading_state_contract(started, now)
            assert state.state == LOADING_STATE_TIMEOUT_ERROR
            assert state.retry is True
            assert state.elapsed_seconds is None

    def test_unknown_limit_fails_closed_to_a_timeout(self):
        state = loading_state_contract(0.0, 1.0, "soon")
        assert state.state == LOADING_STATE_TIMEOUT_ERROR

    def test_none_limit_falls_back_to_the_default(self):
        assert loading_state_contract(0.0, 9.0, None).state == LOADING_STATE_LOADING
        assert (
            loading_state_contract(0.0, 11.0, None).state == LOADING_STATE_TIMEOUT_ERROR
        )

    def test_clock_going_backwards_is_clamped(self):
        state = loading_state_contract(10.0, 0.0)
        assert state.state == LOADING_STATE_LOADING
        assert state.elapsed_seconds == 0.0

    def test_missing_source_name_has_a_default(self):
        assert loading_state_contract(0.0, 99.0).source == DEFAULT_LOADING_SOURCE

    def test_exported_timeout_payload(self):
        payload = timeout_error_payload(
            "\u0414\u0435\u0440\u0435\u0432\u043e \u0430\u0433\u0435\u043d\u0442\u043e\u0432",
            elapsed_seconds=12.0,
        )
        assert payload == {
            "state": LOADING_STATE_TIMEOUT_ERROR,
            "source": "\u0414\u0435\u0440\u0435\u0432\u043e \u0430\u0433\u0435\u043d\u0442\u043e\u0432",
            "reason": "\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a «\u0414\u0435\u0440\u0435\u0432\u043e \u0430\u0433\u0435\u043d\u0442\u043e\u0432» \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b \u0432\u043e\u0432\u0440\u0435\u043c\u044f.",
            "elapsed_seconds": 12.0,
            "retry": True,
            "retry_marker": RETRY_MARKER,
        }

    def test_non_timeout_payload_has_no_retry_marker(self):
        payload = loading_state_contract(0.0, 1.0, result=[1]).payload()
        assert "retry" not in payload
        assert "retry_marker" not in payload

    def test_is_deterministic(self):
        assert loading_state_contract(0.0, 11.0) == loading_state_contract(0.0, 11.0)
