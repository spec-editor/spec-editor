//! Native Rust code index: single-pass Python AST marker scan, symbol resolution,
//! signature extraction, and stat-cached binding index builds outside the GIL.
//!
//! @implements COM-3100
//! @implements COM-3100.build_code_index_native
//! @implements COM-3100.held_index_native

use super::error;
use notify::{Config, Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};
use rayon::prelude::*;
use regex::Regex;
use rustpython_ruff_python_ast::{
    self as ast, Expr, Operator, Stmt, UnaryOp,
    statement_visitor::{StatementVisitor, walk_stmt},
};
use rustpython_ruff_python_parser::parse_module;
use rustpython_ruff_text_size::Ranged;
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, OnceLock},
    time::UNIX_EPOCH,
};

const ID_PATTERN: &str = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-\d+(?:\.[A-Za-z_]\w*)?";

static ID_FULL_RE: OnceLock<Regex> = OnceLock::new();
static JSX_RE: OnceLock<Regex> = OnceLock::new();

fn id_full_re() -> &'static Regex {
    ID_FULL_RE.get_or_init(|| {
        Regex::new(&format!(r"^(?:{ID_PATTERN})$")).expect("valid element id regex")
    })
}

fn jsx_re() -> &'static Regex {
    JSX_RE.get_or_init(|| {
        Regex::new(&format!(r#"data-spec-id\s*=\s*["']({ID_PATTERN})["']"#))
            .expect("valid jsx marker regex")
    })
}

static DEF_PATTERNS: OnceLock<Vec<Regex>> = OnceLock::new();
static ATTR_LINE_RE: OnceLock<Regex> = OnceLock::new();
static MODULE_DECL_RE: OnceLock<Regex> = OnceLock::new();

fn def_patterns() -> &'static [Regex] {
    DEF_PATTERNS.get_or_init(|| {
        [
            r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:def|class|function\*?|const|interface|type|enum|namespace)\s+([A-Za-z_]\w*)",
            r#"^(\s*)(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const)\s+)*(?:extern\s+"[^"]+"\s+)?(?:fn|struct|enum|trait|mod|type|const|static)\s+([A-Za-z_]\w*)"#,
            r"^(\s*)impl(?:<[^>]*>)?\s+(?:[A-Za-z_]\w*(?:<[^>]*>)?\s+for\s+)?([A-Za-z_]\w*)",
            r"^(\s*)(?:func\s+(?:\([^)]*\)\s*)?|type\s+)([A-Za-z_]\w*)",
            r"^()(?:var|const)\s+([A-Za-z_]\w*)",
            r"^(\s*)(?:(?:public|private|protected|internal|export|default|abstract|sealed|final|static|partial|readonly)\s+)*(?:class|interface|enum|record|struct|namespace)\s+([A-Za-z_]\w*)",
            r"^(\s*)(?:(?:public|private|protected|internal|static|final|abstract|virtual|override|async|synchronized|native|readonly|extern|new)\s+)+(?:[\w<>\[\].,?]+\s+)+([A-Za-z_]\w*)\s*\(",
            r"^(\s*)(?:(?:public|private|protected|static|async|abstract|override|readonly)\s+)+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(",
        ]
        .iter()
        .map(|p| Regex::new(p).expect("valid def regex"))
        .collect()
    })
}

fn attr_line_re() -> &'static Regex {
    ATTR_LINE_RE.get_or_init(|| Regex::new(r"^\[.*\]$").expect("valid attr line regex"))
}

fn module_decl_re() -> &'static Regex {
    MODULE_DECL_RE.get_or_init(|| {
        Regex::new(
            r"^\s*(?:[\w:.]+\s*(?:\.|::)\s*)?(?:implements_module!|implementsModule|ImplementsModule)\s*\(",
        )
        .expect("valid module decl regex")
    })
}

fn match_def_line(line: &str) -> Option<(usize, String)> {
    for re in def_patterns() {
        if let Some(caps) = re.captures(line) {
            let indent = caps.get(1).map(|m| m.as_str().chars().count()).unwrap_or(0);
            if let Some(sym) = caps.get(2) {
                return Some((indent, sym.as_str().to_owned()));
            }
        }
    }
    None
}

/// @implements COM-3162
const DEFAULT_FILE_TYPES: &[&str] = &[
    ".py", ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs", ".astro", ".md", ".mdx", ".css",
    ".html", ".yaml", ".rs", ".go", ".java", ".cs",
];

const DEFAULT_IGNORED_DIRS: &[&str] = &[
    ".vscode-test",
    "node_modules",
    "dist",
    "out",
    "packages/frontend/.next",
    ".next",
    ".next-deploy",
    "build",
    "coverage",
    ".venv",
    "__pycache__",
    ".git",
    "test-results",
    "result",
    "playwright-report",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".deploy-snapshots",
    ".release-check-queue",
    ".release-check",
    ".spec-editor-installation",
    ".spec-editor",
    ".blue-revisions",
    "questions.premigration",
    "logs",
    "journal",
    "runtime",
    "sources_raw",
    "aspects",
    "target",
    "egg-info",
    "fixtures",
    ".tox",
    "htmlcov",
    ".turbo",
    ".fixture",
    "venv",
    "e2e/runs",
    "e2e/replays",
    "ui/frontend_dist",
];

