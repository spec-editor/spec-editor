//! Shared account redaction; both journal backends use identical salted aliases.
use serde_json::Value;
use sha2::{Digest, Sha256};

pub(crate) fn alias(salt: &[u8], value: &str) -> String {
    let mut h = Sha256::new();
    h.update(salt);
    h.update(value.to_ascii_lowercase());
    let digest = h.finalize();
    let mut alias = String::with_capacity(72);
    alias.push_str("account-");
    const HEX: &[u8; 16] = b"0123456789abcdef";
    for byte in digest {
        alias.push(HEX[(byte >> 4) as usize] as char);
        alias.push(HEX[(byte & 15) as usize] as char);
    }
    alias
}
pub(crate) fn sanitize(salt: &[u8], value: &mut Value) -> u64 {
    static EMAIL: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let re = EMAIL.get_or_init(|| {
        regex::Regex::new(r"(?i)[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+").unwrap()
    });
    match value {
        Value::String(s) => {
            let mut count = 0;
            *s = re
                .replace_all(s, |c: &regex::Captures<'_>| {
                    count += 1;
                    alias(salt, &c[0])
                })
                .into_owned();
            count
        }
        Value::Array(a) => a.iter_mut().map(|v| sanitize(salt, v)).sum(),
        Value::Object(o) => o.values_mut().map(|v| sanitize(salt, v)).sum(),
        _ => 0,
    }
}
