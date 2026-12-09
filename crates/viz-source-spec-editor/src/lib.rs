//! Reads Spec Editor's methodology-aware Markdown format without writing to it.
//! Classification and additive kernel composition mirror the source project's
//! parser/composition rules. Full frontmatter remains available for inspection.
pub mod python_yaml;

use rayon::prelude::*;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::{Instant, UNIX_EPOCH},
};
use viz_core::{KnowledgeSource, Project, contracts::*};
use walkdir::WalkDir;

pub struct MarkdownSource {
    pub root: PathBuf,
}

/// File existence is source-side evidence, independent of a UML interpretation.
/// It checks paths at startup, not symbols, line ranges, or implementation coverage.
pub fn annotate_code_file_presence(root: &Path, uml: &mut viz_core::uml::UmlDocument) {
    use viz_core::code_locations::CodeAvailability;
    let mut states = BTreeMap::new();
    for location in uml.elements.iter_mut().flat_map(|e| &mut e.code_locations) {
        let state = states.entry(location.path.clone()).or_insert_with(|| {
            match fs::metadata(root.join(&location.path)) {
                Ok(metadata) if metadata.is_file() => CodeAvailability::Present,
                Ok(_) => CodeAvailability::Missing,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    CodeAvailability::Missing
                }
                Err(_) => CodeAvailability::Unverified,
            }
        });
        location.availability = state.clone();
    }
}

#[derive(PartialEq, Eq)]
struct Stamp {
    path: PathBuf,
    len: u64,
    modified: u128,
}

#[derive(Default)]
struct ParseSchema {
    relationships: BTreeSet<String>,
    common: BTreeSet<String>,
    attributes: BTreeMap<(String, String), BTreeSet<String>>,
}