const DEFAULT_IGNORED_SUFFIXES: &[&str] = &[".egg-info"];

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct MarkerRow {
    pub(crate) element_id: String,
    pub(crate) line: usize,
    pub(crate) form: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct BindingRow {
    pub(crate) element_id: String,
    pub(crate) rel_path: String,
    pub(crate) line: usize,
    pub(crate) symbol: String,
    pub(crate) inputs: Vec<String>,
    pub(crate) output: String,
}

/// 1-based line lookup table from byte offsets, matching Python's `ast` line numbering.
struct LineIndex {
    starts: Vec<usize>,
}

impl LineIndex {
    fn new(text: &str) -> Self {
        let bytes = text.as_bytes();
        let mut starts = vec![0usize];
        let mut i = 0;
        while i < bytes.len() {
            if bytes[i] == b'\n' {
                starts.push(i + 1);
                i += 1;
            } else if bytes[i] == b'\r' {
                if i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
                    starts.push(i + 2);
                    i += 2;
                } else {
                    starts.push(i + 1);
                    i += 1;
                }
            } else {
                i += 1;
            }
        }
        Self { starts }
    }

    /// 1-based line number containing byte `offset`.
    fn line_of(&self, offset: usize) -> usize {
        self.starts.partition_point(|&s| s <= offset)
    }

    fn range_lines(&self, start: usize, end: usize) -> (usize, usize) {
        let first = self.line_of(start);
        let last_off = if end > start { end - 1 } else { start };
        let last = self.line_of(last_off);
        (first, last)
    }
}

/// Split lines matching Python's `str.splitlines()` for ASCII/UTF-8 newlines.
fn split_python_lines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let bytes = text.as_bytes();
    let mut start = 0;
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'\n' {
            out.push(&text[start..i]);
            i += 1;
            start = i;
        } else if bytes[i] == b'\r' {
            out.push(&text[start..i]);
            if i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
                i += 2;
            } else {
                i += 1;
            }
            start = i;
        } else {
            i += 1;
        }
    }
    if start < bytes.len() {
        out.push(&text[start..]);
    }
    out
}

fn path_suffix(path: &Path) -> Option<String> {
    let ext = path.extension()?.to_str()?;
    if ext.is_empty() {
        None
    } else {
        Some(format!(".{ext}"))
    }
}

fn has_py_marker_token(text: &str) -> bool {
    text.contains("implements") || text.contains("verifies")
}

