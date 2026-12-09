fn main() -> Result<(), Box<dyn std::error::Error>> {
    let input = std::fs::read_to_string(std::env::args().nth(1).ok_or("snapshot path required")?)?;
    let packet: viz_core::embedding::HostSnapshot = serde_json::from_str(&input)?;
    let model = viz_core::browser::compile(&packet).map_err(std::io::Error::other)?;
    let snapshot = serde_json::to_string(&packet.snapshot)?;
    let query = serde_json::json!({"start":packet.snapshot.elements[0].id,"direction":"both","depth":2,"limit":100});
    let trace: serde_json::Value = serde_json::from_str(
        &viz_core::browser::trace_json(&snapshot, &query.to_string())
            .map_err(std::io::Error::other)?,
    )?;
    let invalid: serde_json::Value = serde_json::from_str(
        &viz_core::browser::validate_json(&snapshot, "{}").map_err(std::io::Error::other)?,
    )?;
    let catalog = viz_core::prepared::fixture_catalog(&packet.snapshot);
    let coverage_view = catalog
        .fixtures
        .iter()
        .filter_map(|f| f.validation.view.as_ref())
        .find(|v| v.coverage.is_some());
    let coverage = coverage_view
        .map(|view| {
            viz_core::browser::coverage_json(&snapshot, &serde_json::to_string(view).unwrap())
        })
        .transpose()
        .map_err(std::io::Error::other)?;
    let coverage = coverage.map(|json| serde_json::from_str::<serde_json::Value>(&json).unwrap());
    println!(
        "{}",
        serde_json::json!({"model":model,"query":query,"trace":trace,"invalid":invalid,"coverageView":coverage_view,"coverage":coverage})
    );
    Ok(())
}
