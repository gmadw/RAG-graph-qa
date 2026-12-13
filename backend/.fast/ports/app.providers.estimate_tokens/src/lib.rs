use pyo3::prelude::*;

/// Python's `round()` on a float: correct rounding, ties to even.
#[inline]
fn py_round(x: f64) -> i64 {
    let floor = x.floor();
    let diff = x - floor;
    let out = if diff < 0.5 {
        floor
    } else if diff > 0.5 {
        floor + 1.0
    } else if (floor as i64) % 2 == 0 {
        floor
    } else {
        floor + 1.0
    };
    out as i64
}

#[pyfunction]
fn estimate_tokens(text: Option<&str>) -> PyResult<i64> {
    let text = match text {
        Some(t) if !t.is_empty() => t,
        _ => return Ok(0),
    };
    let mut cjk: i64 = 0;
    let mut chars: i64 = 0;
    for c in text.chars() {
        chars += 1;
        let u = c as u32;
        if (0x3400..=0x9fff).contains(&u) {
            cjk += 1;
        }
    }
    let est = py_round(cjk as f64 + (chars - cjk) as f64 / 4.0);
    Ok(est.max(1))
}

#[pymodule]
fn fa_app_providers_estimate_tokens(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(estimate_tokens, m)?)?;
    Ok(())
}
