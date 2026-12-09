//! Small validator for our generated element contracts. This is deliberately
//! not a general JSON Schema engine: an unsupported keyword refuses schema
//! construction instead of silently skipping a new constraint. No I/O or regex
//! engine is shipped to browsers for these structural contracts.
use serde_json::Value;

pub struct Validator(Value);
pub struct Violation {
    pub path: String,
    pub message: String,
}
fn pointer(path: &str, field: &str) -> String {
    format!("{path}/{}", field.replace('~', "~0").replace('/', "~1"))
}
impl Validator {
    pub fn new(schema: Value) -> Result<Self, String> {
        fn supported(schema: &Value) -> Result<(), String> {
            if schema.is_boolean() {
                return Ok(());
            }
            let object = schema
                .as_object()
                .ok_or("Schema must be an object or boolean")?;
            for (key, value) in object {
                match key.as_str() {
                    "$ref" => {
                        if !value.as_str().is_some_and(|s| s.starts_with("#/")) {
                            return Err("Only local schema references are supported".into());
                        }
                    }
                    "$defs" | "properties" => {
                        for child in value.as_object().ok_or("Schema map required")?.values() {
                            supported(child)?;
                        }
                    }
                    "items" | "additionalProperties" => supported(value)?,
                    "allOf" | "anyOf" | "oneOf" => {
                        for child in value.as_array().ok_or("Schema array required")? {
                            supported(child)?;
                        }
                    }
                    "format"
                        if !matches!(
                            value.as_str(),
                            Some("uint32" | "uint64" | "int32" | "int64")
                        ) =>
                    {
                        return Err(format!("Unsupported element schema format: {value}"));
                    }
                    "$schema" | "$id" | "title" | "description" | "default" | "examples"
                    | "deprecated" | "type" | "required" | "enum" | "const" | "minimum"
                    | "maximum" | "format" => {}
                    key if key.starts_with("x-") => {}
                    _ => return Err(format!("Unsupported element schema keyword: {key}")),
                }
            }
            Ok(())
        }
        supported(&schema)?;
        Ok(Self(schema))
    }
    pub fn errors(&self, value: &Value) -> Vec<Violation> {
        let mut errors = Vec::new();
        self.check(&self.0, value, "", &mut errors);
        errors
    }
    fn check(&self, schema: &Value, value: &Value, path: &str, errors: &mut Vec<Violation>) {
        let report = |errors: &mut Vec<Violation>, path: &str, message: String| {
            errors.push(Violation {
                path: path.into(),
                message,
            })
        };
        if schema == &Value::Bool(false) {
            report(errors, path, "Value is not allowed".into());
            return;
        }
        if let Some(reference) = schema["$ref"].as_str() {
            self.check(
                self.0
                    .pointer(&reference[1..])
                    .expect("generated schema reference"),
                value,
                path,
                errors,
            );
        }
        let matches_type = |kind: &str| match kind {
            "null" => value.is_null(),
            "boolean" => value.is_boolean(),
            "string" => value.is_string(),
            "object" => value.is_object(),
            "array" => value.is_array(),
            "number" => value.is_number(),
            "integer" => value.is_i64() || value.is_u64(),
            _ => false,
        };
        if let Some(types) = schema.get("type") {
            let valid = types.as_str().is_some_and(matches_type)
                || types.as_array().is_some_and(|types| {
                    types.iter().any(|t| t.as_str().is_some_and(matches_type))
                });
            if !valid {
                report(errors, path, format!("Expected {types}"));
                return;
            }
        }
        if schema
            .get("const")
            .is_some_and(|constant| constant != value)
        {
            report(errors, path, format!("Expected {}", schema["const"]));
        }
        if schema["enum"]
            .as_array()
            .is_some_and(|choices| !choices.contains(value))
        {
            report(errors, path, format!("Expected one of {}", schema["enum"]));
        }
        for keyword in ["minimum", "maximum"] {
            if let (Some(bound), Some(number)) = (schema[keyword].as_f64(), value.as_f64())
                && (if keyword == "minimum" {
                    number < bound
                } else {
                    number > bound
                })
            {
                report(errors, path, format!("{keyword} is {bound}"));
            }
        }
        if !value.is_null()
            && let Some(format) = schema["format"].as_str()
        {
            let valid = match format {
                "uint32" => value.as_u64().is_some_and(|n| u32::try_from(n).is_ok()),
                "uint64" => value.is_u64(),
                "int32" => value.as_i64().is_some_and(|n| i32::try_from(n).is_ok()),
                "int64" => value.is_i64(),
                _ => false,
            };
            if !valid {
                report(errors, path, format!("Outside {format} range"));
            }
        }
        if let Some(object) = value.as_object() {
            if let Some(required) = schema["required"].as_array() {
                for field in required.iter().filter_map(Value::as_str) {
                    if !object.contains_key(field) {
                        report(
                            errors,
                            &pointer(path, field),
                            "Required field is missing".into(),
                        );
                    }
                }
            }
            for (field, item) in object {
                let nested = pointer(path, field);
                if let Some(child) = schema["properties"].get(field) {
                    self.check(child, item, &nested, errors);
                } else if let Some(additional) = schema.get("additionalProperties") {
                    self.check(additional, item, &nested, errors);
                }
            }
        }
        if let (Some(items), Some(child)) = (value.as_array(), schema.get("items")) {
            for (index, item) in items.iter().enumerate() {
                self.check(child, item, &pointer(path, &index.to_string()), errors);
            }
        }
        if let Some(all) = schema["allOf"].as_array() {
            for child in all {
                self.check(child, value, path, errors);
            }
        }
        for keyword in ["anyOf", "oneOf"] {
            if let Some(choices) = schema[keyword].as_array() {
                let accepted = choices
                    .iter()
                    .filter(|child| {
                        let mut local = vec![];
                        self.check(child, value, path, &mut local);
                        local.is_empty()
                    })
                    .count();
                if accepted == 0 || (keyword == "oneOf" && accepted != 1) {
                    report(errors, path, format!("Does not match {keyword}"));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn unsupported_constraints_refuse_and_local_fields_keep_full_paths() {
        assert!(Validator::new(json!({"type":"string","pattern":"x"})).is_err());
        let validator=Validator::new(json!({"type":"object","required":["missing"],"additionalProperties":false,"properties":{"a/b":{"type":"integer","format":"uint32"}}})).unwrap();
        let errors = validator.errors(&json!({"a/b":4294967296u64,"extra":true}));
        assert_eq!(errors.len(), 3);
        assert_eq!(
            errors.iter().map(|e| e.path.as_str()).collect::<Vec<_>>(),
            ["/missing", "/a~1b", "/extra"]
        );
    }
}