/// Format a Python string literal matching Python's `repr(str)` for `ast.unparse`.
fn py_repr_str(s: &str) -> String {
    let use_double = s.contains('\'') && !s.contains('"');
    let quote = if use_double { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// Unparse a Python type-annotation expression matching `ast.unparse(node.returns)`.
fn unparse_expr(expr: &Expr) -> String {
    match expr {
        Expr::Name(n) => n.id.as_str().to_owned(),
        Expr::NoneLiteral(_) => "None".to_owned(),
        Expr::EllipsisLiteral(_) => "...".to_owned(),
        Expr::BooleanLiteral(b) => {
            if b.value {
                "True".to_owned()
            } else {
                "False".to_owned()
            }
        }
        Expr::StringLiteral(s) => py_repr_str(s.value.to_str()),
        Expr::NumberLiteral(n) => match &n.value {
            ast::Number::Int(i) => i.to_string(),
            ast::Number::Float(f) => format!("{f:?}"),
            ast::Number::Complex { real, imag } => {
                if *real == 0.0 {
                    format!("{imag}j")
                } else {
                    format!("({real}+{imag}j)")
                }
            }
        },
        Expr::Attribute(a) => format!("{}.{}", unparse_expr(&a.value), a.attr.as_str()),
        Expr::Subscript(s) => {
            let value = unparse_expr(&s.value);
            let slice = match s.slice.as_ref() {
                Expr::Tuple(t) if !t.elts.is_empty() => t
                    .elts
                    .iter()
                    .map(unparse_expr)
                    .collect::<Vec<_>>()
                    .join(", "),
                other => unparse_expr(other),
            };
            format!("{value}[{slice}]")
        }
        Expr::Tuple(t) => {
            if t.elts.is_empty() {
                "()".to_owned()
            } else if t.elts.len() == 1 {
                format!("({},)", unparse_expr(&t.elts[0]))
            } else {
                let inner = t
                    .elts
                    .iter()
                    .map(unparse_expr)
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("({inner})")
            }
        }
        Expr::List(l) => {
            let inner = l
                .elts
                .iter()
                .map(unparse_expr)
                .collect::<Vec<_>>()
                .join(", ");
            format!("[{inner}]")
        }
        Expr::BinOp(b) => {
            let op = match b.op {
                Operator::BitOr => "|",
                Operator::Add => "+",
                Operator::Sub => "-",
                Operator::Mult => "*",
                Operator::Div => "/",
                Operator::FloorDiv => "//",
                Operator::Mod => "%",
                Operator::Pow => "**",
                Operator::LShift => "<<",
                Operator::RShift => ">>",
                Operator::BitXor => "^",
                Operator::BitAnd => "&",
                Operator::MatMult => "@",
            };
            format!("{} {op} {}", unparse_expr(&b.left), unparse_expr(&b.right))
        }
        Expr::UnaryOp(u) => {
            let op = match u.op {
                UnaryOp::Invert => "~",
                UnaryOp::Not => "not ",
                UnaryOp::UAdd => "+",
                UnaryOp::USub => "-",
            };
            format!("{op}{}", unparse_expr(&u.operand))
        }
        Expr::Call(c) => {
            let mut parts: Vec<String> = c.arguments.args.iter().map(unparse_expr).collect();
            for kw in &c.arguments.keywords {
                if let Some(arg) = &kw.arg {
                    parts.push(format!("{}={}", arg.as_str(), unparse_expr(&kw.value)));
                } else {
                    parts.push(format!("**{}", unparse_expr(&kw.value)));
                }
            }
            format!("{}({})", unparse_expr(&c.func), parts.join(", "))
        }
        Expr::Starred(s) => format!("*{}", unparse_expr(&s.value)),
        _ => String::new(),
    }
}

struct DecoratorInfo {
    first_line: usize,
    last_line: usize,
    def_name: String,
    /// `Some((inputs, output))` for FunctionDef/AsyncFunctionDef, `None` for ClassDef.
    signature: Option<(Vec<String>, String)>,
}

struct ParsedPythonFile {
    markers: Vec<MarkerRow>,
    decorators: Vec<DecoratorInfo>,
    module_stmt_ranges: Vec<(usize, usize)>,
}

struct PyFileVisitor<'a> {
    lines: &'a LineIndex,
    markers: Vec<MarkerRow>,
    decorators: Vec<DecoratorInfo>,
}

impl<'a> PyFileVisitor<'a> {
    fn collect_call_markers(&mut self, expr: &Expr, form: &str) {
        let Expr::Call(call) = expr else {
            return;
        };
        let name = match call.func.as_ref() {
            Expr::Name(n) => n.id.as_str(),
            Expr::Attribute(a) => a.attr.as_str(),
            _ => "",
        };
        let expected = if form == "module" {
            Some("implements_module")
        } else {
            None
        };
        if let Some(exp) = expected {
            if name != exp {
                return;
            }
        } else if name != "implements" && name != "verifies" {
            return;
        }
        let marker_form = if name == "verifies" { "verifies" } else { form };
        let line = self.lines.line_of(usize::from(call.range.start()));
        let re = id_full_re();
        for arg in &call.arguments.args {
            if let Expr::StringLiteral(s) = arg {
                let val = s.value.to_str();
                if re.is_match(val) && !val.starts_with("SRC-") {
                    self.markers.push(MarkerRow {
                        element_id: val.to_owned(),
                        line,
                        form: marker_form.to_owned(),
                    });
                }
            }
        }
    }
}

impl<'a> StatementVisitor<'a> for PyFileVisitor<'a> {
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(func) => {
                if !func.decorator_list.is_empty() {
                    let mut names = Vec::new();
                    for param in func.parameters.iter_non_variadic_params() {
                        let pname = param.parameter.name.as_str();
                        if pname != "self" && pname != "cls" {
                            names.push(pname.to_owned());
                        }
                    }
                    if let Some(vararg) = &func.parameters.vararg {
                        names.push(vararg.name.as_str().to_owned());
                    }
                    if let Some(kwarg) = &func.parameters.kwarg {
                        names.push(kwarg.name.as_str().to_owned());
                    }
                    let output = func
                        .returns
                        .as_deref()
                        .map(unparse_expr)
                        .unwrap_or_default();
                    let sig = (names, output);
                    for dec in &func.decorator_list {
                        let r = dec.expression.range();
                        let (first, last) = self
                            .lines
                            .range_lines(usize::from(r.start()), usize::from(r.end()));
                        self.decorators.push(DecoratorInfo {
                            first_line: first,
                            last_line: last,
                            def_name: func.name.as_str().to_owned(),
                            signature: Some(sig.clone()),
                        });
                        self.collect_call_markers(&dec.expression, "decorator");
                    }
                }
            }
            Stmt::ClassDef(cls) => {
                for dec in &cls.decorator_list {
                    let r = dec.expression.range();
                    let (first, last) = self
                        .lines
                        .range_lines(usize::from(r.start()), usize::from(r.end()));
                    self.decorators.push(DecoratorInfo {
                        first_line: first,
                        last_line: last,
                        def_name: cls.name.as_str().to_owned(),
                        signature: None,
                    });
                    self.collect_call_markers(&dec.expression, "decorator");
                }
            }
            _ => {}
        }
        walk_stmt(self, stmt);
    }
}

fn parse_python_once(text: &str) -> Option<ParsedPythonFile> {
    let parsed = parse_module(text).ok()?;
    let module = parsed.into_syntax();
    let line_index = LineIndex::new(text);
    let mut visitor = PyFileVisitor {
        lines: &line_index,
        markers: Vec::new(),
        decorators: Vec::new(),
    };
    visitor.visit_body(&module.body);

    let mut module_stmt_ranges = Vec::new();
    for stmt in &module.body {
        if let Stmt::Expr(expr_stmt) = stmt {
            visitor.collect_call_markers(&expr_stmt.value, "module");
            if let Expr::Call(call) = expr_stmt.value.as_ref()
                && let Expr::Name(n) = call.func.as_ref()
                && n.id.as_str() == "implements_module"
            {
                let (first, last) = line_index.range_lines(
                    usize::from(expr_stmt.range.start()),
                    usize::from(expr_stmt.range.end()),
                );
                module_stmt_ranges.push((first, last));
            }
        }
    }
    visitor.markers.sort_by_key(|m| m.line);
    Some(ParsedPythonFile {
        markers: visitor.markers,
        decorators: visitor.decorators,
        module_stmt_ranges,
    })
}

