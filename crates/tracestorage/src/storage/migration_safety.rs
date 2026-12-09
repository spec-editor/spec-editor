//! Offline tools are copy-only. Live installation/promotion belongs to the
//! receiving pinned CONTROL process, never a CLI override flag.
use crate::Result;
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
const COPY_ID: &str = "native-core-parity-isolated-copy";
fn err(e: impl std::fmt::Display) -> String {
    format!("migration safety refusal: {e}")
}
fn resolve(path: &Path) -> Result<PathBuf> {
    if path.exists() {
        return path.canonicalize().map_err(err);
    }
    let parent = path
        .parent()
        .ok_or("migration path has no existing parent")?;
    Ok(resolve(parent)?.join(path.file_name().ok_or("migration path needs a name")?))
}
fn no_links(path: &Path) -> Result<()> {
    let meta = match path.symlink_metadata() {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(err(e)),
    };
    if meta.file_type().is_symlink() {
        return Err(err("writable capture paths must not contain symlinks"));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.is_file() && meta.nlink() > 1 {
            return Err(err("writable capture files must not have hard links"));
        }
    }
    if meta.is_dir() {
        for entry in std::fs::read_dir(path).map_err(err)? {
            no_links(&entry.map_err(err)?.path())?;
        }
    }
    Ok(())
}
/// Read-only validation, also usable by maintenance CLIs before Store::open.
pub fn captured_root(root: &Path) -> Result<(PathBuf, Value)> {
    let root = root.canonicalize().map_err(err)?;
    for name in ["project.yaml", ".native-core-copy.json"] {
        if root
            .join(name)
            .symlink_metadata()
            .map_err(err)?
            .file_type()
            .is_symlink()
        {
            return Err(err("capture identity/marker must not be symlinks"));
        }
    }
    let manifest: Value =
        serde_json::from_slice(&std::fs::read(root.join(".native-core-copy.json")).map_err(err)?)
            .map_err(err)?;
    if !manifest.is_object() {
        return Err(err("capture marker must be an object"));
    }
    let identity: serde_yaml_ng::Value =
        serde_yaml_ng::from_slice(&std::fs::read(root.join("project.yaml")).map_err(err)?)
            .map_err(err)?;
    if identity["id"].as_str() != Some(COPY_ID)
        || identity["key"].as_str().is_none_or(str::is_empty)
    {
        return Err(err(
            "generated isolated project identity required; live projects are refused",
        ));
    }
    if let Some(original) = manifest["source"].as_str() {
        let source = resolve(Path::new(original))?;
        if root.starts_with(source) {
            return Err(err("a capture marker cannot authorize its original source"));
        }
    }
    Ok((root, manifest))
}
pub fn maintenance_copy(root: &Path) -> Result<PathBuf> {
    let (root, _) = captured_root(root)?;
    // Check each ancestor before descending; do not traverse a runtime symlink.
    for name in ["runtime", "runtime/tracestorage"] {
        if root
            .join(name)
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            return Err(err("writable runtime path is a symlink"));
        }
    }
    no_links(&root.join("runtime/tracestorage"))?;
    Ok(root)
}
pub(super) fn prepare(input: &Path, output: &Path) -> Result<()> {
    let (captured, manifest) = captured_root(input)?;
    let target = resolve(output)?;
    if target.starts_with(&captured) || captured.starts_with(&target) {
        return Err(err(
            "migration input and output must be distinct, unnested copies",
        ));
    }
    if let Some(original) = manifest["source"].as_str()
        && target.starts_with(resolve(Path::new(original))?)
    {
        return Err(err("migration output is inside the original live project"));
    }
    if output.exists() {
        maintenance_copy(output)?;
    } else {
        // Only after all checks succeed may a new staging output be created.
        std::fs::create_dir_all(output).map_err(err)?;
        std::fs::write(
            output.join("project.yaml"),
            std::fs::read(captured.join("project.yaml")).map_err(err)?,
        )
        .map_err(err)?;
        let mut marker = manifest;
        marker["migration_input"] = json!(captured);
        std::fs::write(
            output.join(".native-core-copy.json"),
            serde_json::to_vec_pretty(&marker).map_err(err)?,
        )
        .map_err(err)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn capture(root: &Path, source: &Path) {
        std::fs::create_dir_all(root).unwrap();
        std::fs::write(
            root.join("project.yaml"),
            format!("key: parity\nid: {COPY_ID}\n"),
        )
        .unwrap();
        std::fs::write(
            root.join(".native-core-copy.json"),
            json!({"source":source}).to_string(),
        )
        .unwrap();
    }
    #[test]
    fn refuses_live_input_output_missing_identity_and_nested_paths_before_writes() {
        let base = std::env::temp_dir().join(format!(
            "migration-guard-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let live = base.join("live");
        let input = base.join("copy");
        let out = base.join("out");
        std::fs::create_dir_all(&live).unwrap();
        std::fs::write(live.join("project.yaml"), "key: real\nid: live-id\n").unwrap();
        capture(&input, &live);
        assert!(
            super::super::migration::migrate(
                &input,
                &out,
                Default::default(),
                Default::default(),
                Some(0),
                None
            )
            .is_err()
        );
        assert!(!out.exists());
        assert!(prepare(&live, &out).is_err());
        assert!(!out.exists());
        assert!(prepare(&input, &live).is_err());
        assert!(!live.join("runtime").exists());
        assert!(prepare(&input, &live.join("staging")).is_err());
        assert!(!live.join("staging").exists());
        assert!(prepare(&input, &input.join("nested")).is_err());
        assert!(!input.join("nested").exists());
        prepare(&input, &out).unwrap();
        assert!(captured_root(&out).is_ok());
        prepare(&input, &out).unwrap();
        std::fs::write(out.join("project.yaml"), "key: real\nid: live-id\n").unwrap();
        assert!(prepare(&input, &out).is_err());
        assert!(!out.join("runtime").exists());
        std::fs::remove_dir_all(base).unwrap();
    }
    #[cfg(unix)]
    #[test]
    fn refuses_runtime_symlinks_hardlinks_and_output_aliases() {
        let base = std::env::temp_dir().join(format!(
            "migration-links-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let live = base.join("live");
        let input = base.join("copy");
        let out = base.join("out");
        std::fs::create_dir_all(live.join("runtime")).unwrap();
        capture(&input, &live);
        capture(&out, &live);
        std::os::unix::fs::symlink(live.join("runtime"), out.join("runtime")).unwrap();
        assert!(prepare(&input, &out).is_err());
        assert!(!live.join("runtime/tracestorage").exists());
        std::fs::remove_file(out.join("runtime")).unwrap();
        std::fs::create_dir_all(out.join("runtime/tracestorage")).unwrap();
        std::fs::write(live.join("sentinel"), "untouched").unwrap();
        std::fs::hard_link(
            live.join("sentinel"),
            out.join("runtime/tracestorage/events.sqlite"),
        )
        .unwrap();
        assert!(prepare(&input, &out).is_err());
        assert_eq!(
            std::fs::read_to_string(live.join("sentinel")).unwrap(),
            "untouched"
        );
        std::os::unix::fs::symlink(&live, base.join("alias")).unwrap();
        assert!(prepare(&input, &base.join("alias/new-output")).is_err());
        assert!(!live.join("new-output").exists());
        std::fs::remove_dir_all(base).unwrap();
    }
}
