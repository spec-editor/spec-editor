//! Dictionary-compressed MessagePack. JSON numbers retain their exact spelling.
use crate::Result;
pub(crate) mod selected;
use serde::{Deserialize, Serialize};
use serde_json::Value;
#[derive(Serialize, Deserialize, Debug, PartialEq)]
enum Compact {
    Null,
    Bool(bool),
    Int(i64),
    Unsigned(u64),
    Number(String),
    Text(String),
    Symbol(i64),
    Hash(Vec<u8>),
    Array(Vec<Compact>),
    Object(Vec<(i64, Compact)>),
}
pub fn unhex(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}
pub fn hex(b: &[u8]) -> String {
    b.iter().map(|b| format!("{b:02x}")).collect()
}
fn pack<F: FnMut(&str) -> Result<i64>>(v: &Value, d: &mut F) -> Result<Compact> {
    Ok(match v {
        Value::Null => Compact::Null,
        Value::Bool(b) => Compact::Bool(*b),
        Value::Number(n) => {
            if let Some(n) = n.as_i64() {
                Compact::Int(n)
            } else if let Some(n) = n.as_u64() {
                Compact::Unsigned(n)
            } else {
                Compact::Number(n.to_string())
            }
        }
        Value::String(s) => {
            if (s.len() == 40 || s.len() == 64)
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            {
                Compact::Hash(unhex(s).unwrap())
            } else if s.len() >= 64 {
                Compact::Symbol(d(s)?)
            } else {
                Compact::Text(s.clone())
            }
        }
        Value::Array(a) => Compact::Array(a.iter().map(|v| pack(v, d)).collect::<Result<_>>()?),
        Value::Object(o) => Compact::Object(
            o.iter()
                .map(|(k, v)| Ok((d(k)?, pack(v, d)?)))
                .collect::<Result<_>>()?,
        ),
    })
}
pub fn encode_legacy<F: FnMut(&str) -> Result<i64>>(v: &Value, dict: &mut F) -> Result<Vec<u8>> {
    rmp_serde::to_vec(&pack(v, dict)?).map_err(|e| e.to_string())
}
const MAGIC: [u8; 2] = [0xc1, 2];
fn packed(v: Compact) -> rmpv::Value {
    use rmpv::Value as R;
    match v {
        Compact::Null => R::Nil,
        Compact::Bool(b) => R::Boolean(b),
        Compact::Int(n) => n.into(),
        Compact::Unsigned(n) => n.into(),
        Compact::Number(s) => R::Ext(3, s.into_bytes()),
        Compact::Text(s) => {
            if [16, 32, 40, 64].contains(&s.len())
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            {
                R::Binary(unhex(&s).unwrap())
            } else {
                R::String(s.into())
            }
        }
        Compact::Symbol(n) => R::Ext(1, n.to_le_bytes().to_vec()),
        Compact::Hash(b) => R::Binary(b),
        Compact::Array(a) => R::Array(a.into_iter().map(packed).collect()),
        Compact::Object(o) => R::Map(o.into_iter().map(|(k, v)| (k.into(), packed(v))).collect()),
    }
}
fn write(v: rmpv::Value) -> Result<Vec<u8>> {
    let mut out = MAGIC.to_vec();
    rmpv::encode::write_value(&mut out, &v).map_err(|e| e.to_string())?;
    Ok(out)
}
pub fn encode<F: FnMut(&str) -> Result<i64>>(v: &Value, dict: &mut F) -> Result<Vec<u8>> {
    write(packed(pack(v, dict)?))
}
pub fn is_current(bytes: &[u8]) -> bool {
    bytes.starts_with(&MAGIC)
}
pub fn repack(bytes: &[u8]) -> Result<Vec<u8>> {
    if bytes.starts_with(&MAGIC) {
        return Ok(bytes.to_vec());
    }
    let old: Compact = rmp_serde::from_slice(bytes).map_err(|e| e.to_string())?;
    write(packed(old))
}
fn read_packed<F: FnMut(i64) -> Result<String>>(v: rmpv::Value, d: &mut F) -> Result<Value> {
    use rmpv::Value as R;
    Ok(match v {
        R::Nil => Value::Null,
        R::Boolean(b) => b.into(),
        R::Integer(n) => {
            if let Some(n) = n.as_i64() {
                n.into()
            } else {
                n.as_u64().ok_or("invalid integer")?.into()
            }
        }
        R::String(s) => s.as_str().ok_or("invalid UTF-8 payload")?.into(),
        R::Binary(b) => hex(&b).into(),
        R::Ext(1, b) => d(i64::from_le_bytes(
            b.try_into().map_err(|_| "invalid dictionary id")?,
        ))?
        .into(),
        R::Ext(3, b) => serde_json::from_slice(&b).map_err(|e| e.to_string())?,
        R::Array(a) => Value::Array(
            a.into_iter()
                .map(|v| read_packed(v, d))
                .collect::<Result<_>>()?,
        ),
        R::Map(o) => Value::Object(
            o.into_iter()
                .map(|(k, v)| {
                    Ok((
                        d(k.as_i64().ok_or("invalid dictionary key")?)?,
                        read_packed(v, d)?,
                    ))
                })
                .collect::<Result<_>>()?,
        ),
        _ => return Err("unsupported compact payload marker".into()),
    })
}
pub fn decode<F: FnMut(i64) -> Result<String>>(bytes: &[u8], dict: &mut F) -> Result<Value> {
    if bytes.starts_with(&MAGIC) {
        let mut cursor = std::io::Cursor::new(&bytes[2..]);
        let v = rmpv::decode::read_value(&mut cursor).map_err(|e| e.to_string())?;
        if cursor.position() as usize != bytes.len() - 2 {
            return Err("trailing compact payload bytes".into());
        }
        return read_packed(v, dict);
    }

    fn unpack<F: FnMut(i64) -> Result<String>>(v: Compact, d: &mut F) -> Result<Value> {
        Ok(match v {
            Compact::Null => Value::Null,
            Compact::Bool(b) => b.into(),
            Compact::Int(n) => n.into(),
            Compact::Unsigned(n) => n.into(),
            Compact::Number(n) => serde_json::from_str(&n).map_err(|e| e.to_string())?,
            Compact::Text(s) => s.into(),
            Compact::Symbol(id) => d(id)?.into(),
            Compact::Hash(b) => hex(&b).into(),
            Compact::Array(a) => {
                Value::Array(a.into_iter().map(|v| unpack(v, d)).collect::<Result<_>>()?)
            }
            Compact::Object(o) => Value::Object(
                o.into_iter()
                    .map(|(k, v)| Ok((d(k)?, unpack(v, d)?)))
                    .collect::<Result<_>>()?,
            ),
        })
    }
    unpack(
        rmp_serde::from_slice(bytes).map_err(|e| e.to_string())?,
        dict,
    )
}

