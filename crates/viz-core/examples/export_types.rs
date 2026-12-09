use ts_rs::{Config, TS};
use viz_core::bpmn::BpmnDocument;
use viz_core::er::ErDocument;
use viz_core::prepared::{PreparedCatalog, PreparedRequestContext, PreparedValidation};
use viz_core::uml::UmlDocument;
use viz_core::voice::{SpeechStatus, SpeechTranscript, VoicePreparedRequest};
use viz_core::{ElementDetail, Snapshot};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let output = std::env::var_os("VIZ_TYPES_OUT")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| {
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../plugins/atlas/src/generated")
        });
    let config = Config::new().with_out_dir(output);
    viz_core::embedding::HostSnapshot::export_all(&config)?;
    viz_core::embedding::WriteAcknowledgement::export_all(&config)?;
    viz_core::embedding::EffectiveMethodology::export_all(&config)?;
    Snapshot::export_all(&config)?;
    ElementDetail::export_all(&config)?;
    UmlDocument::export_all(&config)?;
    BpmnDocument::export_all(&config)?;
    ErDocument::export_all(&config)?;
    PreparedCatalog::export_all(&config)?;
    PreparedValidation::export_all(&config)?;
    PreparedRequestContext::export_all(&config)?;
    SpeechStatus::export_all(&config)?;
    SpeechTranscript::export_all(&config)?;
    VoicePreparedRequest::export_all(&config)?;
    Ok(())
}