fn resolve_symbol_lines(lines: &[&str], line: usize) -> Option<String> {
    if line < 1 || line > lines.len() {
        return None;
    }
    let marker_line = lines[line - 1];
    let indent = marker_line
        .chars()
        .take_while(|c| c.is_whitespace())
        .count();
    if indent == 0 && module_decl_re().is_match(marker_line) {
        return None;
    }

    if let Some((_, sym)) = match_def_line(marker_line) {
        return Some(sym);
    }

    for &nxt in &lines[line..] {
        let stripped = nxt.trim();
        if stripped.is_empty()
            || stripped.starts_with('#')
            || stripped.starts_with("//")
            || stripped.starts_with("/*")
            || stripped.starts_with('*')
            || stripped.starts_with('@')
            || attr_line_re().is_match(stripped)
        {
            continue;
        }
        if let Some((next_indent, sym)) = match_def_line(nxt)
            && next_indent <= indent
        {
            return Some(sym);
        }
        break;
    }

    for prev in (0..line - 1).rev() {
        if let Some((prev_indent, sym)) = match_def_line(lines[prev])
            && prev_indent < indent
        {
            return Some(sym);
        }
    }

    None
}

fn resolve_symbol_with_parsed(
    parsed: Option<&ParsedPythonFile>,
    lines: &[&str],
    line: usize,
) -> Option<String> {
    if let Some(py) = parsed {
        for dec in &py.decorators {
            if dec.first_line <= line && line <= dec.last_line {
                return Some(dec.def_name.clone());
            }
        }
        if py
            .module_stmt_ranges
            .iter()
            .any(|&(first, last)| first <= line && line <= last)
        {
            return None;
        }
    }
    resolve_symbol_lines(lines, line)
}

type ParsedFileBindings = (PathBuf, PathBuf, (i128, u64), Vec<BindingRow>);

fn signature_with_parsed(parsed: Option<&ParsedPythonFile>, line: usize) -> (Vec<String>, String) {
    if let Some(py) = parsed {
        for dec in &py.decorators {
            if dec.first_line <= line
                && line <= dec.last_line
                && let Some(sig) = &dec.signature
            {
                return sig.clone();
            }
        }
    }
    (Vec::new(), String::new())
}

fn scan_jsx_markers(text: &str) -> Vec<MarkerRow> {
    let bytes = text.as_bytes();
    let mut found = Vec::new();
    let mut last_pos = 0usize;
    let mut line = 1usize;
    for caps in jsx_re().captures_iter(text) {
        let Some(full) = caps.get(0) else { continue };
        let Some(id) = caps.get(1) else { continue };
        let id_str = id.as_str();
        if id_str.starts_with("SRC-") {
            continue;
        }
        line += bytes[last_pos..full.start()]
            .iter()
            .filter(|&&b| b == b'\n')
            .count();
        last_pos = full.start();
        found.push(MarkerRow {
            element_id: id_str.to_owned(),
            line,
            form: "jsx".to_owned(),
        });
    }
    found
}

/// @implements COM-3162
pub(crate) fn scan_markers_core(text: &str, path: &str) -> Vec<MarkerRow> {
    let suffix = path_suffix(Path::new(path));
    if suffix.as_deref() != Some(".py") {
        if se_model_index::is_phase1_extension(path) {
            return se_model_index::scan_phase1_markers(text, path)
                .into_iter()
                .map(|(element_id, line, form)| MarkerRow {
                    element_id,
                    line,
                    form,
                })
                .collect();
        }
        if suffix.is_none() {
            return scan_jsx_markers(text);
        }
        return Vec::new();
    }
    if !has_py_marker_token(text) {
        return Vec::new();
    }
    match parse_python_once(text) {
        Some(parsed) => parsed.markers,
        None => Vec::new(),
    }
}

/// @implements COM-3162
pub(crate) fn resolve_marker_symbol_core(text: &str, line: usize) -> Option<String> {
    let parsed = parse_python_once(text);
    let lines = split_python_lines(text);
    if parsed.is_some() {
        return resolve_symbol_with_parsed(parsed.as_ref(), &lines, line);
    }
    resolve_symbol_lines(&lines, line)
}

fn read_text_lossy(path: &Path) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|e| format!("Failed to read {}: {e}", path.display()))?;
    match String::from_utf8(bytes) {
        Ok(s) => Ok(s),
        Err(err) => {
            // Match Python's `encoding="utf-8", errors="ignore"`: drop invalid UTF-8 bytes.
            let raw = err.into_bytes();
            let mut out = String::with_capacity(raw.len());
            let mut slice = raw.as_slice();
            while !slice.is_empty() {
                match std::str::from_utf8(slice) {
                    Ok(valid) => {
                        out.push_str(valid);
                        break;
                    }
                    Err(e) => {
                        let (valid, rest) = slice.split_at(e.valid_up_to());
                        if let Ok(s) = std::str::from_utf8(valid) {
                            out.push_str(s);
                        }
                        let skip = e.error_len().unwrap_or(rest.len());
                        slice = &rest[skip..];
                    }
                }
            }
            Ok(out)
        }
    }
}

