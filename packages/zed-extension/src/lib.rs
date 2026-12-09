// Spec Editor — ZED Extension
//
// Provides slash commands that integrate with the spec-editor MCP server.
// The MCP server is configured as a context_server in ZED settings.
//
// Architecture: ZED WASM extensions can't make HTTP requests directly.
// Instead, MCP tools are accessed through ZED's built-in MCP client
// when the user configures a context_server. This extension provides
// slash commands that guide the user and surface spec content.

use zed_extension_api as zed;

struct SpecEditorExtension;

impl zed::Extension for SpecEditorExtension {
    fn new() -> Self {
        SpecEditorExtension
    }

    // ── Slash commands ──────────────────────────────────────────

    fn run_slash_command(
        &self,
        command: zed::SlashCommand,
        args: Vec<String>,
        worktree: Option<&zed::Worktree>,
    ) -> Result<zed::SlashCommandOutput, String> {
        match command.name.as_str() {
            "spec" => run_spec_command(&args, worktree),
            "spec-diagram" | "spec-validate" | "spec-search" | "spec-context" => {
                Err(server_not_running(&command.name))
            }
            _ => Err(format!("Unknown slash command: {}", command.name)),
        }
    }

    fn complete_slash_command_argument(
        &self,
        command: zed::SlashCommand,
        _args: Vec<String>,
    ) -> Result<Vec<zed::SlashCommandArgumentCompletion>, String> {
        match command.name.as_str() {
            "spec" => Ok(vec![
                zed::SlashCommandArgumentCompletion {
                    label: "status".into(),
                    new_text: "status".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "elements".into(),
                    new_text: "elements".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "methodology".into(),
                    new_text: "methodology".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "validate".into(),
                    new_text: "validate".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "metrics".into(),
                    new_text: "metrics".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "sources".into(),
                    new_text: "sources".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "search".into(),
                    new_text: "search".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "element <ID>".into(),
                    new_text: "element ".into(),
                    run_command: false,
                },
            ]),
            "spec-diagram" => Ok(vec![
                zed::SlashCommandArgumentCompletion {
                    label: "modules".into(),
                    new_text: "modules".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "user_scenarios".into(),
                    new_text: "user_scenarios".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "data_entities".into(),
                    new_text: "data_entities".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "ui_states".into(),
                    new_text: "ui_states".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "implementation".into(),
                    new_text: "implementation".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "metrics".into(),
                    new_text: "metrics".into(),
                    run_command: false,
                },
            ]),
            "spec-search" => Ok(vec![
                zed::SlashCommandArgumentCompletion {
                    label: "element:".into(),
                    new_text: "element:".into(),
                    run_command: false,
                },
                zed::SlashCommandArgumentCompletion {
                    label: "code:".into(),
                    new_text: "code:".into(),
                    run_command: false,
                },
            ]),
            "spec-context" => Ok(vec![]),
            _ => Ok(vec![]),
        }
    }
}

// ── Command implementations ──────────────────────────────────────

