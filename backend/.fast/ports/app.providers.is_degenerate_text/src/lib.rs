use pyo3::prelude::*;

/// Python's `str.isspace()` / `re` `\s` set for unicode strings: Rust's
/// `char::is_whitespace` matches the Unicode White_Space property, Python also
/// counts the four ASCII information separators U+001C..U+001F.
#[inline]
fn py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

/// Same as `re.sub(r"\s+", "", text)`.
#[inline]
fn squeeze(text: &str) -> Vec<char> {
    let mut out: Vec<char> = Vec::with_capacity(text.len());
    for c in text.chars() {
        if !py_space(c) {
            out.push(c);
        }
    }
    out
}

/// `(.{1,4}?)(?:\s*\1){4,}` on whitespace-free text: leftmost start wins,
/// shortest unit first, then the greedy `{4,}` extends the match as far as it
/// can. Returns the matched character count.
fn repeat_match_len(s: &[char]) -> Option<usize> {
    let n = s.len();
    let mut i = 0usize;
    while i + 5 <= n {
        for p in 1..=4usize {
            if i + 5 * p > n {
                break;
            }
            let unit = &s[i..i + p];
            let mut reps = 1usize;
            while i + (reps + 1) * p <= n
                && &s[i + reps * p..i + (reps + 1) * p] == unit
            {
                reps += 1;
            }
            if reps >= 5 {
                return Some(reps * p);
            }
        }
        i += 1;
    }
    None
}

#[pyfunction]
#[pyo3(signature = (text, min_cover = 0.5))]
fn is_degenerate_text(text: Option<&str>, min_cover: f64) -> PyResult<bool> {
    let text = text.unwrap_or("");
    if text.is_empty() {
        return Ok(false);
    }
    let clean = squeeze(text);
    if clean.len() < 20 {
        return Ok(false);
    }
    match repeat_match_len(&clean) {
        Some(len) => Ok((len as f64) >= (clean.len() as f64) * min_cover),
        None => Ok(false),
    }
}

#[pymodule]
fn fa_app_providers_is_degenerate_text(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(is_degenerate_text, m)?)?;
    Ok(())
}
