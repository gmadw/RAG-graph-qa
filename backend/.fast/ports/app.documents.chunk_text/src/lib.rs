use pyo3::prelude::*;

#[inline]
fn is_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

fn strip_chars(v: &[char]) -> &[char] {
    let mut a = 0usize;
    let mut b = v.len();
    while a < b && is_space(v[a]) {
        a += 1;
    }
    while b > a && is_space(v[b - 1]) {
        b -= 1;
    }
    &v[a..b]
}

fn py_slice_head(v: &[char], end: i64) -> &[char] {
    if end >= 0 {
        &v[..(end as usize).min(v.len())]
    } else {
        let drop = (-end) as usize;
        &v[..v.len().saturating_sub(drop)]
    }
}

fn py_slice_tail(v: &[char], start: i64) -> &[char] {
    if start >= 0 {
        &v[(start as usize).min(v.len())..]
    } else {
        let drop = (-start) as usize;
        &v[v.len().saturating_sub(drop)..]
    }
}

fn split_sentences(text: &[char]) -> Vec<&[char]> {
    let mut out: Vec<&[char]> = Vec::new();
    let mut start = 0usize;
    for (i, c) in text.iter().enumerate() {
        if matches!(c, '。' | '！' | '？' | '!' | '?' | '；' | ';' | '\n') {
            out.push(&text[start..=i]);
            start = i + 1;
        }
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

fn split_long(text: &[char], target: i64) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur: Vec<char> = Vec::new();
    for sent in split_sentences(text) {
        if strip_chars(sent).is_empty() {
            continue;
        }
        if (cur.len() as i64 + sent.len() as i64) <= target {
            cur.extend_from_slice(sent);
        } else {
            let body = strip_chars(&cur);
            if !body.is_empty() {
                out.push(body.iter().collect());
            }
            let mut rest: Vec<char> = sent.to_vec();
            while (rest.len() as i64) > target {
                let head = strip_chars(py_slice_head(&rest, target));
                out.push(head.iter().collect());
                rest = py_slice_tail(&rest, target - 60).to_vec();
            }
            cur = rest;
        }
    }
    let tail = strip_chars(&cur);
    if !tail.is_empty() {
        out.push(tail.iter().collect());
    }
    out
}

fn chunk_impl(text: &str, target: i64) -> Vec<String> {
    // re.sub(r"[ \t]+", " ", text)
    let mut squeezed: Vec<char> = Vec::with_capacity(text.len());
    let mut prev_blank = false;
    for c in text.chars() {
        if c == ' ' || c == '\t' {
            if !prev_blank {
                squeezed.push(' ');
            }
            prev_blank = true;
        } else {
            squeezed.push(c);
            prev_blank = false;
        }
    }

    // re.sub(r"\n{3,}", "\n\n", text).strip()
    let mut collapsed: Vec<char> = Vec::with_capacity(squeezed.len());
    let mut run = 0usize;
    for c in squeezed {
        if c == '\n' {
            run += 1;
            if run <= 2 {
                collapsed.push(c);
            }
        } else {
            run = 0;
            collapsed.push(c);
        }
    }
    let body = strip_chars(&collapsed);
    if body.is_empty() {
        return Vec::new();
    }

    // _PARA_SPLIT = \n\s*\n  (greedy \s* backtracks to the last newline in the run)
    let n = body.len();
    let mut paras: Vec<&[char]> = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < n {
        if body[i] == '\n' {
            let mut j = i + 1;
            while j < n && is_space(body[j]) {
                j += 1;
            }
            let mut last_nl = None;
            let mut k = j;
            while k > i + 1 {
                k -= 1;
                if body[k] == '\n' {
                    last_nl = Some(k);
                    break;
                }
            }
            if let Some(k) = last_nl {
                paras.push(strip_chars(&body[start..i]));
                start = k + 1;
                i = k + 1;
                continue;
            }
        }
        i += 1;
    }
    paras.push(strip_chars(&body[start..]));

    let mut chunks: Vec<String> = Vec::new();
    let mut cur: Vec<char> = Vec::new();
    for p in paras {
        if p.is_empty() {
            continue;
        }
        if (cur.len() as i64) + (p.len() as i64) + 2 <= target {
            if !cur.is_empty() {
                cur.push('\n');
                cur.push('\n');
            }
            cur.extend_from_slice(p);
        } else if (p.len() as f64) <= (target as f64) * 1.6 {
            if !cur.is_empty() {
                chunks.push(cur.iter().collect());
            }
            cur = p.to_vec();
        } else {
            if !cur.is_empty() {
                chunks.push(cur.iter().collect());
                cur.clear();
            }
            chunks.extend(split_long(p, target));
        }
    }
    if !cur.is_empty() {
        chunks.push(cur.iter().collect());
    }
    chunks
}

#[pyfunction]
#[pyo3(signature = (text, target = 500, overlap_reserved = true))]
fn chunk_text(text: &str, target: i64, overlap_reserved: bool) -> PyResult<Vec<String>> {
    let _ = overlap_reserved;
    Ok(chunk_impl(text, target))
}

#[pymodule]
fn fa_app_documents_chunk_text(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chunk_text, m)?)?;
    Ok(())
}
