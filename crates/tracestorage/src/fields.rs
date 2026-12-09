//! Parse only expression-addressed JSON columns, retaining exact JSON numbers.
use serde::{
    Deserialize, Deserializer,
    de::{DeserializeSeed, IgnoredAny, MapAccess, SeqAccess, Visitor},
};
use serde_json::Value;
use std::collections::BTreeMap;
use std::{borrow::Cow, fmt};
#[derive(Clone, Default)]
pub(crate) struct Fields {
    whole: bool,
    children: BTreeMap<String, Fields>,
}
impl Fields {
    pub(crate) fn add(&mut self, path: &str) {
        if path.is_empty() {
            self.whole = true;
            return;
        }
        let (head, rest) = path.split_once('.').unwrap_or((path, ""));
        self.children.entry(head.into()).or_default().add(rest);
    }
    pub fn expressions(value: &Value, operator: &str) -> Self {
        fn walk(mask: &mut Fields, v: &Value, op: &str) {
            match v {
                Value::Object(m) => {
                    if op == "field"
                        && m.len() == 1
                        && let Some(args) = m
                            .get("has")
                            .and_then(Value::as_array)
                            .filter(|a| a.len() == 2)
                        && args[0].as_object().is_some_and(|m| m.len() == 1)
                        && let Some(path) = args[0]
                            .get("field")
                            .and_then(Value::as_str)
                            .filter(|s| *s != "$item")
                        && let Some(key) = args[1].as_str()
                    {
                        let mut object = &mut *mask;
                        for part in path.split('.') {
                            object = object.children.entry(part.into()).or_default();
                        }
                        object.children.entry(key.into()).or_default();
                        return;
                    }
                    if let Some(path) = m.get("each").and_then(Value::as_str) {
                        mask.add(path);
                    }
                    if let Some(path) = m
                        .get(op)
                        .or_else(|| if op == "path" { m.get("field") } else { None })
                        .and_then(Value::as_str)
                    {
                        if path != "$item" {
                            mask.add(path);
                        }
                    } else {
                        for v in m.values() {
                            walk(mask, v, op);
                        }
                    }
                }
                Value::Array(a) => {
                    for v in a {
                        walk(mask, v, op);
                    }
                }
                _ => {}
            }
        }
        let mut mask = Self::default();
        walk(&mut mask, value, operator);
        mask
    }
    pub fn read(&self, raw: &str) -> crate::Result<Value> {
        let mut input = serde_json::Deserializer::from_str(raw);
        let value = Seed(self)
            .deserialize(&mut input)
            .map_err(|e| e.to_string())?;
        input.end().map_err(|e| e.to_string())?;
        Ok(value)
    }
    pub(crate) fn depends_only(&self, key: &str) -> bool {
        !self.whole && self.children.keys().all(|k| k == key)
    }
    pub(crate) fn keys(&self) -> impl Iterator<Item = &str> {
        self.children.keys().map(String::as_str)
    }
    pub(crate) fn whole(&self) -> bool {
        self.whole
    }
    pub(crate) fn child(&self, key: &str) -> Option<&Self> {
        if self.whole {
            Some(self)
        } else {
            self.children.get(key)
        }
    }
    pub(crate) fn select(&self, value: &Value) -> crate::Result<Value> {
        if self.whole {
            return Ok(value.clone());
        }
        if let Value::Object(values) = value {
            let mut out = serde_json::Map::new();
            for (key, value) in values {
                if let Some(mask) = self.children.get(key) {
                    out.insert(key.clone(), mask.select(value)?);
                }
            }
            Ok(Value::Object(out))
        } else if value.is_array() {
            Ok(Value::Null)
        } else {
            self.read(&value.to_string())
        }
    }
}
struct Key<'a>(Cow<'a, str>);
impl<'de> Deserialize<'de> for Key<'de> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct KeyVisitor;
        impl<'de> Visitor<'de> for KeyVisitor {
            type Value = Key<'de>;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a JSON object key")
            }
            fn visit_borrowed_str<E: serde::de::Error>(
                self,
                s: &'de str,
            ) -> Result<Self::Value, E> {
                Ok(Key(Cow::Borrowed(s)))
            }
            fn visit_str<E: serde::de::Error>(self, s: &str) -> Result<Self::Value, E> {
                Ok(Key(Cow::Owned(s.into())))
            }
            fn visit_string<E: serde::de::Error>(self, s: String) -> Result<Self::Value, E> {
                Ok(Key(Cow::Owned(s)))
            }
        }
        d.deserialize_str(KeyVisitor)
    }
}
struct Seed<'a>(&'a Fields);
impl<'de> DeserializeSeed<'de> for Seed<'_> {
    type Value = Value;
    fn deserialize<D: Deserializer<'de>>(self, d: D) -> Result<Value, D::Error> {
        if self.0.whole {
            Value::deserialize(d)
        } else {
            d.deserialize_any(self)
        }
    }
}
impl<'de> Visitor<'de> for Seed<'_> {
    type Value = Value;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a JSON value")
    }
    fn visit_map<M: MapAccess<'de>>(self, mut m: M) -> Result<Value, M::Error> {
        let mut result = serde_json::Map::new();
        while let Some(Key(key)) = m.next_key::<Key>()? {
            if let Some(mask) = self.0.children.get(key.as_ref()) {
                result.insert(key.into_owned(), m.next_value_seed(Seed(mask))?);
            } else {
                m.next_value::<IgnoredAny>()?;
            }
        }
        Ok(Value::Object(result))
    }
    fn visit_seq<S: SeqAccess<'de>>(self, mut s: S) -> Result<Value, S::Error> {
        while s.next_element::<IgnoredAny>()?.is_some() {}
        Ok(Value::Null)
    }
    fn visit_unit<E: serde::de::Error>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_none<E: serde::de::Error>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_bool<E: serde::de::Error>(self, _: bool) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_i64<E: serde::de::Error>(self, _: i64) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_u64<E: serde::de::Error>(self, _: u64) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_f64<E: serde::de::Error>(self, _: f64) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_str<E: serde::de::Error>(self, _: &str) -> Result<Value, E> {
        Ok(Value::Null)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn presence_checks_do_not_decode_unrelated_values() {
        for key in ["flag", "key.with.dot", ""] {
            let expression = json!({"has":[{"field":"payload"},key]});
            let mask = Fields::expressions(&expression, "field");
            for payload in [
                json!({key:null,"unused":[1,2,3]}),
                json!({"unused":true}),
                json!(null),
                json!([1]),
            ] {
                let row = json!({"payload":payload});
                let selected = mask.read(&row.to_string()).unwrap();
                assert_eq!(
                    crate::answer::eval(&expression, &row).unwrap(),
                    crate::answer::eval(&expression, &selected).unwrap()
                );
                assert!(selected["payload"].get("unused").is_none());
            }
        }
    }
    #[test]
    fn masks_keep_types_numbers_and_escaped_keys() {
        let mask = Fields::expressions(
            &json!([{"field":"payload.value"},{"field":"elements"}]),
            "field",
        );
        let raw = r#"{"payload":{"val\u0075e":123456789012345678901234567890,"ignored":"large"},"elements":["a"],"other":false}"#;
        assert_eq!(
            mask.select(&serde_json::from_str(raw).unwrap()).unwrap(),
            mask.read(raw).unwrap()
        );
        assert_eq!(
            mask.read(raw).unwrap(),
            serde_json::from_str::<Value>(
                r#"{"payload":{"value":123456789012345678901234567890},"elements":["a"]}"#
            )
            .unwrap()
        );
        assert_eq!(
            mask.read(r#"{"payload":null}"#).unwrap(),
            json!({"payload":null})
        );
        assert!(mask.read("{bad}").is_err());
    }
}