/// Parse one file once and extract all `module`, `decorator`, and `jsx` bindings.
pub(crate) fn parse_file_bindings_core(
    path: &Path,
    rel_path: &str,
) -> Result<Vec<BindingRow>, String> {
    let text = read_text_lossy(path)?;
    let is_py = path_suffix(path).as_deref() == Some(".py");

    if is_py {
        if !has_py_marker_token(&text) {
            return Ok(Vec::new());
        }
        let Some(parsed) = parse_python_once(&text) else {
            return Ok(Vec::new());
        };
        let mut lines_cache: Option<Vec<&str>> = None;
        let mut out = Vec::new();
        for marker in &parsed.markers {
            if !matches!(marker.form.as_str(), "module" | "decorator" | "jsx") {
                continue;
            }
            let symbol = {
                let mut found_sym = None;
                let mut matched_ast = false;
                for dec in &parsed.decorators {
                    if dec.first_line <= marker.line && marker.line <= dec.last_line {
                        found_sym = Some(dec.def_name.clone());
                        matched_ast = true;
                        break;
                    }
                }
                if !matched_ast
                    && parsed
                        .module_stmt_ranges
                        .iter()
                        .any(|&(first, last)| first <= marker.line && marker.line <= last)
                {
                    matched_ast = true;
                }
                if matched_ast {
                    found_sym.unwrap_or_default()
                } else {
                    let lines = lines_cache.get_or_insert_with(|| split_python_lines(&text));
                    resolve_symbol_lines(lines, marker.line).unwrap_or_default()
                }
            };
            let (inputs, output) = signature_with_parsed(Some(&parsed), marker.line);
            out.push(BindingRow {
                element_id: marker.element_id.clone(),
                rel_path: rel_path.to_owned(),
                line: marker.line,
                symbol,
                inputs,
                output,
            });
        }
        return Ok(out);
    }

    let markers = scan_markers_core(&text, rel_path);
    if markers.is_empty() {
        return Ok(Vec::new());
    }
    let lines = split_python_lines(&text);
    let mut out = Vec::with_capacity(markers.len());
    for marker in markers {
        let symbol = resolve_symbol_lines(&lines, marker.line).unwrap_or_default();
        out.push(BindingRow {
            element_id: marker.element_id,
            rel_path: rel_path.to_owned(),
            line: marker.line,
            symbol,
            inputs: Vec::new(),
            output: String::new(),
        });
    }
    Ok(out)
}

#[derive(Clone)]
struct IgnoreFilter {
    single_dirs: HashSet<String>,
    multi_segments: Vec<Vec<String>>,
    suffixes: Vec<String>,
}

impl IgnoreFilter {
    fn new(dirs: &[String], suffixes: &[String]) -> Self {
        let mut single_dirs = HashSet::new();
        let mut multi_segments = Vec::new();
        for entry in dirs {
            let trimmed = entry.trim_matches('/');
            if trimmed.is_empty() {
                continue;
            }
            if trimmed.contains('/') {
                multi_segments.push(trimmed.split('/').map(str::to_owned).collect());
            } else {
                single_dirs.insert(trimmed.to_owned());
            }
        }
        Self {
            single_dirs,
            multi_segments,
            suffixes: suffixes.to_vec(),
        }
    }

    fn is_ignored_parts(&self, parts: &[String]) -> bool {
        for part in parts {
            if self.single_dirs.contains(part) {
                return true;
            }
            if self.suffixes.iter().any(|s| part.ends_with(s.as_str())) {
                return true;
            }
        }
        for seq in &self.multi_segments {
            if seq.len() <= parts.len() && parts.windows(seq.len()).any(|w| w == seq.as_slice()) {
                return true;
            }
        }
        false
    }

    fn is_ignored_rel(&self, rel: &Path) -> bool {
        let parts: Vec<String> = rel
            .components()
            .filter_map(|c| {
                let s = c.as_os_str().to_string_lossy();
                if s.is_empty() || s == "." {
                    None
                } else {
                    Some(s.into_owned())
                }
            })
            .collect();
        self.is_ignored_parts(&parts)
    }
}

fn canonical_or_owned(path: &Path) -> PathBuf {
    fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
}

fn walk_pruned(root: &Path, filter: &IgnoreFilter, file_types: &HashSet<String>) -> Vec<PathBuf> {
    let root = canonical_or_owned(root);
    let mut found = Vec::new();
    let mut stack = vec![root.clone()];

    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        let mut subdirs = Vec::new();
        let mut files = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if ft.is_dir() {
                let rel = path.strip_prefix(&root).unwrap_or(&path);
                if !filter.is_ignored_rel(rel) {
                    subdirs.push(path);
                }
            } else if (ft.is_file() || (ft.is_symlink() && path.is_file()))
                && let Some(ext) = path_suffix(&path)
                && file_types.contains(&ext)
            {
                files.push(path);
            }
        }
        subdirs.sort();
        files.sort();
        found.extend(files);
        for sub in subdirs.into_iter().rev() {
            stack.push(sub);
        }
    }
    found.sort();
    found
}

fn file_stamp(path: &Path) -> Option<(i128, u64)> {
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| {
            t.duration_since(UNIX_EPOCH)
                .ok()
                .map(|d| d.as_nanos() as i128)
                .or_else(|| {
                    UNIX_EPOCH
                        .duration_since(t)
                        .ok()
                        .map(|d| -(d.as_nanos() as i128))
                })
        })
        .unwrap_or(0);
    Some((mtime_ns, meta.len()))
}

fn rel_posix(path: &Path, base: &Path) -> String {
    let rel = path.strip_prefix(base).unwrap_or(path);
    rel.to_string_lossy().replace('\\', "/")
}

#[derive(Default)]
struct WatcherEvents {
    changed: BTreeSet<String>,
    deleted: BTreeSet<String>,
    overflow: bool,
}