fn named(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

fn items(value: &Value, key: &str) -> Vec<Value> {
    value
        .get(key)
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default()
}

fn strings(value: &Value) -> Vec<String> {
    match value {
        Value::String(s) => vec![s.clone()],
        Value::Array(a) => a
            .iter()
            .filter_map(Value::as_str)
            .map(str::to_owned)
            .collect(),
        _ => vec![],
    }
}

fn read_yaml(path: &Path) -> Result<(Value, String), String> {
    let raw = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let value = serde_yaml_ng::from_str(&raw).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok((value, raw))
}

fn merge_named(target: &mut Value, incoming: &Value, key: &str) {
    let mut list = items(target, key);
    for item in items(incoming, key) {
        if !list
            .iter()
            .any(|v| named(v, "name") == named(&item, "name"))
        {
            list.push(item);
        }
    }
    target[key] = Value::Array(list);
}

fn compose(methodology: &mut Value, kernel: &Value) -> BTreeSet<String> {
    merge_named(methodology, kernel, "common_attributes");
    let mut aspects = items(methodology, "aspects");
    let mut added = BTreeSet::new();
    for aspect in items(kernel, "aspects") {
        if let Some(existing) = aspects
            .iter_mut()
            .find(|v| named(v, "name") == named(&aspect, "name"))
        {
            merge_named(existing, &aspect, "relationship_types");
            let mut types = items(existing, "element_types");
            for et in items(&aspect, "element_types") {
                if let Some(existing_type) = types
                    .iter_mut()
                    .find(|v| named(v, "name") == named(&et, "name"))
                {
                    merge_named(existing_type, &et, "attributes");
                } else {
                    types.push(et);
                }
            }
            existing["element_types"] = Value::Array(types);
        } else {
            added.insert(named(&aspect, "name"));
            aspects.push(aspect);
        }
    }
    // Spec Editor folds element-type relationship definitions into the aspect.
    for aspect in &mut aspects {
        for et in items(aspect, "element_types") {
            merge_named(aspect, &et, "relationship_types");
        }
    }
    methodology["aspects"] = Value::Array(aspects);
    added
}

impl ParseSchema {
    fn new(methodology: &Value) -> Self {
        let mut schema = Self::default();
        schema.common.extend(
            items(methodology, "common_attributes")
                .iter()
                .map(|a| named(a, "name")),
        );
        for aspect in items(methodology, "aspects") {
            schema.relationships.extend(
                items(&aspect, "relationship_types")
                    .iter()
                    .map(|r| named(r, "name")),
            );
            for et in items(&aspect, "element_types") {
                schema.attributes.insert(
                    (named(&aspect, "name"), named(&et, "name")),
                    items(&et, "attributes")
                        .iter()
                        .map(|a| named(a, "name"))
                        .collect(),
                );
            }
        }
        schema
    }

    fn is_attribute(&self, key: &str, value: &Value, aspect: &str, kind: &str) -> bool {
        if self.common.contains(key)
            || self
                .attributes
                .get(&(aspect.into(), kind.into()))
                .is_some_and(|a| a.contains(key))
        {
            return true;
        }
        if self.relationships.contains(key) {
            return false;
        }
        !(value.is_string()
            || value
                .as_array()
                .is_some_and(|a| a.iter().all(Value::is_string)))
    }
}

fn manifest(root: &Path) -> Result<Vec<Stamp>, String> {
    let mut files = vec![root.join("methodology.yaml")];
    for entry in WalkDir::new(root.join("aspects"))
        .follow_links(false)
        .into_iter()
        .filter_entry(|entry| entry.file_name() != "_deleted")
    {
        let entry = entry.map_err(|e| e.to_string())?;
        if entry.file_type().is_file() && entry.path().extension().is_some_and(|e| e == "md") {
            files.push(entry.into_path());
        }
    }
    files.sort();
    files
        .into_iter()
        .map(|path| {
            let meta = fs::metadata(&path).map_err(|e| e.to_string())?;
            Ok(Stamp {
                path,
                len: meta.len(),
                modified: meta
                    .modified()
                    .map_err(|e| e.to_string())?
                    .duration_since(UNIX_EPOCH)
                    .map_err(|e| e.to_string())?
                    .as_nanos(),
            })
        })
        .collect()
}

fn frontmatter(raw: &str) -> Result<(Value, String), String> {
    let mut lines = raw.trim_start_matches('\u{feff}').lines();
    if lines.next() != Some("---") {
        return Err("missing YAML frontmatter delimiter".into());
    }
    let mut yaml = Vec::new();
    for line in lines.by_ref() {
        if line == "---" || line == "..." {
            let value: Value =
                serde_yaml_ng::from_str(&yaml.join("\n")).map_err(|e| e.to_string())?;
            if !value.is_object() {
                return Err("frontmatter must be a mapping".into());
            }
            return Ok((
                value,
                lines.collect::<Vec<_>>().join("\n").trim().to_owned(),
            ));
        }
        yaml.push(line);
    }
    Err("unclosed YAML frontmatter".into())
}

fn escape(key: &str) -> String {
    key.replace('~', "~0").replace('/', "~1")
}

fn parse(
    raw: &str,
    path: &str,
    schema: &ParseSchema,
) -> Result<(ElementDetail, Vec<Relationship>, Vec<Diagnostic>), String> {
    let (fm, content) = frontmatter(raw)?;
    let id = named(&fm, "id");
    let aspect = named(&fm, "aspect");
    let element_type = named(&fm, "element_type");
    if id.is_empty() || aspect.is_empty() || element_type.is_empty() {
        return Err("id, aspect, and element_type must be nonempty strings".into());
    }
    let element = ElementSummary {
        id: id.clone(),
        aspect: aspect.clone(),
        element_type: element_type.clone(),
        title: named(&fm, "title"),
        status: fm
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("draft")
            .to_owned(),
        parent: fm.get("parent").and_then(Value::as_str).map(str::to_owned),
        children: strings(&fm["children"]),
        tags: strings(&fm["tags"]),
        source_path: path.into(),
    };
    let core = [
        "aspect",
        "element_type",
        "id",
        "title",
        "status",
        "parent",
        "children",
        "relationships",
        "tags",
        "provenance",
        "derived_from",
        "covered_by",
        "implementation_architect",
    ];
    let mut attributes = Map::new();
    let mut relations = fm["relationships"].as_object().cloned().unwrap_or_default();
    let mut refs: BTreeMap<String, String> = relations
        .keys()
        .map(|k| (k.clone(), format!("/relationships/{}", escape(k))))
        .collect();
    for (key, value) in fm.as_object().expect("checked mapping") {
        if core.contains(&key.as_str()) {
            continue;
        }
        if schema.is_attribute(key, value, &aspect, &element_type) {
            attributes.insert(key.clone(), value.clone());
        } else {
            relations.insert(key.clone(), value.clone());
            refs.insert(key.clone(), format!("/{}", escape(key)));
        }
    }
    let mut edges = vec![];
    let mut diagnostics = vec![];
    for (kind, entries) in relations {
        let indexed = entries.is_array();
        let list = match entries {
            Value::Array(a) => a,
            Value::Null => vec![],
            v => vec![v],
        };
        for (index, entry) in list.into_iter().enumerate() {
            let target = entry
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| named(&entry, "target"));
            let source_ref = if indexed {
                format!("{path}#{}/{index}", refs[&kind])
            } else {
                format!("{path}#{}", refs[&kind])
            };
            if target.is_empty() {
                diagnostics.push(Diagnostic {
                    code: "invalid_relationship".into(),
                    source_path: source_ref,
                    message: format!("{kind} has no string target; raw frontmatter retained"),
                });
                continue;
            }
            let role = entry
                .get("role")
                .and_then(Value::as_str)
                .unwrap_or(&kind)
                .to_owned();
            let mut metadata = entry.as_object().cloned().unwrap_or_default();
            metadata.remove("target");
            metadata.remove("role");
            edges.push(Relationship {
                id: source_ref.clone(),
                source: id.clone(),
                target,
                relationship_type: kind.clone(),
                role,
                origin: "relationship".into(),
                source_ref,
                metadata: Value::Object(metadata),
                unresolved: false,
            });
        }
    }
    for kind in ["parent", "children", "derived_from", "covered_by"] {
        for (index, target) in strings(&fm[kind]).into_iter().enumerate() {
            let source_ref = if fm[kind].is_array() {
                format!("{path}#/{kind}/{index}")
            } else {
                format!("{path}#/{kind}")
            };
            edges.push(Relationship {
                id: source_ref.clone(),
                source: id.clone(),
                target,
                relationship_type: if kind == "children" { "child" } else { kind }.into(),
                role: kind.into(),
                origin: "frontmatter_reference".into(),
                source_ref,
                metadata: json!({}),
                unresolved: false,
            });
        }
    }
    Ok((
        ElementDetail {
            element,
            attributes: Value::Object(attributes),
            provenance: fm["provenance"].clone(),
            content,
            frontmatter: fm,
        },
        edges,
        diagnostics,
    ))
}

