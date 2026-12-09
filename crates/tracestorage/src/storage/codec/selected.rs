//! Match dictionary ids directly and skip unused MessagePack without allocating.
use super::*;
use std::{collections::HashMap, io::Cursor};
#[derive(Default)]
pub(crate) struct Mask {
    whole: bool,
    children: HashMap<i64, (String, Mask)>,
}
impl Mask {
    fn select(&self, value: Value) -> Value {
        if self.whole {
            return value;
        }
        if let Value::Object(mut values) = value {
            let mut out = serde_json::Map::new();
            for (name, mask) in self.children.values() {
                if let Some(value) = values.remove(name) {
                    out.insert(name.clone(), mask.select(value));
                }
            }
            Value::Object(out)
        } else {
            Value::Null
        }
    }
}
pub(crate) fn compile<F: FnMut(&str) -> Result<Option<i64>>>(
    fields: &crate::fields::Fields,
    lookup: &mut F,
) -> Result<Mask> {
    if fields.whole() {
        return Ok(Mask {
            whole: true,
            ..Default::default()
        });
    }
    let mut mask = Mask::default();
    for key in fields.keys() {
        if let Some(id) = lookup(key)? {
            mask.children.insert(
                id,
                (
                    key.to_owned(),
                    compile(fields.child(key).expect("mask child"), lookup)?,
                ),
            );
        }
    }
    Ok(mask)
}
fn advance(input: &mut Cursor<&[u8]>, n: usize) -> Result<()> {
    let end = (input.position() as usize)
        .checked_add(n)
        .ok_or("compact length overflow")?;
    if end > input.get_ref().len() {
        return Err("truncated compact value".into());
    }
    input.set_position(end as u64);
    Ok(())
}
fn integer(input: &mut Cursor<&[u8]>, n: usize) -> Result<usize> {
    let start = input.position() as usize;
    advance(input, n)?;
    Ok(input.get_ref()[start..start + n]
        .iter()
        .fold(0, |n, b| (n << 8) | usize::from(*b)))
}
fn byte(input: &mut Cursor<&[u8]>) -> Result<u8> {
    Ok(integer(input, 1)? as u8)
}
fn skip(input: &mut Cursor<&[u8]>, depth: usize) -> Result<()> {
    if depth > 1024 {
        return Err("compact nesting limit".into());
    }
    let marker = byte(input)?;
    let children = match marker {
        0x00..=0x7f | 0xc0 | 0xc2 | 0xc3 | 0xe0..=0xff => 0,
        0x80..=0x8f => usize::from(marker & 15) * 2,
        0x90..=0x9f => usize::from(marker & 15),
        0xa0..=0xbf => {
            advance(input, usize::from(marker & 31))?;
            0
        }
        0xc4 | 0xd9 => {
            let n = integer(input, 1)?;
            advance(input, n)?;
            0
        }
        0xc5 | 0xda => {
            let n = integer(input, 2)?;
            advance(input, n)?;
            0
        }
        0xc6 | 0xdb => {
            let n = integer(input, 4)?;
            advance(input, n)?;
            0
        }
        0xc7..=0xc9 => {
            let n = integer(input, 1 << (marker - 0xc7))?;
            advance(input, n.checked_add(1).ok_or("compact extension overflow")?)?;
            0
        }
        0xca | 0xce | 0xd2 => {
            advance(input, 4)?;
            0
        }
        0xcb | 0xcf | 0xd3 => {
            advance(input, 8)?;
            0
        }
        0xcc | 0xd0 => {
            advance(input, 1)?;
            0
        }
        0xcd | 0xd1 => {
            advance(input, 2)?;
            0
        }
        0xd4..=0xd8 => {
            advance(input, (1 << (marker - 0xd4)) + 1)?;
            0
        }
        0xdc => integer(input, 2)?,
        0xdd => integer(input, 4)?,
        0xde => integer(input, 2)?
            .checked_mul(2)
            .ok_or("compact map overflow")?,
        0xdf => integer(input, 4)?
            .checked_mul(2)
            .ok_or("compact map overflow")?,
        _ => return Err("invalid compact marker".into()),
    };
    for _ in 0..children {
        skip(input, depth + 1)?;
    }
    Ok(())
}
fn selected<F: FnMut(i64) -> Result<String>>(
    input: &mut Cursor<&[u8]>,
    mask: &Mask,
    dict: &mut F,
    depth: usize,
) -> Result<Value> {
    if depth > 1024 {
        return Err("compact nesting limit".into());
    }
    if mask.whole {
        return read_packed(
            rmpv::decode::read_value(input).map_err(|e| e.to_string())?,
            dict,
        );
    }
    let start = input.position();
    let marker = byte(input)?;
    let count = match marker {
        0x80..=0x8f => usize::from(marker & 15),
        0xde => integer(input, 2)?,
        0xdf => integer(input, 4)?,
        _ => {
            input.set_position(start);
            return Ok(mask.select(read_packed(
                rmpv::decode::read_value(input).map_err(|e| e.to_string())?,
                dict,
            )?));
        }
    };
    let mut values = serde_json::Map::new();
    for _ in 0..count {
        let key = rmpv::decode::read_value(input)
            .map_err(|e| e.to_string())?
            .as_i64()
            .ok_or("invalid compact object key")?;
        if let Some((name, child)) = mask.children.get(&key) {
            values.insert(name.clone(), selected(input, child, dict, depth + 1)?);
        } else {
            skip(input, depth + 1)?;
        }
    }
    Ok(Value::Object(values))
}
pub(crate) fn decode<F: FnMut(i64) -> Result<String>>(
    bytes: &[u8],
    mask: &Mask,
    dict: &mut F,
) -> Result<Value> {
    if !is_current(bytes) {
        return Ok(mask.select(super::decode(bytes, dict)?));
    }
    let mut input = Cursor::new(&bytes[2..]);
    let value = selected(&mut input, mask, dict, 0)?;
    if input.position() as usize != bytes.len() - 2 {
        return Err("trailing compact payload bytes".into());
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn skips_all_messagepack_shapes_and_rejects_truncation() {
        let value = serde_json::json!({"keep":{"number":123456789012345678901234567890u128.to_string(),"hash":"a".repeat(64)},"unused":[null,true,-1000,70000,"word".repeat(500),{"deep":[1,2,3]}]});
        let mut symbols = HashMap::new();
        let mut names = HashMap::new();
        let bytes = encode(&value, &mut |s| {
            let next = symbols.len() as i64 + 1;
            let id = *symbols.entry(s.to_owned()).or_insert(next);
            names.insert(id, s.to_owned());
            Ok(id)
        })
        .unwrap();
        let fields =
            crate::fields::Fields::expressions(&serde_json::json!({"field":"keep.hash"}), "field");
        let mask = compile(&fields, &mut |s| Ok(symbols.get(s).copied())).unwrap();
        assert_eq!(
            decode(&bytes, &mask, &mut |id| Ok(names[&id].clone())).unwrap(),
            fields.select(&value).unwrap()
        );
        for n in 2..bytes.len() {
            assert!(decode(&bytes[..n], &mask, &mut |id| Ok(names[&id].clone())).is_err());
        }
    }
}