impl WatcherEvents {
    fn record(&mut self, event: Event) {
        if event.need_rescan() {
            self.overflow = true;
        }
        for path in event.paths {
            let key = path.to_string_lossy().into_owned();
            match event.kind {
                EventKind::Remove(_) => {
                    self.changed.remove(&key);
                    self.deleted.insert(key);
                }
                EventKind::Create(_) | EventKind::Modify(_) | EventKind::Any | EventKind::Other => {
                    if path.exists() {
                        self.deleted.remove(&key);
                        self.changed.insert(key);
                    } else {
                        self.changed.remove(&key);
                        self.deleted.insert(key);
                    }
                }
                EventKind::Access(_) => {}
            }
        }
    }

    fn take(&mut self) -> (Vec<String>, Vec<String>, bool) {
        let changed = std::mem::take(&mut self.changed).into_iter().collect();
        let deleted = std::mem::take(&mut self.deleted).into_iter().collect();
        let overflow = std::mem::take(&mut self.overflow);
        (changed, deleted, overflow)
    }
}

struct IndexConfig {
    root_bases: Vec<(PathBuf, PathBuf)>,
    file_types: HashSet<String>,
    filter: IgnoreFilter,
}

impl IndexConfig {
    fn from_args(
        project_path: &str,
        roots: Option<Vec<(String, String)>>,
        file_types: Option<Vec<String>>,
        ignored_dirs: Option<Vec<String>>,
        ignored_suffixes: Option<Vec<String>>,
    ) -> Self {
        let proj = canonical_or_owned(Path::new(project_path));
        let root_bases = match roots {
            Some(pairs) => pairs
                .into_iter()
                .map(|(cr, base)| {
                    (
                        canonical_or_owned(Path::new(&cr)),
                        canonical_or_owned(Path::new(&base)),
                    )
                })
                .collect(),
            None => vec![(proj.clone(), proj)],
        };
        let ft: HashSet<String> = match file_types {
            Some(list) => list.into_iter().collect(),
            None => DEFAULT_FILE_TYPES.iter().map(|s| (*s).to_owned()).collect(),
        };
        let dirs: Vec<String> = match ignored_dirs {
            Some(list) => list,
            None => DEFAULT_IGNORED_DIRS
                .iter()
                .map(|s| (*s).to_owned())
                .collect(),
        };
        let suffixes: Vec<String> = match ignored_suffixes {
            Some(list) => list,
            None => DEFAULT_IGNORED_SUFFIXES
                .iter()
                .map(|s| (*s).to_owned())
                .collect(),
        };
        Self {
            root_bases,
            file_types: ft,
            filter: IgnoreFilter::new(&dirs, &suffixes),
        }
    }
}

struct CachedFileEntry {
    stamp: (i128, u64),
    base: PathBuf,
    rows: Vec<BindingRow>,
}

struct ProjectIndexState {
    config: IndexConfig,
    /// Ordered list of live file paths from the last build.
    file_order: Vec<PathBuf>,
    /// Canonical path -> (stamp, base, bindings).
    files: HashMap<PathBuf, CachedFileEntry>,
    /// Element id -> bindings.
    index: BTreeMap<String, Vec<BindingRow>>,
    generation: u64,
    watcher: Option<RecommendedWatcher>,
    events: Arc<Mutex<WatcherEvents>>,
}

impl ProjectIndexState {
    fn new(config: IndexConfig) -> Self {
        Self {
            config,
            file_order: Vec::new(),
            files: HashMap::new(),
            index: BTreeMap::new(),
            generation: 0,
            watcher: None,
            events: Arc::new(Mutex::new(WatcherEvents::default())),
        }
    }

    fn ensure_watcher(&mut self) {
        if self.watcher.is_some() {
            return;
        }
        let events = Arc::clone(&self.events);
        let Ok(mut watcher) = RecommendedWatcher::new(
            move |res: notify::Result<Event>| {
                let Ok(mut state) = events.lock() else {
                    return;
                };
                match res {
                    Ok(event) => state.record(event),
                    Err(_) => state.overflow = true,
                }
            },
            Config::default(),
        ) else {
            return;
        };
        let mut watched = HashSet::new();
        for (cr, _) in &self.config.root_bases {
            if cr.exists() && watched.insert(cr.clone()) {
                let _ = watcher.watch(cr, RecursiveMode::Recursive);
            }
        }
        self.watcher = Some(watcher);
    }

    /// Full stat-cached rebuild; parses only new or modified files in parallel with rayon.
    fn rebuild(&mut self, config: Option<IndexConfig>) -> Result<u64, String> {
        if let Some(cfg) = config {
            self.config = cfg;
        }
        let mut all_files: Vec<(PathBuf, PathBuf)> = Vec::new();
        for (cr, base) in &self.config.root_bases {
            if !cr.exists() {
                continue;
            }
            for path in walk_pruned(cr, &self.config.filter, &self.config.file_types) {
                all_files.push((path, base.clone()));
            }
        }

        // Stat every file and identify which ones need parsing.
        let mut live_paths = HashSet::with_capacity(all_files.len());
        let mut to_parse: Vec<(PathBuf, PathBuf, (i128, u64))> = Vec::new();
        let mut new_order: Vec<PathBuf> = Vec::with_capacity(all_files.len());
        let mut any_changed = false;

        for (path, base) in all_files {
            let Some(stamp) = file_stamp(&path) else {
                continue;
            };
            live_paths.insert(path.clone());
            new_order.push(path.clone());
            let unchanged = self
                .files
                .get(&path)
                .is_some_and(|cached| cached.stamp == stamp && cached.base == base);
            if !unchanged {
                to_parse.push((path, base, stamp));
                any_changed = true;
            }
        }

        let prev_len = self.files.len();
        self.files.retain(|k, _| live_paths.contains(k));
        if self.files.len() != prev_len || self.file_order != new_order {
            any_changed = true;
        }

        if !to_parse.is_empty() {
            let parsed: Vec<ParsedFileBindings> = to_parse
                .into_par_iter()
                .map(|(path, base, stamp)| {
                    let rel = rel_posix(&path, &base);
                    let rows = parse_file_bindings_core(&path, &rel).unwrap_or_default();
                    (path, base, stamp, rows)
                })
                .collect();
            for (path, base, stamp, rows) in parsed {
                self.files
                    .insert(path, CachedFileEntry { stamp, base, rows });
            }
        }

        if any_changed || self.generation == 0 {
            self.file_order = new_order;
            self.reassemble_index();
            self.generation += 1;
        }
        Ok(self.generation)
    }

