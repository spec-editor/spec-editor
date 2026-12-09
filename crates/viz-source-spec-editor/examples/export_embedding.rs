use viz_core::KnowledgeSource;
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let root = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "../spec-editor2".into());
    let project = viz_source_spec_editor::MarkdownSource { root: root.into() }
        .capture()
        .map_err(std::io::Error::other)?;
    let mut packet = viz_core::embedding::HostSnapshot::from_project(&project);
    let mut uml = viz_core::uml::compile_uml(&project);
    viz_source_spec_editor::annotate_code_file_presence(
        std::path::Path::new(&packet.snapshot.source_path),
        &mut uml,
    );
    for data in &mut packet.elements {
        if let Some(e) = uml.elements.iter().find(|e| e.id == data.id) {
            data.code_locations = e.code_locations.clone();
        }
    }
    packet.project().map_err(std::io::Error::other)?;
    if let Some(details_file) = std::env::args().nth(2) {
        std::fs::write(details_file, serde_json::to_vec(&project.details)?)?;
    }
    println!("{}", serde_json::to_string(&packet)?);
    Ok(())
}