fn run_spec_command(
    args: &[String],
    worktree: Option<&zed::Worktree>,
) -> Result<zed::SlashCommandOutput, String> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("status");
    let project = detect_project(worktree);

    let text = match sub {
        "status" => {
            format!(
                "📋 **Spec Editor — Project Status**\n\n\
                 Project: {project}\n\n\
                 **Run these MCP tools to explore:**\n\
                 ```\n\
                 list_all_elements → all elements with count per aspect\n\
                 get_methodology → project methodology + aspects\n\
                 run_metrics → coverage, orphans, connectivity\n\
                 run_validate → spec validation errors/warnings\n\
                 ```\n\n\
                 **Quick commands:**\n\
                 - `/spec elements` — browse all elements\n\
                 - `/spec methodology` — view methodology\n\
                 - `/spec validate` — run validation + show results\n\
                 - `/spec metrics` — show metrics\n\
                 - `/spec sources` — list source documents\n\
                 - `/spec search <query>` — search elements\n\
                 - `/spec element MOD-001` — read specific element"
            )
        }
        "elements" => {
            format!(
                "📋 **Specification Elements**\n\n\
                 Project: {project}\n\n\
                 **Run these MCP tools in order:**\n\
                 1. `list_all_elements` → get all elements grouped by aspect\n\
                 2. `read_element(element_id: \"<ID>\")` → full element with relationships\n\
                 3. `find_related(element_id: \"<ID>\")` → related elements\n\n\
                 **Or browse by aspect:**\n\
                 `list_aspect(aspect: \"<name>\")` → elements in one aspect\n\n\
                 Aspects: sources, modules, user_scenarios, ui_states,\n\
                 data_entities, nfr, implementation, metrics"
            )
        }
        "methodology" => {
            format!(
                "🏗️ **Methodology**\n\n\
                 Project: {project}\n\n\
                 **Run:** `get_methodology` → returns:\n\
                 - Aspect definitions and element types\n\
                 - Relationship types between elements\n\
                 - Validation rules\n\
                 - Built-in methodologies: waterfall, agile, api_first\n\n\
                 **To change methodology:** use `select_methodology` MCP tool."
            )
        }
        "validate" => {
            format!(
                "✅ **Validation**\n\n\
                 Project: {project}\n\n\
                 **Run these MCP tools:**\n\
                 1. `run_validate` → returns errors + warnings array\n\
                 - YAML frontmatter syntax errors\n\
                 - Broken cross-references (parent, children, relationships)\n\
                 - Status inconsistencies\n\
                 - Missing required fields\n\n\
                 2. `run_metrics` → returns:\n\
                 - total_elements, coverage_ratio\n\
                 - orphan_elements, cross_aspect_relationships\n\
                 - element count per aspect\n\n\
                 Show the results in a structured format."
            )
        }
        "metrics" => {
            format!(
                "📊 **Metrics**\n\n\
                 Project: {project}\n\n\
                 **Run:** `run_metrics` → returns JSON:\n\
                 ```json\n\
                 {{\n\
                   \"total_elements\": N,\n\
                   \"coverage_ratio\": 0.0-1.0,\n\
                   \"orphan_elements\": N,\n\
                   \"cross_aspect_relationships\": N,\n\
                   \"aspects\": {{\"modules\": N, ...}}\n\
                 }}\n\
                 ```\n\n\
                 Display coverage %, orphans, and per-aspect breakdown."
            )
        }
        "sources" => {
            format!(
                "📄 **Source Documents**\n\n\
                 Project: {project}\n\n\
                 **Run:** `list_aspect(aspect: \"sources\")` → all source elements\n\
                 Then `read_element(element_id: \"SRC-...\")` for full content.\n\n\
                 Source elements are linked to spec elements via `derived_from`.\n\
                 Use `find_related` to see what was derived from a source."
            )
        }
        "search" => {
            let query = if args.len() > 1 { &args[1..].join(" ") } else { "" };
            if query.is_empty() {
                format!(
                    "🔍 **Search**\n\n\
                     Project: {project}\n\n\
                     **Run:** `search_elements(query: \"<term>\")`\n\
                     Full-text search across all element titles and content.\n\n\
                     **Also:** `search_code(query: \"<term>\")` for codebase grep.\n\n\
                     Provide a search term: `/spec search <query>`"
                )
            } else {
                format!(
                    "🔍 **Search: \"{query}\"**\n\n\
                     Project: {project}\n\n\
                     **Run this MCP tool:**\n\
                     `search_elements(query: \"{query}\")`\n\n\
                     After finding results, use `read_element(element_id: \"<ID>\")`\n\
                     to inspect details and `find_related` to explore connections."
                )
            }
        }
        element_id if element_id.contains('-') && element_id.chars().next().map_or(false, |c| c.is_uppercase()) => {
            format!(
                "🔍 **Element: {element_id}**\n\n\
                 Project: {project}\n\n\
                 **Run this MCP tool:**\n\
                 `read_element(element_id: \"{element_id}\")`\n\
                 → Returns: id, aspect, element_type, title, status, content,\n\
                 parent, children, relationships, derived_from, tags\n\n\
                 **Then explore connections:**\n\
                 `find_related(element_id: \"{element_id}\")`\n\
                 → All elements directly connected via relationships"
            )
        }
        _ => format!(
            "📋 **Spec Editor**\n\n\
             Project: {project}\n\n\
             Available subcommands:\n\
             - `/spec status` — project overview\n\
             - `/spec elements` — browse all elements\n\
             - `/spec methodology` — view methodology\n\
             - `/spec validate` — run validation\n\
             - `/spec metrics` — connectivity metrics\n\
             - `/spec sources` — source documents\n\
             - `/spec search <query>` — search elements\n\
             - `/spec <element-id>` — read specific element (e.g. `/spec MOD-001`)"
        ),
    };

    Ok(zed::SlashCommandOutput {
        text,
        sections: vec![],
    })
}

// ── Helpers ─────────────────────────────────────────────────────

/// Commands that need the MCP server: a WASM extension cannot reach it,
/// so they report that the server is not running.
/// @implements COM-611
/// @implements COM-612
/// @implements COM-622
fn server_not_running(command: &str) -> String {
    format!("/{command} needs the spec-editor server, which is not running. Start it and configure it as a context_server.")
}

fn detect_project(worktree: Option<&zed::Worktree>) -> String {
    if let Some(wt) = worktree {
        let root = wt.root_path();
        format!("{root} (current worktree)")
    } else {
        "Not in a worktree — use `switch_project` to select".into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// @implements COM-611
    /// @implements COM-612
    /// @implements COM-622
    /// @implements COM-1251
    #[test]
    fn static_commands() {
        let manifest = include_str!("../extension.toml");
        assert!(manifest.contains("repository = \"https://github.com/spec-editor/spec-editor\""));
        let declared: Vec<&str> = manifest
            .lines()
            .filter_map(|l| l.strip_prefix("[slash_commands."))
            .filter_map(|l| l.strip_suffix(']'))
            .collect();
        assert_eq!(
            declared,
            ["spec", "spec-diagram", "spec-validate", "spec-search", "spec-context"]
        );
        for c in &declared[1..] {
            assert!(server_not_running(c).contains("not running"), "{c}");
        }
        // CLI names removed without aliases (COM-599) must not appear.
        let source = include_str!("lib.rs");
        let removed = ["spec-editor analyze", "spec-editor drain", "spec-editor pause", "spec-editor resume"];
        let own_code = source.split("#[cfg(test)]").next().unwrap();
        for name in removed {
            assert!(!manifest.contains(name) && !own_code.contains(name), "{name}");
        }
    }
}

// ── Register extension ───────────────────────────────────────────

zed::register_extension!(SpecEditorExtension);