    fn reassemble_index(&mut self) {
        let mut index: BTreeMap<String, Vec<BindingRow>> = BTreeMap::new();
        for path in &self.file_order {
            if let Some(entry) = self.files.get(path) {
                for row in &entry.rows {
                    index
                        .entry(row.element_id.clone())
                        .or_default()
                        .push(row.clone());
                }
            }
        }
        self.index = index;
    }

    fn resolve_watched_base(&self, path: &Path) -> Option<(&PathBuf, &PathBuf)> {
        self.config
            .root_bases
            .iter()
            .find(|(cr, _)| path.starts_with(cr))
            .map(|(cr, base)| (cr, base))
    }

    /// Drain watcher events and incrementally re-parse only changed files.
    fn apply_watched_events(&mut self) -> Result<bool, String> {
        let (changed, deleted, overflow) = {
            let mut ev = self.events.lock().map_err(|e| e.to_string())?;
            ev.take()
        };
        if overflow {
            self.rebuild(None)?;
            return Ok(true);
        }
        if changed.is_empty() && deleted.is_empty() {
            return Ok(false);
        }
        let mut dirty = false;
        for raw in deleted {
            let p = canonical_or_owned(Path::new(&raw));
            if self.files.remove(&p).is_some() {
                dirty = true;
            }
        }
        let mut to_parse = Vec::new();
        for raw in changed {
            let p = canonical_or_owned(Path::new(&raw));
            let Some(ext) = path_suffix(&p) else {
                continue;
            };
            if !self.config.file_types.contains(&ext) {
                continue;
            }
            let Some((cr, base)) = self.resolve_watched_base(&p) else {
                continue;
            };
            let rel_to_cr = p.strip_prefix(cr).unwrap_or(&p);
            if self.config.filter.is_ignored_rel(rel_to_cr) {
                continue;
            }
            let Some(stamp) = file_stamp(&p) else {
                if self.files.remove(&p).is_some() {
                    dirty = true;
                }
                continue;
            };
            if self
                .files
                .get(&p)
                .is_some_and(|cached| cached.stamp == stamp && cached.base == *base)
            {
                continue;
            }
            to_parse.push((p, base.clone(), stamp));
        }
        if !to_parse.is_empty() {
            let parsed: Vec<ParsedFileBindings> = to_parse
                .into_par_iter()
                .map(|(path, base, stamp)| {
                    let rel = rel_posix(&path, &base);
                    let rows = parse_file_bindings_core(&path, &rel).unwrap_or_default();
                    (path, base, stamp, rows)
                })
                .collect();
            for (path, base, stamp, rows) in parsed {
                self.files
                    .insert(path, CachedFileEntry { stamp, base, rows });
                dirty = true;
            }
        }
        if dirty {
            let mut order: Vec<PathBuf> = self.files.keys().cloned().collect();
            order.sort();
            self.file_order = order;
            self.reassemble_index();
            self.generation += 1;
        }
        Ok(dirty)
    }
}

static PROJECT_INDEXES: OnceLock<Mutex<HashMap<String, ProjectIndexState>>> = OnceLock::new();

fn project_indexes() -> &'static Mutex<HashMap<String, ProjectIndexState>> {
    PROJECT_INDEXES.get_or_init(|| Mutex::new(HashMap::new()))
}

fn binding_to_py<'py>(py: Python<'py>, row: &BindingRow) -> PyResult<Bound<'py, PyTuple>> {
    let inputs = PyTuple::new(py, &row.inputs)?;
    (
        row.element_id.as_str(),
        row.rel_path.as_str(),
        row.line,
        row.symbol.as_str(),
        inputs,
        row.output.as_str(),
    )
        .into_pyobject(py)
}

fn index_to_py<'py>(
    py: Python<'py>,
    index: &BTreeMap<String, Vec<BindingRow>>,
) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (eid, rows) in index {
        let list = PyList::empty(py);
        for row in rows {
            list.append(binding_to_py(py, row)?)?;
        }
        dict.set_item(eid.as_str(), list)?;
    }
    Ok(dict)
}

/// Scan `@implements`, `implements_module`, `@verifies`, and `data-spec-id` markers
/// using the Rust Python parser outside the GIL.
///
/// @implements COM-3100
#[pyfunction(name = "scan_markers_native")]
#[pyo3(signature=(text, path=""))]
pub(crate) fn scan_markers_native(
    py: Python<'_>,
    text: &str,
    path: &str,
) -> PyResult<Vec<(String, usize, String)>> {
    let text = text.to_owned();
    let path = path.to_owned();
    let rows = py.detach(move || scan_markers_core(&text, &path));
    Ok(rows
        .into_iter()
        .map(|m| (m.element_id, m.line, m.form))
        .collect())
}

