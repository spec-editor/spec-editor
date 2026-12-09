//! Declared code references. These are evidence locations, not a repository scan.
use crate::ElementDetail;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use ts_rs::TS;

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum CodeAvailability {
    Present,
    Missing,
    #[default]
    Unverified,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CodeLocation {
    pub path: String,
    pub start_line: Option<u32>,
    pub end_line: Option<u32>,
    pub origin: String,
    pub inferred: bool,
    pub availability: CodeAvailability,
}

fn reference(raw: &str, origin: &str, root: &str) -> Option<CodeLocation> {
    let mut text = raw.trim();
    let inferred = text.to_ascii_lowercase().ends_with("(inferred)");
    if inferred {
        text = text[..text.len() - "(inferred)".len()].trim();
    }
    text = text.trim_matches('`');
    let mut path = text;
    let mut start_line = None;
    let mut end_line = None;
    if let Some((prefix, suffix)) = text.rsplit_once(':') {
        let (start, end) = suffix
            .split_once('-')
            .map_or((suffix, None), |(a, b)| (a, Some(b)));
        if let Ok(line) = start.parse::<u32>()
            && line > 0
            && end.is_none_or(|value| value.parse::<u32>().is_ok_and(|last| last >= line))
        {
            path = prefix;
            start_line = Some(line);
            end_line = end.and_then(|value| value.parse().ok());
        }
    }
    let normalized = path.replace('\\', "/");
    let root = root.replace('\\', "/");
    let relative = if root.is_empty() {
        normalized.as_str()
    } else {
        normalized
            .strip_prefix(&format!("{}/", root.trim_end_matches('/')))
            .unwrap_or(&normalized)
    };
    if relative.starts_with('/')
        || relative.contains(':')
        || relative.split('/').any(|part| part == "..")
    {
        return None;
    }
    let path = relative
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect::<Vec<_>>()
        .join("/");
    if path.is_empty() || path.ends_with('/') {
        return None;
    }
    Some(CodeLocation {
        path,
        start_line,
        end_line,
        origin: origin.into(),
        inferred,
        availability: CodeAvailability::Unverified,
    })
}

fn structured(value: &Value, origin: &str, root: &str, locations: &mut Vec<CodeLocation>) {
    match value {
        Value::String(raw) => {
            if let Some(location) = reference(raw, origin, root) {
                locations.push(location);
            }
        }
        Value::Array(items) => {
            for (i, item) in items.iter().enumerate() {
                structured(item, &format!("{origin}/{i}"), root, locations);
            }
        }
        Value::Object(object) => {
            let path = ["file_path", "source_file", "code_path", "file", "path"]
                .iter()
                .find_map(|key| object.get(*key).and_then(Value::as_str));
            if let Some(raw) = path
                && let Some(mut location) = reference(raw, origin, root)
            {
                let number = |keys: &[&str]| {
                    keys.iter().find_map(|key| {
                        object
                            .get(*key)
                            .and_then(Value::as_u64)
                            .and_then(|n| u32::try_from(n).ok())
                            .filter(|n| *n > 0)
                    })
                };
                location.start_line =
                    number(&["start_line", "line_start", "line"]).or(location.start_line);
                location.end_line = number(&["end_line", "line_end"]).or(location.end_line);
                location.inferred |= object.get("inferred").and_then(Value::as_bool) == Some(true);
                locations.push(location);
            }
        }
        _ => {}
    }
}

pub fn declared_code_locations(detail: &ElementDetail, root: &str) -> Vec<CodeLocation> {
    let mut locations = vec![];
    // A host's checkout/build paths are deployment data, not code bindings.
    if detail.element.aspect != "implementation"
        || ["host", "deployment"].contains(&detail.element.element_type.as_str())
    {
        return locations;
    }
    for key in [
        "file_path",
        "source_file",
        "code_path",
        "file",
        "files",
        "code_locations",
    ] {
        if let Some(value) = detail.frontmatter.get(key) {
            structured(value, &format!("frontmatter/{key}"), root, &mut locations);
        }
    }
    structured(&detail.provenance, "provenance", root, &mut locations);
    for (line, text) in detail.content.lines().enumerate() {
        if let Some(raw) = text.trim().strip_prefix("Provenance:") {
            for part in raw.split(',') {
                if let Some(location) = reference(part, &format!("content/line/{}", line + 1), root)
                {
                    locations.push(location);
                }
            }
        }
    }
    locations.sort_by(|a, b| {
        (&a.path, a.start_line, a.end_line, a.inferred).cmp(&(
            &b.path,
            b.start_line,
            b.end_line,
            b.inferred,
        ))
    });
    locations.dedup_by(|a, b| {
        a.path == b.path
            && a.start_line == b.start_line
            && a.end_line == b.end_line
            && a.inferred == b.inferred
    });
    locations
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_ranges_and_inferred_evidence_and_rejects_nonproject_paths() {
        let root = "/project";
        let a = reference("`./src/main.py:20-45`", "body", root).unwrap();
        assert_eq!(
            (a.path.as_str(), a.start_line, a.end_line),
            ("src/main.py", Some(20), Some(45))
        );
        let b = reference("tests/test_main.py (inferred)", "body", root).unwrap();
        assert!(b.inferred);
        assert_eq!(b.start_line, None);
        let c = reference("/project/packages/app/index.ts:9", "attribute", root).unwrap();
        assert_eq!(c.path, "packages/app/index.ts");
        assert!(reference("../another/project/file.py", "body", root).is_none());
        assert!(reference("https://example.org/file.py", "body", root).is_none());
        assert!(reference("/another/project/file.py", "body", root).is_none());
        assert!(reference("/another/project/file.py", "body", "").is_none());
    }
}
