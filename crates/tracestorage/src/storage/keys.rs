//! Borrowed scalar expressions over relational rows. Unknowns use the full interpreter.
use super::*;
#[derive(Clone)]
enum Field {
    Task,
    Plan,
    Role,
    Kind,
    Timestamp,
    Run,
}
enum Text {
    Literal(Option<String>),
    Field(Field),
    Str(Box<Text>),
    And(Vec<Text>),
    Or(Vec<Text>),
    If(Box<Pred>, Box<Text>, Box<Text>),
    Split(Box<Text>, String, usize),
    Unknown,
}
enum Pred {
    Literal(bool),
    Text(Box<Text>),
    And(Vec<Pred>),
    Or(Vec<Pred>),
    Not(Box<Pred>),
    Eq(Text, Text),
    Contains(Text, Text),
    Starts(Text, Text),
}
struct Input<'a, 's> {
    row: &'a rusqlite::Row<'s>,
}
impl Input<'_, '_> {
    fn field(&self, f: &Field) -> Option<Option<&str>> {
        let (column, bit) = match f {
            Field::Task => (4, 0),
            Field::Plan => (5, 1),
            Field::Role => (6, 2),
            Field::Kind => (7, 2),
            Field::Timestamp => (9, 1),
            Field::Run => (10, 3),
        };
        if matches!(f, Field::Task | Field::Plan | Field::Role) {
            if self.row.get::<_, i64>(2).ok()? != Family::Task as i64 {
                return None;
            }
            if let rusqlite::types::ValueRef::Text(b) = self.row.get_ref(column).ok()? {
                return Some(Some(std::str::from_utf8(b).ok()?));
            }
            let fields = self.row.get_ref(3).ok()?.as_blob().ok()?;
            if ![16, 24].contains(&fields.len()) {
                return None;
            }
            let present = u64::from_le_bytes(fields[..8].try_into().ok()?);
            let null = u64::from_le_bytes(fields[8..16].try_into().ok()?);
            if present & (1 << bit) != 0 {
                return if null & (1 << bit) != 0 {
                    Some(None)
                } else {
                    None
                };
            }
            if fields.len() == 24 {
                let raw = u64::from_le_bytes(fields[16..24].try_into().ok()?);
                if raw & (1 << bit) == 0 {
                    return Some(None);
                }
            }
            None
        } else {
            if matches!(f, Field::Run) {
                if self.row.get::<_, i64>(8).ok()? & (1 << bit) == 0 {
                    return Some(None);
                }
                return match self.row.get_ref(column).ok()? {
                    rusqlite::types::ValueRef::Null => Some(None),
                    rusqlite::types::ValueRef::Text(value) => {
                        Some(Some(std::str::from_utf8(value).ok()?))
                    }
                    _ => None,
                };
            }
            if self.row.get::<_, i64>(8).ok()? & (1 << bit) == 0 {
                return None;
            }
            Some(Some(self.row.get_ref(column).ok()?.as_str().ok()?))
        }
    }
}
impl Text {
    fn parse(v: &Value, d: usize) -> Self {
        if d > 32 {
            return Self::Unknown;
        }
        if let Some(s) = v.as_str() {
            return Self::Literal(Some(s.into()));
        }
        if v.is_null() {
            return Self::Literal(None);
        }
        let Some(o) = v.as_object().filter(|o| o.len() == 1) else {
            return Self::Unknown;
        };
        let (op, a) = o.iter().next().unwrap();
        let text = |v: &Value| Self::parse(v, d + 1);
        match op.as_str() {
            "literal" => {
                if a.is_string() || a.is_null() {
                    text(a)
                } else {
                    Self::Unknown
                }
            }
            "field" => match a.as_str() {
                Some("payload.task_id") => Self::Field(Field::Task),
                Some("payload.plan_id") => Self::Field(Field::Plan),
                Some("payload.role") => Self::Field(Field::Role),
                Some("kind") => Self::Field(Field::Kind),
                Some("ts") => Self::Field(Field::Timestamp),
                Some("run_id") => Self::Field(Field::Run),
                _ => Self::Unknown,
            },
            "str" => Self::Str(Box::new(text(a))),
            "and" | "or" => {
                if let Some(a) = a.as_array() {
                    let a = a.iter().map(text).collect();
                    if op == "and" {
                        Self::And(a)
                    } else {
                        Self::Or(a)
                    }
                } else {
                    Self::Unknown
                }
            }
            "if" => {
                if let Some(a) = a.as_array().filter(|a| a.len() == 3) {
                    Self::If(
                        Box::new(Pred::parse(&a[0], d + 1)),
                        Box::new(text(&a[1])),
                        Box::new(text(&a[2])),
                    )
                } else {
                    Self::Unknown
                }
            }
            "split" => {
                if let Some(a) = a.as_array().filter(|a| a.len() == 3) {
                    if let (Some(s), Some(n)) =
                        (a[1].as_str().filter(|s| !s.is_empty()), a[2].as_u64())
                    {
                        Self::Split(Box::new(text(&a[0])), s.into(), n as usize)
                    } else {
                        Self::Unknown
                    }
                } else {
                    Self::Unknown
                }
            }
            _ => Self::Unknown,
        }
    }
    fn potential(&self) -> bool {
        match self {
            Self::Unknown => false,
            Self::Str(v) | Self::Split(v, _, _) => v.potential(),
            Self::And(v) | Self::Or(v) => v.first().is_none_or(Self::potential),
            Self::If(c, l, r) => c.potential() && (l.potential() || r.potential()),
            _ => true,
        }
    }
    fn columns(&self) -> u8 {
        match self {
            Self::Field(f) => match f {
                Field::Task => 1,
                Field::Plan => 2,
                Field::Role => 4,
                Field::Kind => 8,
                Field::Timestamp => 16,
                Field::Run => 32,
            },
            Self::Str(v) | Self::Split(v, _, _) => v.columns(),
            Self::And(v) | Self::Or(v) => v.iter().fold(0, |a, v| a | v.columns()),
            Self::If(c, l, r) => c.columns() | l.columns() | r.columns(),
            _ => 0,
        }
    }
    fn eval<'a>(&'a self, row: &'a Input<'_, '_>) -> Option<Option<&'a str>> {
        match self {
            Self::Unknown => None,
            Self::Literal(v) => Some(v.as_deref()),
            Self::Field(f) => row.field(f),
            Self::Str(v) => Some(Some(v.eval(row)?.unwrap_or("None"))),
            Self::And(v) | Self::Or(v) => {
                let mut out = None;
                for v in v {
                    out = v.eval(row)?;
                    if out.is_some_and(|v| !v.is_empty()) == matches!(self, Self::Or(_)) {
                        break;
                    }
                }
                Some(out)
            }
            Self::If(c, l, r) => {
                if c.eval(row)? {
                    l.eval(row)
                } else {
                    r.eval(row)
                }
            }
            Self::Split(v, sep, n) => Some(v.eval(row)??.splitn(2, sep).nth(*n)),
        }
    }
}
impl Pred {
    fn parse(v: &Value, d: usize) -> Self {
        if d > 32 {
            return Self::Text(Box::new(Text::Unknown));
        }
        if let Some(b) = v.as_bool() {
            return Self::Literal(b);
        }
        if let Some(o) = v.as_object().filter(|o| o.len() == 1) {
            let (op, a) = o.iter().next().unwrap();
            if ["and", "or"].contains(&op.as_str())
                && let Some(a) = a.as_array()
            {
                let a = a.iter().map(|v| Self::parse(v, d + 1)).collect();
                return if op == "and" {
                    Self::And(a)
                } else {
                    Self::Or(a)
                };
            }
            if op == "not" {
                return Self::Not(Box::new(Self::parse(a, d + 1)));
            }
            if ["eq", "contains", "starts"].contains(&op.as_str())
                && let Some(a) = a.as_array().filter(|a| a.len() == 2)
            {
                let l = Text::parse(&a[0], d + 1);
                let r = Text::parse(&a[1], d + 1);
                return match op.as_str() {
                    "eq" => Self::Eq(l, r),
                    "contains" => Self::Contains(l, r),
                    _ => Self::Starts(l, r),
                };
            }
        }
        Self::Text(Box::new(Text::parse(v, d + 1)))
    }
    fn constant(&self) -> Option<bool> {
        match self {
            Self::Literal(v) => Some(*v),
            Self::Not(v) => v.constant().map(|v| !v),
            Self::And(v) | Self::Or(v) => {
                let mut out = false;
                for v in v {
                    out = v.constant()?;
                    if out == matches!(self, Self::Or(_)) {
                        break;
                    }
                }
                Some(out)
            }
            _ => None,
        }
    }
    fn potential(&self) -> bool {
        match self {
            Self::Literal(_) => true,
            Self::Text(v) => v.potential(),
            Self::And(v) | Self::Or(v) => v.first().is_none_or(Self::potential),
            Self::Not(v) => v.potential(),
            Self::Eq(l, r) | Self::Contains(l, r) | Self::Starts(l, r) => {
                l.potential() && r.potential()
            }
        }
    }
    fn columns(&self) -> u8 {
        match self {
            Self::Literal(_) => 0,
            Self::Text(v) => v.columns(),
            Self::Not(v) => v.columns(),
            Self::And(v) | Self::Or(v) => v.iter().fold(0, |a, v| a | v.columns()),
            Self::Eq(l, r) | Self::Contains(l, r) | Self::Starts(l, r) => l.columns() | r.columns(),
        }
    }
    fn eval(&self, row: &Input<'_, '_>) -> Option<bool> {
        match self {
            Self::Literal(v) => Some(*v),
            Self::Text(v) => Some(v.eval(row)?.is_some_and(|s| !s.is_empty())),
            Self::Not(v) => Some(!v.eval(row)?),
            Self::And(v) | Self::Or(v) => {
                let mut out = false;
                for v in v {
                    out = v.eval(row)?;
                    if out == matches!(self, Self::Or(_)) {
                        break;
                    }
                }
                Some(out)
            }
            Self::Eq(l, r) => Some(l.eval(row)? == r.eval(row)?),
            Self::Contains(l, r) => {
                let l = l.eval(row)?;
                let r = r.eval(row)?;
                Some(if let Some(l) = l {
                    l.contains(r?)
                } else {
                    false
                })
            }
            Self::Starts(l, r) => Some(l.eval(row)??.starts_with(r.eval(row)??)),
        }
    }
}

