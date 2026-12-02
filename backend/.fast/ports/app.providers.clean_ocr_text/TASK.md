# Port `app.providers.clean_ocr_text` to Rust

You're in a Rust crate fast-anything generated for this: `D:\AI\RAG-graph-qa\backend\.fast\ports\app.providers.clean_ocr_text`.
Write `clean_ocr_text` in `src/lib.rs` so it behaves **exactly** like the Python below, and runs fast.
Only edit files in this folder. Don't touch the Python project.

## The original (app/providers.py:972)

```python
def clean_ocr_text(text: str) -> str:
    """OCR 后处理统一入口：剥版面标记 → 拆 LaTeX 幻觉 → 剪复读幻觉 → 收尾空白。"""
    text = _strip_layout_tags(text)
    if "\\text{" in text or "$" in text:
        text = _MATH_TEXT.sub(r"\1", text)
        text = _MATH_DELIM.sub(" ", text)
    text = strip_repeats(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
```

## Helpers it calls

Port these as private Rust functions in the same crate (they stay in Python for everyone else).

```python
def _strip_layout_tags(text: str) -> str:
    text = text or ""
    # 标签式输出：正常正文不可能出现 <BLOCK>text[...]<FORK> 这类 XML 式标记，命中即剥
    if _LAYOUT_BLOCK.search(text) or _LAYOUT_TAG.search(text):
        text = _LAYOUT_BLOCK.sub(" ", text)
        text = _LAYOUT_TAG.sub(" ", text)
        # 标记剥掉后每行可能只剩缩进或空行（image 块剥完为空），逐行收尾
        text = "\n".join(ln.strip() for ln in text.splitlines() if ln.strip())
    lines = text.splitlines()
    # 至少两行符合版式前缀才认为是版面模型输出，避免误伤正文里的方括号数字
    if sum(1 for ln in lines if _LAYOUT_PREFIX.match(ln)) < 2:
        return text.strip()
    out = []
    for ln in lines:
        m = _LAYOUT_PREFIX.match(ln)
        if m:
            rest = ln[m.end() :].strip()
            if rest:                       # 纯图片区域剥完为空，直接丢弃
                out.append(rest)
            continue
        out.append(ln)
    return "\n".join(out).strip()
```

```python
def strip_repeats(text: str) -> str:
    """剪掉复读幻觉片段：同一短单元连续重复 ≥10 次的区段直接删除，其余内容保留。"""
    return _REPEAT_UNIT.sub("", text or "")
```

## Real calls

fast-anything recorded 400 real calls (out of 400 while the app ran). A few:

```
clean_ocr_text("<BLOCK>image[1,2,3,4]<FORK>聖\n聖\n聖\n聖\n禮記集說序\n前聖繼天立極之道莫大於禮後聖垂\n世立敎之書亦莫先於禮禮儀三百威\n儀三千孰非精神心術之所寓故…  ->  "聖\n聖\n聖\n聖\n禮記集說序\n前聖繼天立極之道莫大於禮後聖垂\n世立敎之書亦莫先於禮禮儀三百威\n儀三千孰非…
clean_ocr_text("一\nスープ\n分去母求多疑事母質直而勿有\n若夫扶坐如尸立如齊\n齊\n齊\n禮從空使去從俗\n夫扶禮者所以定親疏決嫌疑別同異\n明是非也禮不妄說\n悅人\n人不辭費禮\n不踰節不侵侮…  ->  "一\nスープ\n分去母求多疑事母質直而勿有\n若夫扶坐如尸立如齊\n齊\n齊\n禮從空使去從俗\n夫扶禮者所以定親疏…
clean_ocr_text("辭主人肅客而入主人入門而右客\n入門而左主人就東階客就西階客\n若降等則就主人之階主人固辭然\n後客復就西階主人與客讓登主人\n先登客從之拾級聚足連步以上上\nここに\n日\n2\n莫\…  ->  "辭主人肅客而入主人入門而右客\n入門而左主人就東階客就西階客\n若降等則就主人之階主人固辭然\n後客復就西階主人與客…
clean_ocr_text("吏\n食\n似\n居\n人之\n左羹居人之右膾炙\n布\n庾\n上下\n同\n外醯\n醬處內蔥滓\n裔\n處末酒漿處右以脯\n脩置者左胔\n劒\n右末客若降等執食\n與辭主人與辭於客然後…  ->  "吏\n食\n似\n居\n人之\n左羹居人之右膾炙\n布\n庾\n上下\n同\n外醯\n醬處內蔥滓\n裔\n處末酒漿處…
clean_ocr_text("四郊多壘此卿大夫之辱也地廣大荒\n而不治此亦士之辱也\n臨喪不惰\n祭服敝則焚之祭器敝則埋之龜筴敝\n禮言\n尚君\nト\n則埋之牲次則埋之\n凡祭於公者必自徹其俎\n卒哭乃諱禮不諱嫌名…  ->  "四郊多壘此卿大夫之辱也地廣大荒\n而不治此亦士之辱也\n臨喪不惰\n祭服敝則焚之祭器敝則埋之龜筴敝\n禮言\n尚君\…
clean_ocr_text("辱士見\n現於大夫大夫拜其辱同國\n始祖見主人拜其辱君於士不答拜\n也非其臣則答拜之大夫於其臣雖\n賤必答拜之男女相答拜也\n國君春田不園澤大夫不掩羣士不取\n麤述卯\n歲凶年穀不登君膳…  ->  "辱士見\n現於大夫大夫拜其辱同國\n始祖見主人拜其辱君於士不答拜\n也非其臣則答拜之大夫於其臣雖\n賤必答拜之男女相…
clean_ocr_text("天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯…  ->  "天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見…
clean_ocr_text("1\n禮言\n田禮下\n能御也問士之子長曰能典謁矣幼\n曰未能典謁也問庶人之子長曰能\n負薪矣幼曰未能負薪也\n問國君之富數上地以對山澤之所出\n問大夫之富曰有宰食力祭器衣服\n不假問士…  ->  "1\n禮言\n田禮下\n能御也問士之子長曰能典謁矣幼\n曰未能典謁也問庶人之子長曰能\n負薪矣幼曰未能負薪也\n問國…
```

## Rules

- Same result for every input, edge cases included: empty input, zero, negatives, NaN and infinity, non-ASCII text, very long input. verify tests these too.
- Python `str` indexes by Unicode code point: use `.chars()` (or bytes only after checking `is_ascii()`).
- Python ints don't overflow. `i64` is fine unless the recorded values are bigger.
- Float results are compared with a relative tolerance of 1e-9. Keep the same order of operations.
- Where Python raises, raise too (`PyValueError::new_err(...)`, `PyKeyError`, ...).
- Make it fast: no needless allocation or cloning, borrow inputs, `with_capacity`, fast paths for common cases.
- std only, unless a crate clearly pays off. Keep the function and module names as they are.
- Note: calls _strip_layout_tags, strip_repeats, they get ported together with it.

## Check

Run `cargo check` here. Then fast-anything builds the crate in release mode and replays all 400 recorded calls against it
(`fast-anything verify app.providers.clean_ocr_text`).