impl KnowledgeSource for MarkdownSource {
    fn capture(&self) -> Result<Project, String> {
        let started = Instant::now();
        let root = self.root.canonicalize().map_err(|e| e.to_string())?;
        for _ in 0..2 {
            let before = manifest(&root)?;
            let (mut methodology, method_raw) = read_yaml(&root.join("methodology.yaml"))?;
            if !methodology.is_object() {
                return Err("methodology.yaml must contain a mapping".into());
            }
            let kernel_raw = include_str!("../resources/kernel.yaml").to_string();
            let kernel: Value = serde_yaml_ng::from_str(&kernel_raw).map_err(|e| e.to_string())?;
            let added = compose(&mut methodology, &kernel);
            let schema = ParseSchema::new(&methodology);
            let inputs: Vec<_> = before
                .par_iter()
                .filter(|s| s.path.extension().is_some_and(|e| e == "md"))
                .map(|stamp| {
                    let path = stamp
                        .path
                        .strip_prefix(&root)
                        .expect("within root")
                        .to_string_lossy()
                        .to_string();
                    let raw =
                        fs::read_to_string(&stamp.path).map_err(|e| format!("{path}: {e}"))?;
                    let parsed = parse(&raw, &path, &schema);
                    Ok((path, raw, parsed))
                })
                .collect::<Result<_, String>>()?;
            if before != manifest(&root)? {
                continue;
            }
            let mut hasher = Sha256::new();
            for text in [&method_raw, &kernel_raw] {
                hasher.update((text.len() as u64).to_le_bytes());
                hasher.update(text);
            }
            let mut details = BTreeMap::new();
            let mut relationships = vec![];
            let mut diagnostics = vec![];
            let file_count = inputs.len() as u32;
            for (path, raw, parsed) in inputs {
                hasher.update((path.len() as u64).to_le_bytes());
                hasher.update(&path);
                hasher.update((raw.len() as u64).to_le_bytes());
                hasher.update(raw);
                match parsed {
                    Ok((detail, edges, warnings)) => {
                        if details.contains_key(&detail.element.id) {
                            return Err(format!(
                                "Duplicate element ID {} at {path}; capture refused",
                                detail.element.id
                            ));
                        }
                        details.insert(detail.element.id.clone(), detail);
                        relationships.extend(edges);
                        diagnostics.extend(warnings);
                    }
                    Err(message) => diagnostics.push(Diagnostic {
                        code: "element_parse_error".into(),
                        source_path: path,
                        message,
                    }),
                }
            }
            let revision: String = hasher
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect();
            for edge in &mut relationships {
                edge.unresolved = !details.contains_key(&edge.target);
                edge.id = format!("{}@{}", edge.id, &revision[..12]);
            }
            let mut aspects: Vec<Aspect> = items(&methodology, "aspects")
                .iter()
                .map(|a| Aspect {
                    id: named(a, "name"),
                    title: named(a, "title"),
                    default_diagram: a["default_diagram"].as_str().map(str::to_owned),
                    element_types: items(a, "element_types")
                        .iter()
                        .map(|t| named(t, "name"))
                        .collect(),
                    element_count: details
                        .values()
                        .filter(|d| d.element.aspect == named(a, "name"))
                        .count() as u32,
                    kernel_added: added.contains(&named(a, "name")),
                })
                .collect();
            for detail in details.values() {
                if !aspects.iter().any(|a| a.id == detail.element.aspect) {
                    aspects.push(Aspect {
                        id: detail.element.aspect.clone(),
                        title: detail.element.aspect.clone(),
                        default_diagram: None,
                        element_types: vec![],
                        element_count: details
                            .values()
                            .filter(|d| d.element.aspect == detail.element.aspect)
                            .count() as u32,
                        kernel_added: false,
                    });
                    diagnostics.push(Diagnostic {
                        code: "undeclared_aspect".into(),
                        source_path: detail.element.source_path.clone(),
                        message: format!(
                            "Aspect {} is undeclared; its elements remain visible",
                            detail.element.aspect
                        ),
                    });
                }
            }
            let snapshot = Snapshot {
                schema_version: 1,
                project_name: root
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned(),
                source_path: root.to_string_lossy().into_owned(),
                revision,
                methodology_name: named(&methodology, "name"),
                methodology,
                aspects,
                elements: details.values().map(|d| d.element.clone()).collect(),
                relationships,
                diagnostics,
                capture: CaptureInfo {
                    duration_ms: started.elapsed().as_secs_f64() * 1000.,
                    files: file_count,
                    parallel_workers: rayon::current_num_threads() as u32,
                    consistency:
                        "metadata-checked working-tree capture; not an atomic storage transaction"
                            .into(),
                    operation_references: "not_loaded".into(),
                    source_kind: "spec-editor-markdown".into(),
                },
            };
            return Ok(Project { snapshot, details });
        }
        Err("Project changed during capture; retry after the current write finishes".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_presence_distinguishes_existing_missing_and_directory_paths() {
        use viz_core::code_locations::{CodeAvailability, CodeLocation};
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("fixtures/spec-project");
        let project = MarkdownSource { root: root.clone() }.capture().unwrap();
        let mut uml = viz_core::uml::compile_uml(&project);
        uml.elements[0].code_locations = ["methodology.yaml", "missing-file.py", "aspects"]
            .into_iter()
            .map(|path| CodeLocation {
                path: path.into(),
                start_line: None,
                end_line: None,
                origin: "test".into(),
                inferred: false,
                availability: CodeAvailability::Unverified,
            })
            .collect();
        annotate_code_file_presence(&root, &mut uml);
        let locations = &uml.elements[0].code_locations;
        assert_eq!(locations[0].availability, CodeAvailability::Present);
        assert_eq!(locations[1].availability, CodeAvailability::Missing);
        assert_eq!(locations[2].availability, CodeAvailability::Missing);
    }

    #[test]
    fn preserves_parallel_roles_metadata_and_unresolved_links() {
        let project = MarkdownSource {
            root: PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("fixtures/spec-project"),
        }
        .capture()
        .unwrap();
        let edges: Vec<_> = project
            .snapshot
            .relationships
            .iter()
            .filter(|e| e.relationship_type == "depends_on")
            .collect();
        assert_eq!(edges.len(), 3);
        assert_ne!(edges[0].id, edges[1].id);
        assert_eq!(edges[0].metadata["confirmed_by"], "reviewer");
        assert!(edges.iter().any(|e| e.role == "runtime"));
        assert!(edges.iter().any(|e| e.role == "build"));
        assert!(edges.iter().any(|e| e.unresolved));
        assert!(
            !project
                .snapshot
                .aspects
                .iter()
                .any(|a| a.id == "decisions")
        );
        assert_eq!(
            project.details["COM-001"].attributes["description"],
            "A declared string attribute"
        );
        assert!(
            project
                .snapshot
                .relationships
                .iter()
                .all(|e| e.relationship_type != "description")
        );
    }

    #[test]
    fn archived_records_are_excluded_from_manifest_and_capture() {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("fixtures/spec-project");
        assert!(
            manifest(&root)
                .unwrap()
                .iter()
                .all(|s| !s.path.components().any(|c| c.as_os_str() == "_deleted"))
        );
        let project = MarkdownSource { root }.capture().unwrap();
        assert!(
            project
                .snapshot
                .elements
                .iter()
                .all(|e| e.title != "Archived duplicate")
        );
    }

    #[test]
    fn fingerprints_source_deterministically() {
        let source = MarkdownSource {
            root: PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("fixtures/spec-project"),
        };
        let before = manifest(&source.root).unwrap();
        let a = source.capture().unwrap();
        let b = source.capture().unwrap();
        assert_eq!(a.snapshot.revision, b.snapshot.revision);
        assert_eq!(a.snapshot.elements.len(), 3);
        assert!(
            before == manifest(&source.root).unwrap(),
            "Source capture must not rewrite files"
        );
    }

    #[test]
    fn source_references_resolve_to_scalar_and_array_records() {
        let raw = "---\nid: COM-001\naspect: modules\nelement_type: component\nparent: MOD-001\ndepends_on: COM-002\ncovered_by: [TC-001]\n---\nBody";
        let (detail, edges, warnings) = parse(raw, "element.md", &ParseSchema::default()).unwrap();
        assert!(warnings.is_empty());
        assert_eq!(edges.len(), 3);
        for edge in edges {
            let pointer = edge.source_ref.split_once('#').unwrap().1;
            let original = detail
                .frontmatter
                .pointer(pointer)
                .expect("Reference must address raw frontmatter");
            assert_eq!(original.as_str(), Some(edge.target.as_str()));
        }
    }
}