/// Resolve the symbol name that a marker at 1-based `line` binds to, outside the GIL.
///
/// @implements COM-3100
#[pyfunction(name = "resolve_marker_symbol_native")]
pub(crate) fn resolve_marker_symbol_native(
    py: Python<'_>,
    text: &str,
    line: usize,
) -> PyResult<Option<String>> {
    let text = text.to_owned();
    Ok(py.detach(move || resolve_marker_symbol_core(&text, line)))
}

/// Parse one file once outside the GIL and return its `(element_id, rel_path, line, symbol, inputs, output)` bindings.
///
/// @implements COM-3100
#[pyfunction(name = "parse_file_bindings_native")]
pub(crate) fn parse_file_bindings_native<'py>(
    py: Python<'py>,
    path: String,
    rel_path: String,
) -> PyResult<Bound<'py, PyList>> {
    let rows = py
        .detach(move || parse_file_bindings_core(Path::new(&path), &rel_path))
        .map_err(error)?;
    let list = PyList::empty(py);
    for row in &rows {
        list.append(binding_to_py(py, row)?)?;
    }
    Ok(list)
}

/// Build (or stat-cached refresh) the project's code binding index outside the GIL.
/// Returns `(generation, {element_id: [(element_id, rel_path, line, symbol, inputs, output), ...]})`.
///
/// @implements COM-3100
/// @implements COM-3100.build_code_index_native
#[pyfunction(name = "build_code_index_native")]
#[pyo3(signature=(project_path, roots=None, file_types=None, ignored_dirs=None, ignored_suffixes=None))]
pub(crate) fn build_code_index_native<'py>(
    py: Python<'py>,
    project_path: String,
    roots: Option<Vec<(String, String)>>,
    file_types: Option<Vec<String>>,
    ignored_dirs: Option<Vec<String>>,
    ignored_suffixes: Option<Vec<String>>,
) -> PyResult<(u64, Bound<'py, PyDict>)> {
    let (generation, snapshot) = py
        .detach(move || {
            let key = canonical_or_owned(Path::new(&project_path))
                .to_string_lossy()
                .into_owned();
            let config = IndexConfig::from_args(
                &project_path,
                roots,
                file_types,
                ignored_dirs,
                ignored_suffixes,
            );
            let mut map = project_indexes().lock().map_err(|e| e.to_string())?;
            let state = map.entry(key).or_insert_with(|| {
                ProjectIndexState::new(IndexConfig::from_args(
                    &project_path,
                    None,
                    None,
                    None,
                    None,
                ))
            });
            let generation = state.rebuild(Some(config))?;
            Ok::<_, String>((generation, state.index.clone()))
        })
        .map_err(error)?;
    Ok((generation, index_to_py(py, &snapshot)?))
}

/// Return the held code binding index for `project_path`, starting a native watcher on
/// first access and draining incremental events on subsequent calls with no tree walk.
///
/// When `known_generation` matches the current generation after draining watcher events,
/// returns `(generation, None)` without marshalling any Python objects.
///
/// @implements COM-3100
/// @implements COM-3100.held_index_native
#[pyfunction(name = "held_index_native")]
#[pyo3(signature=(project_path, roots=None, file_types=None, ignored_dirs=None, ignored_suffixes=None, known_generation=None))]
pub(crate) fn held_index_native<'py>(
    py: Python<'py>,
    project_path: String,
    roots: Option<Vec<(String, String)>>,
    file_types: Option<Vec<String>>,
    ignored_dirs: Option<Vec<String>>,
    ignored_suffixes: Option<Vec<String>>,
    known_generation: Option<u64>,
) -> PyResult<(u64, Option<Bound<'py, PyDict>>)> {
    let (generation, maybe_snapshot) = py
        .detach(move || {
            let key = canonical_or_owned(Path::new(&project_path))
                .to_string_lossy()
                .into_owned();
            let mut map = project_indexes().lock().map_err(|e| e.to_string())?;
            if let Some(state) = map.get_mut(&key) {
                state.ensure_watcher();
                state.apply_watched_events()?;
                if known_generation == Some(state.generation) {
                    return Ok::<_, String>((state.generation, None));
                }
                return Ok((state.generation, Some(state.index.clone())));
            }
            let config = IndexConfig::from_args(
                &project_path,
                roots,
                file_types,
                ignored_dirs,
                ignored_suffixes,
            );
            let mut state = ProjectIndexState::new(config);
            state.ensure_watcher();
            let generation = state.rebuild(None)?;
            let snapshot = state.index.clone();
            map.insert(key, state);
            Ok((generation, Some(snapshot)))
        })
        .map_err(error)?;
    let py_dict = match maybe_snapshot {
        Some(snapshot) => Some(index_to_py(py, &snapshot)?),
        None => None,
    };
    Ok((generation, py_dict))
}

/// Stop the watcher and clear cached native code index state for one or all projects.
///
/// @implements COM-3100
#[pyfunction(name = "clear_code_index_native")]
#[pyo3(signature=(project_path=None))]
pub(crate) fn clear_code_index_native(
    py: Python<'_>,
    project_path: Option<String>,
) -> PyResult<()> {
    py.detach(move || {
        let mut map = project_indexes().lock().map_err(|e| e.to_string())?;
        match project_path {
            Some(path) => {
                let key = canonical_or_owned(Path::new(&path))
                    .to_string_lossy()
                    .into_owned();
                map.remove(&key);
            }
            None => map.clear(),
        }
        Ok::<_, String>(())
    })
    .map_err(error)
}
