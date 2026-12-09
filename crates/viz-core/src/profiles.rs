//! Profiles are portable data, not a domain-name heuristic. The host may supply
//! a profile next to its methodology; only an exact built-in name auto-selects.
use crate::{Snapshot, embedding::NotationProfile};
pub fn builtin() -> NotationProfile {
    serde_json::from_str(include_str!("../profiles/software-waterfall-uml.json"))
        .expect("checked-in notation profile")
}
pub fn resolve(snapshot: &Snapshot, supplied: Option<&NotationProfile>) -> Option<NotationProfile> {
    let matches = |profile: &NotationProfile| {
        profile.methodology_names.is_empty()
            || profile
                .methodology_names
                .contains(&snapshot.methodology_name)
    };
    if let Some(profile) = supplied {
        return matches(profile).then(|| profile.clone());
    }
    let profile = builtin();
    matches(&profile).then_some(profile)
}
pub fn feature(profile: Option<&NotationProfile>, name: &str) -> bool {
    profile.is_some_and(|p| {
        p.extensions
            .get("features")
            .is_some_and(|f| f[name] == true)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::embedding::HostSnapshot;
    fn packet() -> HostSnapshot {
        serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap()
    }
    #[test]
    fn exact_methodology_binding_and_unknown_fallback_preserve_canonical_records() {
        let mut p = packet();
        p.notation_profile = None;
        let known = crate::browser::compile(&p).unwrap();
        assert_eq!(known.uml.profile_id, builtin().id);
        p.snapshot.methodology_name = "other-software-methodology".into();
        p.snapshot.methodology["name"] = p.snapshot.methodology_name.clone().into();
        // Even another software ontology must not inherit waterfall semantics.
        p.snapshot.methodology["domain"] = "software".into();
        p.notation_profile = Some(builtin());
        let unknown = crate::browser::compile(&p).unwrap();
        assert_eq!(unknown.uml.profile_id, "generic-v1");
        assert_eq!(unknown.uml.elements.len(), p.elements.len());
        assert_eq!(
            unknown.uml.relationships.len(),
            p.snapshot.relationships.len()
        );
        assert!(unknown.uml.elements.iter().all(|e| e.stereotype.is_none()));
        assert!(unknown.er.entities.is_empty());
        assert!(unknown.bpmn.processes.is_empty());
        let project = p.project().unwrap();
        assert!(
            HostSnapshot::from_project(&project)
                .notation_profile
                .is_none()
        );
    }
    #[test]
    fn a_host_supplied_profile_is_data_bound_to_its_own_methodology() {
        let mut p = packet();
        p.snapshot.methodology_name = "custom".into();
        p.snapshot.methodology["name"] = "custom".into();
        let mut profile = builtin();
        profile.id = "custom-class-profile".into();
        profile.methodology_names = vec!["custom".into()];
        profile.extensions.remove("features");
        p.notation_profile = Some(profile);
        let model = crate::browser::compile(&p).unwrap();
        assert_eq!(model.uml.profile_id, "custom-class-profile");
        assert!(
            model
                .uml
                .elements
                .iter()
                .any(|e| e.kind == crate::uml::UmlKind::Class)
        );
        assert!(model.er.entities.is_empty());
        assert!(model.bpmn.processes.is_empty());
    }
}
