//! Lossless YAML 1.1 values for the Python data-layer boundary.
//! Scalar resolution follows PyYAML's SafeLoader rules (MIT, see docs/core).
use num_bigint::BigInt;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::{
    collections::HashMap,
    sync::{Arc, OnceLock},
};
use yaml_rust2::{
    parser::{Event, MarkedEventReceiver, Parser, Tag},
    scanner::{Marker, TScalarStyle},
};

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", content = "value")]
pub enum PyValue {
    Null,
    Bool(bool),
    Int(String),
    Float(f64),
    String(Arc<str>),
    Date(String),
    Datetime(String),
    Seq(Vec<PyValue>),
    Map(Vec<(PyValue, PyValue)>),
    Merge,
}
impl PyValue {
    pub fn string(value: impl Into<Arc<str>>) -> Self {
        Self::String(value.into())
    }
    pub fn get(&self, key: &str) -> Option<&Self> {
        if let Self::Map(entries) = self {
            entries
                .iter()
                .find(|(k, _)| k.text() == Some(key))
                .map(|(_, v)| v)
        } else {
            None
        }
    }
    pub fn text(&self) -> Option<&str> {
        match self {
            Self::String(s) => Some(s),
            _ => None,
        }
    }
    pub fn truthy(&self) -> bool {
        match self {
            Self::Null => false,
            Self::Bool(b) => *b,
            Self::String(s) => !s.is_empty(),
            Self::Int(s) => s != "0",
            Self::Seq(v) => !v.is_empty(),
            Self::Map(v) => !v.is_empty(),
            Self::Float(v) => *v != 0.0,
            _ => true,
        }
    }
    pub fn sequence(&self) -> Option<&Vec<Self>> {
        if let Self::Seq(v) = self {
            Some(v)
        } else {
            None
        }
    }
    pub fn put(&mut self, key: impl Into<String>, value: Self) {
        if let Self::Map(entries) = self {
            insert(entries, Self::String(key.into().into()), value);
        }
    }
    pub fn json_value(&self) -> serde_json::Value {
        match self {
            Self::Null | Self::Merge => serde_json::Value::Null,
            Self::Bool(v) => (*v).into(),
            Self::Int(v) => serde_json::from_str(v).unwrap_or_else(|_| v.clone().into()),
            Self::Float(v) => serde_json::json!(v),
            Self::String(v) => v.as_ref().into(),
            Self::Date(v) | Self::Datetime(v) => v.clone().into(),
            Self::Seq(v) => v.iter().map(Self::json_value).collect(),
            Self::Map(v) => v
                .iter()
                .filter_map(|(k, v)| k.text().map(|k| (k.to_owned(), v.json_value())))
                .collect(),
        }
    }
    /// Python json.dumps(sort_keys=True, default=str), including default spaces
    /// and ensure_ascii, used by the existing content_fingerprint contract.
    pub fn python_json(&self) -> Result<String, String> {
        Ok(match self {
            Self::Null => "null".into(),
            Self::Bool(v) => v.to_string(),
            Self::Int(v) => v.clone(),
            Self::Float(v) => python_float(*v),
            Self::String(v) => ascii_json(v),
            Self::Date(v) | Self::Datetime(v) => ascii_json(v),
            Self::Merge => return Err("merge key outside a mapping".into()),
            Self::Seq(values) => format!(
                "[{}]",
                values
                    .iter()
                    .map(Self::python_json)
                    .collect::<Result<Vec<_>, _>>()?
                    .join(", ")
            ),
            Self::Map(values) => {
                let mut values = values
                    .iter()
                    .map(|(k, v)| {
                        Ok((
                            k.text().ok_or(
                                "Non-string attribute keys require Python JSON comparison",
                            )?,
                            v,
                        ))
                    })
                    .collect::<Result<Vec<_>, String>>()?;
                values.sort_by(|a, b| a.0.cmp(b.0));
                format!(
                    "{{{}}}",
                    values
                        .into_iter()
                        .map(|(k, v)| Ok(format!("{}: {}", ascii_json(k), v.python_json()?)))
                        .collect::<Result<Vec<_>, String>>()?
                        .join(", ")
                )
            }
        })
    }
}
fn insert(entries: &mut Vec<(PyValue, PyValue)>, key: PyValue, value: PyValue) {
    if let Some((_, old)) = entries.iter_mut().find(|(k, _)| *k == key) {
        *old = value;
    } else {
        entries.push((key, value));
    }
}
pub fn ascii_json(value: &str) -> String {
    let mut out = String::from("\"");
    for c in value.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if c < ' ' || !c.is_ascii() => {
                let code = c as u32;
                if code <= 0xffff {
                    out.push_str(&format!("\\u{code:04x}"));
                } else {
                    let n = code - 0x10000;
                    out.push_str(&format!(
                        "\\u{:04x}\\u{:04x}",
                        0xd800 + (n >> 10),
                        0xdc00 + (n & 1023)
                    ));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}
pub fn python_float(value: f64) -> String {
    if value.is_nan() {
        return "NaN".into();
    }
    if value.is_infinite() {
        return if value < 0.0 { "-Infinity" } else { "Infinity" }.into();
    }
    let mut buffer = ryu::Buffer::new();
    let raw = buffer.format_finite(value);
    let (negative, raw) = raw.strip_prefix('-').map_or((false, raw), |s| (true, s));
    let (mantissa, exponent) = raw
        .split_once('e')
        .map_or((raw, 0), |(m, e)| (m, e.parse::<i32>().unwrap_or(0)));
    let digits = mantissa.replace('.', "");
    let decimal = mantissa.find('.').unwrap_or(mantissa.len()) as i32 + exponent;
    let leading = digits.chars().take_while(|c| *c == '0').count();
    let significant = digits[leading..].trim_end_matches('0');
    if significant.is_empty() {
        return if negative { "-0.0" } else { "0.0" }.into();
    }
    let power = decimal - leading as i32 - 1;
    let sign = if negative { "-" } else { "" };
    if !(-4..16).contains(&power) {
        let tail = &significant[1..];
        let mantissa = if tail.is_empty() {
            significant[..1].to_string()
        } else {
            format!("{}.{}", &significant[..1], tail)
        };
        format!(
            "{sign}{mantissa}e{}{abs:02}",
            if power >= 0 { "+" } else { "-" },
            abs = power.abs()
        )
    } else if decimal <= 0 {
        format!("{sign}0.{}{}", "0".repeat((-decimal) as usize), digits)
    } else if decimal as usize >= digits.len() {
        format!(
            "{sign}{digits}{}.0",
            "0".repeat(decimal as usize - digits.len())
        )
    } else {
        format!(
            "{sign}{}.{}",
            &digits[..decimal as usize],
            &digits[decimal as usize..]
        )
    }
}
fn patterns() -> &'static [Regex; 4] {
    static RE: OnceLock<[Regex; 4]> = OnceLock::new();
    RE.get_or_init(||[
    Regex::new(r"^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$").unwrap(),
    Regex::new(r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$").unwrap(),
    Regex::new(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$").unwrap(),
    Regex::new(r"^([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})(?:[Tt]|[ \t]+)([0-9]{1,2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]*))?(?:[ \t]*(Z|[-+][0-9]{1,2}(?::[0-9]{2})?))?$").unwrap(),
])
}
fn scalar(value: String, style: TScalarStyle, tag: Option<Tag>) -> Result<PyValue, String> {
    let explicit = match tag {
        Some(Tag { handle, suffix }) if handle == "tag:yaml.org,2002:" => Some(suffix),
        Some(_) => return Err("Unsupported YAML tag".into()),
        None => None,
    };
    let kind = if let Some(kind) = explicit {
        kind
    } else if style != TScalarStyle::Plain {
        "str".into()
    } else if matches!(
        value.as_str(),
        "yes"
            | "Yes"
            | "YES"
            | "no"
            | "No"
            | "NO"
            | "true"
            | "True"
            | "TRUE"
            | "false"
            | "False"
            | "FALSE"
            | "on"
            | "On"
            | "ON"
            | "off"
            | "Off"
            | "OFF"
    ) {
        "bool".into()
    } else if patterns()[0].is_match(&value) {
        "float".into()
    } else if patterns()[1].is_match(&value) {
        "int".into()
    } else if matches!(value.as_str(), "" | "~" | "null" | "Null" | "NULL") {
        "null".into()
    } else if patterns()[2].is_match(&value) || patterns()[3].is_match(&value) {
        "timestamp".into()
    } else if value == "<<" {
        "merge".into()
    } else {
        "str".into()
    };
    Ok(match kind.as_str() {
        "str" | "value" => PyValue::String(value.into()),
        "null" => PyValue::Null,
        "merge" => PyValue::Merge,
        "bool" => PyValue::Bool(match value.to_ascii_lowercase().as_str() {
            "yes" | "true" | "on" => true,
            "no" | "false" | "off" => false,
            _ => return Err("Invalid YAML boolean".into()),
        }),
        "int" => {
            let text = value.replace('_', "");
            let (negative, text) = text
                .strip_prefix('-')
                .map_or((false, text.strip_prefix('+').unwrap_or(&text)), |s| {
                    (true, s)
                });
            let parsed = if text.contains(':') {
                text.split(':')
                    .try_fold(BigInt::from(0), |n, p| {
                        p.parse::<BigInt>().map(|p| n * 60 + p)
                    })
                    .map_err(|e| e.to_string())?
            } else {
                let (radix, digits) = if let Some(s) = text.strip_prefix("0b") {
                    (2, s)
                } else if let Some(s) = text.strip_prefix("0x") {
                    (16, s)
                } else if text.len() > 1 && text.starts_with('0') {
                    (8, &text[1..])
                } else {
                    (10, text)
                };
                BigInt::parse_bytes(digits.as_bytes(), radix).ok_or("Invalid YAML integer")?
            };
            PyValue::Int(if negative { -parsed } else { parsed }.to_string())
        }
        "float" => {
            let text = value.replace('_', "").to_ascii_lowercase();
            let parsed = match text.as_str() {
                ".inf" | "+.inf" => f64::INFINITY,
                "-.inf" => f64::NEG_INFINITY,
                ".nan" => f64::NAN,
                _ if text.contains(':') => {
                    let negative = text.starts_with('-');
                    let text = text.trim_start_matches(['-', '+']);
                    let value = text
                        .split(':')
                        .try_fold(0.0, |n, p| p.parse::<f64>().map(|p| n * 60.0 + p))
                        .map_err(|e| e.to_string())?;
                    if negative { -value } else { value }
                }
                _ => text.parse::<f64>().map_err(|e| e.to_string())?,
            };
            PyValue::Float(parsed)
        }
        "timestamp" => {
            if let Some(c) = patterns()[2].captures(&value) {
                let y = c[1].parse::<u32>().unwrap();
                let m = c[2].parse::<u32>().unwrap();
                let d = c[3].parse::<u32>().unwrap();
                validate_date(y, m, d)?;
                PyValue::Date(format!("{y:04}-{m:02}-{d:02}"))
            } else {
                let c = patterns()[3]
                    .captures(&value)
                    .ok_or("Invalid YAML timestamp")?;
                let nums = (1..=6)
                    .map(|i| c[i].parse::<u32>().unwrap())
                    .collect::<Vec<_>>();
                validate_date(nums[0], nums[1], nums[2])?;
                if nums[3] > 23 || nums[4] > 59 || nums[5] > 59 {
                    return Err("Invalid YAML time".into());
                }
                let mut ts = format!(
                    "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
                    nums[0], nums[1], nums[2], nums[3], nums[4], nums[5]
                );
                if let Some(frac) = c.get(7) {
                    let fraction = format!("{0:0<6}", &frac.as_str()[..frac.as_str().len().min(6)]);
                    if fraction != "000000" {
                        ts.push('.');
                        ts.push_str(&fraction);
                    }
                }
                if let Some(zone) = c.get(8) {
                    if zone.as_str() == "Z" {
                        ts.push_str("+00:00")
                    } else {
                        let z = zone.as_str();
                        let (h, m) = z[1..].split_once(':').map_or((&z[1..], "0"), |p| p);
                        let h = h.parse::<u32>().map_err(|e| e.to_string())?;
                        let m = m.parse::<u32>().map_err(|e| e.to_string())?;
                        if h > 23 || m > 59 {
                            return Err("Invalid YAML timezone".into());
                        }
                        ts.push_str(&format!(
                            "{}{:02}:{:02}",
                            if h == 0 && m == 0 { "+" } else { &z[..1] },
                            h,
                            m
                        ));
                    }
                }
                PyValue::Datetime(ts)
            }
        }
        other => return Err(format!("Unsupported YAML scalar tag: {other}")),
    })
}
fn validate_date(y: u32, m: u32, d: u32) -> Result<(), String> {
    let leap = y.is_multiple_of(4) && (!y.is_multiple_of(100) || y.is_multiple_of(400));
    let days = match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
        2 => 28,
        _ => 0,
    };
    if y == 0 || d == 0 || d > days {
        return Err("Invalid YAML date".into());
    }
    Ok(())
}
struct Frame {
    node: PyValue,
    key: Option<PyValue>,
    anchor: usize,
}
#[derive(Default)]
struct Loader {
    frames: Vec<Frame>,
    root: Option<PyValue>,
    anchors: HashMap<usize, PyValue>,
    error: Option<String>,
    documents: usize,
}
impl Loader {
    fn insert(&mut self, node: PyValue, anchor: usize) {
        if anchor > 0 {
            self.anchors.insert(anchor, node.clone());
        }
        if let Some(parent) = self.frames.last_mut() {
            match &mut parent.node {
                PyValue::Seq(items) => items.push(node),
                PyValue::Map(entries) => {
                    if let Some(key) = parent.key.take() {
                        entries.push((key, node));
                    } else {
                        parent.key = Some(node)
                    }
                }
                _ => {}
            }
        } else {
            self.root = Some(node)
        }
    }
    fn event(&mut self, event: Event) -> Result<(), String> {
        match event {
            Event::DocumentStart => {
                self.documents += 1;
                if self.documents > 1 {
                    return Err("Expected one YAML document".into());
                }
            }
            Event::Scalar(value, style, anchor, tag) => {
                self.insert(scalar(value, style, tag)?, anchor)
            }
            Event::SequenceStart(anchor, tag) => {
                if tag.as_ref().is_some_and(|t| t.suffix != "seq") {
                    return Err("Unsupported YAML sequence tag".into());
                }
                self.frames.push(Frame {
                    node: PyValue::Seq(vec![]),
                    key: None,
                    anchor,
                })
            }
            Event::MappingStart(anchor, tag) => {
                if tag.as_ref().is_some_and(|t| t.suffix != "map") {
                    return Err("Unsupported YAML mapping tag".into());
                }
                self.frames.push(Frame {
                    node: PyValue::Map(vec![]),
                    key: None,
                    anchor,
                })
            }
            Event::SequenceEnd | Event::MappingEnd => {
                let frame = self.frames.pop().ok_or("Unbalanced YAML collection")?;
                let node = if let PyValue::Map(entries) = frame.node {
                    let mut merged = vec![];
                    for (key, value) in &entries {
                        if key == &PyValue::Merge {
                            match value {
                                PyValue::Map(v) => {
                                    for (k, v) in v {
                                        insert(&mut merged, k.clone(), v.clone());
                                    }
                                }
                                PyValue::Seq(v) => {
                                    for item in v.iter().rev() {
                                        if let PyValue::Map(v) = item {
                                            for (k, v) in v {
                                                insert(&mut merged, k.clone(), v.clone());
                                            }
                                        } else {
                                            return Err("Invalid YAML merge".into());
                                        }
                                    }
                                }
                                _ => return Err("Invalid YAML merge".into()),
                            }
                        }
                    }
                    for (k, v) in entries {
                        if k != PyValue::Merge {
                            insert(&mut merged, k, v);
                        }
                    }
                    PyValue::Map(merged)
                } else {
                    frame.node
                };
                self.insert(node, frame.anchor)
            }
            Event::Alias(id) => self.insert(
                self.anchors
                    .get(&id)
                    .cloned()
                    .ok_or("Unknown or recursive YAML alias")?,
                0,
            ),
            _ => {}
        }
        Ok(())
    }
}
impl MarkedEventReceiver for Loader {
    fn on_event(&mut self, event: Event, _: Marker) {
        if self.error.is_none()
            && let Err(error) = self.event(event)
        {
            self.error = Some(error);
        }
    }
}
pub fn parse_yaml(raw: &str) -> Result<PyValue, String> {
    let mut loader = Loader::default();
    Parser::new_from_str(raw)
        .load(&mut loader, true)
        .map_err(|e| e.to_string())?;
    if let Some(error) = loader.error {
        return Err(error);
    }
    Ok(loader.root.unwrap_or(PyValue::Null))
}
#[derive(Clone, Copy)]
pub enum FrontmatterMode {
    Index,
    Read,
}
/// Both Python parse modes share one file reader/parser owner. Index preserves
/// _fast_parse_file's literal split; Read follows python-frontmatter delimiters.
pub fn parse_frontmatter(raw: &str, mode: FrontmatterMode) -> Result<(PyValue, String), String> {
    let raw = raw.replace("\r\n", "\n").replace('\r', "\n");
    let delimiter = if raw.starts_with("---") {
        Some("---")
    } else if raw.starts_with("+++") {
        Some("+++")
    } else {
        None
    };
    if matches!(mode, FrontmatterMode::Index) {
        if let Some(delimiter) = delimiter {
            let pieces = raw.splitn(3, delimiter).collect::<Vec<_>>();
            if pieces.len() == 3 {
                let fm = parse_yaml(pieces[1]).unwrap_or(PyValue::Null);
                return Ok((
                    if fm.truthy() {
                        fm
                    } else {
                        PyValue::Map(vec![])
                    },
                    pieces[2].trim().into(),
                ));
            }
        }
        return Ok((PyValue::Map(vec![]), String::new()));
    }
    let mut lines = raw.trim_start_matches('\u{feff}').lines();
    if lines.next() != Some("---") {
        return Ok((PyValue::Map(vec![]), raw.trim().into()));
    }
    let mut header = vec![];
    for line in lines.by_ref() {
        if line == "---" || line == "..." {
            let fm = parse_yaml(&header.join("\n"))?;
            return Ok((
                if fm.truthy() {
                    fm
                } else {
                    PyValue::Map(vec![])
                },
                lines.collect::<Vec<_>>().join("\n").trim().into(),
            ));
        }
        header.push(line);
    }
    Ok((PyValue::Map(vec![]), raw.trim().into()))
}
pub fn read_frontmatter(
    path: &std::path::Path,
    mode: FrontmatterMode,
) -> Result<(PyValue, String), String> {
    parse_frontmatter(
        &std::fs::read_to_string(path).map_err(|e| e.to_string())?,
        mode,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn yaml11_keeps_quotes_dates_octal_bools_and_merges() {
        let v=parse_yaml("defaults: &d {enabled: yes, octal: 012}\nrow: {<<: *d, enabled: false}\nday: 2026-10-18\nat: 2026-10-18T12:30:00.123Z\nquoted: 'yes'\nnull_value: null\n").unwrap();
        assert_eq!(v.get("day"), Some(&PyValue::Date("2026-10-18".into())));
        assert_eq!(v.get("quoted"), Some(&PyValue::String("yes".into())));
        assert_eq!(
            v.get("row").unwrap().get("octal"),
            Some(&PyValue::Int("10".into()))
        );
        assert_eq!(
            v.get("row").unwrap().get("enabled"),
            Some(&PyValue::Bool(false))
        );
        assert_eq!(
            v.get("at"),
            Some(&PyValue::Datetime(
                "2026-10-18 12:30:00.123000+00:00".into()
            ))
        );
    }
    #[test]
    fn python_json_uses_ascii_spaces_and_float_rules() {
        assert!(PyValue::String("0".into()).truthy());
        assert!(!PyValue::Int("0".into()).truthy());
        assert!(parse_yaml("flag: !!bool maybe").is_err());
        assert_eq!(
            ascii_json("\u{451}\u{436}😀"),
            "\"\\u0451\\u0436\\ud83d\\ude00\""
        );
        assert_eq!(python_float(1e-7), "1e-07");
        assert_eq!(python_float(1e16), "1e+16");
        assert_eq!(python_float(1.0), "1.0");
        assert_eq!(python_float(-0.0), "-0.0");
        assert_eq!(python_float(0.0001), "0.0001");
    }
}
