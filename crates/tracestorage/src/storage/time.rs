//! Epoch milliseconds plus an interned formatting/submillisecond shape.
use super::*;
use chrono::{FixedOffset, Timelike};
/// Exact threshold for comparing fixed-width canonical timestamps to a lexical
/// bound. Timezone suffixes remain text; their offsets must not shift this clock.
pub(crate) fn lexical_bound(bound: &str, lower: bool) -> Option<i64> {
    let prefix = bound.get(..19)?;
    let date = chrono::NaiveDateTime::parse_from_str(prefix, "%Y-%m-%dT%H:%M:%S").ok()?;
    if date.nanosecond() != 0 || date.format("%Y-%m-%dT%H:%M:%S").to_string() != prefix {
        return None;
    }
    let mut left = 0;
    let mut right = 1000;
    while left < right {
        let mid = (left + right) / 2;
        let sample = format!("{prefix}.{mid:03}Z");
        if if lower {
            sample.as_str() < bound
        } else {
            sample.as_str() <= bound
        } {
            left = mid + 1;
        } else {
            right = mid;
        }
    }
    date.and_utc()
        .timestamp_millis()
        .checked_add(if lower { left } else { left - 1 })
}
pub(crate) fn shape(ts: &str) -> Option<(i64, i64)> {
    let dt = DateTime::parse_from_rfc3339(ts).ok()?;
    let offset = dt.offset().local_minus_utc();
    if offset % 60 != 0 {
        return None;
    }
    let zone = if ts.ends_with('Z') { 0i64 } else { 1 };
    let before_zone = if zone == 0 {
        &ts[..ts.len() - 1]
    } else {
        &ts[..ts.len().checked_sub(6)?]
    };
    let precision = before_zone.rsplit_once('.').map_or(0, |(_, v)| v.len());
    if precision > 9 {
        return None;
    }
    let sub = (dt.nanosecond() % 1_000_000) as i64;
    let id =
        1 + sub + ((precision as i64) << 20) + (((offset / 60 + 2048) as i64) << 24) + (zone << 36);
    let ms = dt.timestamp_millis();
    if format(ms, id)? != ts {
        return None;
    }
    Some((ms, id))
}
pub(crate) fn format(ms: i64, id: i64) -> Option<String> {
    if id == 34362884097 && (0..=253402300799999).contains(&ms) {
        return Some(
            DateTime::from_timestamp_millis(ms)?
                .to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
        );
    }
    if id <= 0 {
        return None;
    }
    let code = id - 1;
    let sub = code & ((1 << 20) - 1);
    let precision = (code >> 20) & 15;
    let offset = (((code >> 24) & 4095) - 2048) * 60;
    let zone = (code >> 36) & 1;
    let dt =
        DateTime::from_timestamp_millis(ms)?.with_timezone(&FixedOffset::east_opt(offset as i32)?);
    let mut out = dt.format("%Y-%m-%dT%H:%M:%S").to_string();
    if precision > 0 {
        let nanos = dt.nanosecond() as i64 + sub;
        out.push('.');
        out.push_str(&format!("{nanos:09}")[..precision as usize]);
    }
    if zone == 0 {
        out.push('Z')
    } else {
        out.push_str(&dt.format("%:z").to_string())
    }
    Some(out)
}
impl Store {
    pub fn timestamp_text(&mut self, ms: i64, id: i64) -> Result<String> {
        if let Some(v) = format(ms, id) {
            Ok(v)
        } else {
            self.text("timestamps", id)
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lexical_thresholds_equal_string_comparisons_across_suffixes() {
        let base = epoch("2026-10-18T13:00:00.000Z");
        for suffix in [
            "Z",
            "+00:00",
            "+03:00",
            ".000Z",
            ".000+00:00",
            ".123456Z",
            ".123-03:00",
            ".999999Z",
            "",
        ] {
            let bound = format!("2026-10-18T13:00:00{suffix}");
            let low = lexical_bound(&bound, true).unwrap();
            let high = lexical_bound(&bound, false).unwrap();
            for ms in base - 2..=base + 1002 {
                let ts = format(ms, 34362884097).unwrap();
                assert_eq!(ts >= bound, ms >= low, "{bound} lower");
                assert_eq!(ts <= bound, ms <= high, "{bound} upper");
            }
        }
        assert!(lexical_bound("malformed", true).is_none());
    }
    #[test]
    fn exact_formatting_and_submillisecond_times() {
        for s in [
            "2026-10-18T14:00:00.123Z",
            "2026-10-18T14:00:00.123456+00:00",
            "2026-10-18T14:00:00.000000001-03:00",
            "2026-10-18T14:00:00+03:00",
        ] {
            let (ms, id) = shape(s).unwrap();
            assert_eq!(format(ms, id).unwrap(), s);
        }
        assert!(shape("legacy-invalid").is_none());
    }
}
