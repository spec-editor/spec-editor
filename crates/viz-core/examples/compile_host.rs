fn main() -> Result<(), Box<dyn std::error::Error>> {
    let input = std::fs::read_to_string(std::env::args().nth(1).ok_or("snapshot path required")?)?;
    println!(
        "{}",
        viz_core::browser::compile_json(&input).map_err(std::io::Error::other)?
    );
    Ok(())
}