fn quoted(value: &str) -> Option<String> {
    if value.contains('\0') {
        None
    } else {
        Some(format!("'{}'", value.replace('\'', "''")))
    }
}
fn bounded(value: String) -> Option<String> {
    (value.len() <= 8192).then_some(value)
}
impl Text {
    fn nonnull(&self) -> bool {
        match self {
            Self::Literal(v) => v.is_some(),
            Self::Field(Field::Kind | Field::Timestamp) | Self::Str(_) => true,
            Self::Or(v) => v.last().is_some_and(Self::nonnull),
            Self::And(v) => !v.is_empty() && v.iter().all(Self::nonnull),
            Self::If(_, l, r) => l.nonnull() && r.nonnull(),
            _ => false,
        }
    }
    fn safe(&self) -> bool {
        match self {
            Self::Unknown => false,
            Self::Literal(_) | Self::Field(_) => true,
            Self::Str(v) => v.safe(),
            Self::And(v) | Self::Or(v) => v.iter().all(Self::safe),
            Self::If(c, l, r) => c.safe() && l.safe() && r.safe(),
            Self::Split(v, _, _) => v.safe() && v.nonnull(),
        }
    }
    fn sql_value(&self, d: usize) -> Option<String> {
        if d > 10 {
            return None;
        }
        bounded(match self {
            Self::Literal(Some(s)) => quoted(s)?,
            Self::Literal(None) => "NULL".into(),
            Self::Field(f) => match f {
                Field::Task => "task_name.value",
                Field::Plan => "plan_name.value",
                Field::Role => "role_name.value",
                Field::Kind => "k.name",
                Field::Timestamp => "trace_ts(e.ts_ms,e.ts_id,stamp.exact)",
                Field::Run => "root_run.name",
            }
            .into(),
            Self::Str(v) => format!("COALESCE(({}),'None')", v.sql_value(d + 1)?),
            Self::And(v) | Self::Or(v) => {
                let mut args = v.iter();
                let mut value = if let Some(first) = args.next() {
                    first.sql_value(d + 1)?
                } else {
                    "NULL".into()
                };
                for next in args {
                    let right = next.sql_value(d + 1)?;
                    let truth = format!("COALESCE(({value})<>'',0)");
                    let stop = if matches!(self, Self::Or(_)) {
                        truth
                    } else {
                        format!("NOT ({truth})")
                    };
                    value = bounded(format!(
                        "CASE WHEN ({stop}) THEN ({value}) ELSE ({right}) END"
                    ))?;
                }
                value
            }
            _ => return None,
        })
    }
    fn maybe_true(&self, d: usize) -> Option<String> {
        if d > 12 {
            return None;
        }
        if let Some(value) = self.sql_value(d) {
            return bounded(format!("COALESCE(({value})<>'',0)"));
        }
        bounded(match self {
            Self::Split(v, _, _) => v.maybe_true(d + 1)?,
            Self::If(c, l, r) => {
                let left = l.maybe_true(d + 1)?;
                let right = r.maybe_true(d + 1)?;
                if let Some(cond) = c.sql_exact(d + 1) {
                    format!("CASE WHEN ({cond}) THEN ({left}) ELSE ({right}) END")
                } else {
                    format!("(({left}) OR ({right}))")
                }
            }
            _ => return None,
        })
    }
}
impl Pred {
    fn safe(&self) -> bool {
        match self {
            Self::Literal(_) => true,
            Self::Text(v) => v.safe(),
            Self::And(v) | Self::Or(v) => v.iter().all(Self::safe),
            Self::Not(v) => v.safe(),
            Self::Eq(l, r) => l.safe() && r.safe(),
            Self::Contains(l, r) => l.safe() && r.safe() && r.nonnull(),
            Self::Starts(l, r) => l.safe() && r.safe() && l.nonnull() && r.nonnull(),
        }
    }
    fn sql_exact(&self, d: usize) -> Option<String> {
        if d > 12 {
            return None;
        }
        bounded(match self {
            Self::Literal(v) => if *v { "1" } else { "0" }.into(),
            Self::Text(v) => format!("COALESCE(({})<>'',0)", v.sql_value(d + 1)?),
            Self::Not(v) => format!("NOT ({})", v.sql_exact(d + 1)?),
            Self::And(v) | Self::Or(v) => {
                let parts = v
                    .iter()
                    .map(|v| v.sql_exact(d + 1).map(|s| format!("({s})")))
                    .collect::<Option<Vec<_>>>()?;
                if parts.is_empty() {
                    "0".into()
                } else {
                    parts.join(if matches!(self, Self::And(_)) {
                        " AND "
                    } else {
                        " OR "
                    })
                }
            }
            Self::Eq(l, r) => format!("({}) IS ({})", l.sql_value(d + 1)?, r.sql_value(d + 1)?),
            Self::Contains(l, r) | Self::Starts(l, r) => format!(
                "COALESCE(instr(({}),({})){}{},0)",
                l.sql_value(d + 1)?,
                r.sql_value(d + 1)?,
                if matches!(self, Self::Starts(..)) {
                    "="
                } else {
                    ">"
                },
                if matches!(self, Self::Starts(..)) {
                    1
                } else {
                    0
                }
            ),
        })
    }
}