pub(crate) fn decode_selected<F: FnMut(i64) -> Result<String>>(
    bytes: &[u8],
    mask: &crate::fields::Fields,
    dict: &mut F,
) -> Result<Value> {
    fn select<F: FnMut(i64) -> Result<String>>(
        value: rmpv::Value,
        mask: &crate::fields::Fields,
        dict: &mut F,
    ) -> Result<Value> {
        if mask.whole() {
            return read_packed(value, dict);
        }
        if let rmpv::Value::Map(values) = value {
            let mut out = serde_json::Map::new();
            for (key, value) in values {
                let key = dict(key.as_i64().ok_or("invalid compact object key")?)?;
                if let Some(child) = mask.child(&key) {
                    out.insert(key, select(value, child, dict)?);
                }
            }
            Ok(Value::Object(out))
        } else {
            mask.select(&read_packed(value, dict)?)
        }
    }
    if !is_current(bytes) {
        return mask.select(&decode(bytes, dict)?);
    }
    let mut input = std::io::Cursor::new(&bytes[2..]);
    let value = rmpv::decode::read_value(&mut input).map_err(|e| e.to_string())?;
    if input.position() as usize != bytes.len() - 2 {
        return Err("trailing compact payload bytes".into());
    }
    select(value, mask, dict)
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;
    #[test]
    fn exact_numbers_hashes_null_and_unicode() {
        let v:Value=serde_json::from_str(r#"{"n":123456789012345678901234567890,"f":0.30000000000000004,"none":null,"hash":"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff","text":"😀"}"#).unwrap();
        let mut ids = BTreeMap::new();
        let data = encode(&v, &mut |s| {
            let n = ids.len() as i64;
            Ok(*ids.entry(s.to_owned()).or_insert(n))
        })
        .unwrap();
        let inverse: BTreeMap<_, _> = ids.into_iter().map(|(k, v)| (v, k)).collect();
        assert_eq!(
            decode(&data, &mut |id| Ok(inverse[&id].clone())).unwrap(),
            v
        );
    }
}
