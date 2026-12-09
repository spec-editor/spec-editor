//! Renderer-independent knowledge contracts and read-only source adapters.
pub mod bpmn;
pub mod browser;
pub mod code_locations;
pub mod contracts;
pub mod coverage;
pub mod embedding;
pub mod er;
pub mod investigations;
pub mod prepared;
pub mod profiles;
mod schema_validation;
pub mod snapshot_validation;
pub mod uml;
pub mod voice;
#[cfg(feature = "wasm-bindgen")]
pub mod wasm;

pub use contracts::*;

pub trait KnowledgeSource {
    fn capture(&self) -> Result<Project, String>;
}

#[derive(Debug)]
pub struct Project {
    pub snapshot: Snapshot,
    pub details: std::collections::BTreeMap<String, ElementDetail>,
}