pub(crate) struct Plan {
    sql: String,
    covering_sql: Option<String>,
    keys: Vec<Text>,
    filter: Pred,
    same: bool,
}
pub(crate) type Computed = (Vec<(usize, i64, Value)>, Vec<usize>);
impl Plan {
    pub fn compile(keys: &[Value], filter: Option<&Value>) -> Option<Self> {
        let same = keys.len() == 1 && filter == Some(&keys[0]);
        let keys = keys.iter().map(|v| Text::parse(v, 0)).collect::<Vec<_>>();
        let filter = filter
            .map(|v| Pred::parse(v, 0))
            .unwrap_or(Pred::Literal(true));
        if !filter.potential()
            || (!keys.iter().all(Text::potential) && filter.constant() != Some(false))
        {
            return None;
        }
        let columns = keys
            .iter()
            .fold(filter.columns(), |a, key| a | key.columns());
        let mut joins = String::new();
        let fields = if columns & 7 != 0 {
            joins.push_str(" LEFT JOIN task_events t ON t.event=e.id");
            "t.fields"
        } else {
            "NULL"
        };
        let mut names = ["NULL"; 3];
        for (n, field) in ["task", "plan", "role"].into_iter().enumerate() {
            if columns & (1 << n) != 0 {
                joins.push_str(&format!(
                    " LEFT JOIN strings {field}_name ON {field}_name.id=t.{field}"
                ));
                names[n] = match n {
                    0 => "task_name.value",
                    1 => "plan_name.value",
                    _ => "role_name.value",
                };
            }
        }
        let ts = if columns & 16 != 0 {
            joins.push_str(" LEFT JOIN timestamps stamp ON stamp.id=e.ts_id");
            "trace_ts(e.ts_ms,e.ts_id,stamp.exact)"
        } else {
            "NULL"
        };
        let kind = if columns & 8 != 0 { "k.name" } else { "NULL" };
        let run = if columns & 32 != 0 {
            joins.push_str(" LEFT JOIN runs root_run ON root_run.id=e.run_id");
            "COALESCE(trace_inline_id(e.run_id),root_run.name)"
        } else {
            "NULL"
        };
        let [task, plan, role] = names;
        let prefilter = if same && columns & 7 != 0 && keys[0].safe() {
            keys[0]
                .maybe_true(0)
                .map(|truth| {
                    let mut allowed = format!(
                        "k.family<>2 OR NOT trace_known_fields(t.fields,{})",
                        columns & 7
                    );
                    for (bit, name) in [
                        (1, "task_name.value"),
                        (2, "plan_name.value"),
                        (4, "role_name.value"),
                    ] {
                        if columns & bit != 0 {
                            allowed.push_str(&format!(" OR COALESCE(instr({name},char(0)),0)>0"));
                        }
                    }
                    format!(" WHERE ({allowed}) OR ({truth})")
                })
                .unwrap_or_default()
        } else {
            String::new()
        };
        let envelope = if columns & 56 == 0 { "0" } else { "e.envelope" };
        let sql = format!(
            "SELECT j.key,e.seq,k.family,{fields},{task},{plan},{role},{kind},{envelope},{ts},{run} FROM json_each(?) j CROSS JOIN events e ON e.id=j.value AND e.stream=0 CROSS JOIN kinds k ON k.id=e.kind{joins}{prefilter}"
        );
        let covering_sql = (columns & 56 == 0).then(|| {
            sql.replacen(
                "events e ON",
                "events e INDEXED BY journal_key_headers ON",
                1,
            )
        });
        Some(Self {
            sql,
            covering_sql,
            keys,
            filter,
            same,
        })
    }
    pub fn read(&self, store: &Store, ids: &[i64]) -> Result<Computed> {
        let started = std::time::Instant::now();
        let sql = if let Some(covering) = &self.covering_sql {
            let present: bool = store
                .conn
                .cached_query_row(
                    "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='journal_key_headers')",
                    [],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if present { covering } else { &self.sql }
        } else {
            &self.sql
        };
        let mut stmt = store.conn.prepare_cached(sql).map_err(err)?;
        let mut rows = stmt
            .query([serde_json::to_string(ids).map_err(err)?])
            .map_err(err)?;
        let mut values = Vec::new();
        let mut fallback = Vec::new();
        while let Some(row) = rows.next().map_err(err)? {
            let position = row.get(0).map_err(err)?;
            let input = Input { row };
            let key = if self.same {
                match self.keys[0].eval(&input) {
                    Some(Some(v)) if !v.is_empty() => vec![Value::String(v.into())],
                    Some(_) => continue,
                    None => {
                        fallback.push(position);
                        continue;
                    }
                }
            } else {
                match self.filter.eval(&input) {
                    Some(true) => {}
                    Some(false) => continue,
                    None => {
                        fallback.push(position);
                        continue;
                    }
                }
                let key = self
                    .keys
                    .iter()
                    .map(|v| {
                        v.eval(&input)
                            .map(|v| v.map(|s| Value::String(s.into())).unwrap_or(Value::Null))
                    })
                    .collect::<Option<Vec<_>>>();
                let Some(key) = key else {
                    fallback.push(position);
                    continue;
                };
                key
            };
            values.push((position, row.get(1).map_err(err)?, Value::Array(key)));
        }
        if std::env::var_os("SE_CORE_KEY_PROFILE").is_some() {
            eprintln!(
                "KEY_PAGE rows={} matches={} fallback={} ms={:.3}",
                ids.len(),
                values.len(),
                fallback.len(),
                started.elapsed().as_secs_f64() * 1000.
            );
        }
        Ok((values, fallback))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sql_keys_match_interpreter_for_conditional_raw_null_unicode_and_nul_values() {
        let root =
            std::env::temp_dir().join(format!("trace-key-plan-{}", crate::next_generation()));
        let mut store = Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        store.classifications.insert(
            "task/queued".into(),
            Kind {
                class: Class::Domain,
                family: Family::Task,
            },
        );
        for (n, task) in [
            json!(""),
            json!("::"),
            json!("P::"),
            json!("::T"),
            json!("P::T::U"),
            json!("\u{41f}\u{440}::\u{422}"),
            json!("A\0B::C"),
            json!(null),
            json!(42),
            json!(true),
            json!({}),
            json!([]),
        ]
        .into_iter()
        .enumerate()
        {
            let mut payload = json!({"task_id":task});
            if n % 2 == 0 {
                payload["plan_id"] = json!("fallback");
            }
            let mut value =
                json!({"ts":Store::now(),"kind":"task/queued","elements":["E"],"payload":payload});
            match n % 4 {
                0 => value["run_id"] = json!("run\0\u{42f}"),
                1 => value["run_id"] = Value::Null,
                2 => value["run_id"] = json!(""),
                _ => {}
            }
            store.append_journal(value, "E").unwrap();
        }
        let mut index = crate::JournalIndex::open(&root).unwrap();
        let query = crate::Query {
            hot: true,
            kinds: Some(vec!["task/queued".into()]),
            ..Default::default()
        };
        let all = index.query(&query).unwrap();
        let task = json!({"str":{"or":[{"field":"payload.task_id"},""]}});
        let left = json!({"split":[task,"::",0]});
        let right = json!({"split":[task,"::",1]});
        let composite = json!({"if":[{"contains":[task,"::"]},{"if":[{"and":[left,right]},left,null]},{"if":[{"and":[{"field":"payload.plan_id"},task]},{"str":{"or":[{"field":"payload.plan_id"},""]}},null]}]});
        for (key, filter) in [
            (task.clone(), Some(task.clone())),
            (composite.clone(), Some(composite)),
            (json!({"or":[{"field":"run_id"},task]}), None),
            (json!({"split":[task,"::",3]}), None),
            (
                json!({"field":"kind"}),
                Some(json!({"eq":[task,"missing"]})),
            ),
            (
                json!({"int":"bad"}),
                Some(json!({"and":[false,{"int":"also bad"}]})),
            ),
        ] {
            let recipe: crate::answer::Recipe =
                serde_json::from_value(json!({"op":"latest","keys":[key],"filter":filter}))
                    .unwrap();
            let plan = Plan::compile(&recipe.keys, recipe.filter.as_ref())
                .expect("supported conditional plan");
            let mut fields = crate::fields::Fields::expressions(
                &json!({"keys":recipe.keys,"filter":recipe.filter}),
                "field",
            );
            fields.add("seq");
            let mut cursor = index.cursor(&query).unwrap();
            let actual = cursor
                .computed_keys(0, cursor.len(), &plan, &recipe, &fields)
                .unwrap();
            let mut expected = Vec::new();
            for (position, event) in all.iter().enumerate() {
                let row = event.value().unwrap();
                if let Some(filter) = &recipe.filter
                    && !crate::answer::truth(&crate::answer::eval(filter, &row).unwrap())
                {
                    continue;
                }
                expected.push((
                    position,
                    event.seq,
                    Value::Array(
                        recipe
                            .keys
                            .iter()
                            .map(|e| crate::answer::eval(e, &row).unwrap())
                            .collect(),
                    ),
                ));
            }
            assert_eq!(actual, expected, "key={key}, filter={filter:?}");
        }
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
