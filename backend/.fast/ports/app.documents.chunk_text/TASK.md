# Port `app.documents.chunk_text` to Rust

You're in a Rust crate fast-anything generated for this: `D:\AI\RAG-graph-qa\backend\.fast\ports\app.documents.chunk_text`.
Write `chunk_text` in `src/lib.rs` so it behaves **exactly** like the Python below, and runs fast.
Only edit files in this folder. Don't touch the Python project.

## The original (app/documents.py:217)

```python
def chunk_text(text: str, target: int = 500, overlap_reserved: bool = True) -> list:

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    paras = [p.strip() for p in _PARA_SPLIT.split(text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 2 <= target:
            cur = f"{cur}\n\n{p}".strip()
        else:
            if len(p) <= target * 1.6:
                if cur:
                    chunks.append(cur)
                cur = p
            else:
                if cur:
                    chunks.append(cur)
                    cur = ""
                chunks.extend(_split_long(p, target))
    if cur:
        chunks.append(cur)
    return chunks
```

## Helpers it calls

Port these as private Rust functions in the same crate (they stay in Python for everyone else).

```python
def _split_long(text: str, target: int) -> list:

    out, cur = [], ""
    for sent in _SENT_SPLIT.split(text):
        if not sent.strip():
            continue
        if len(cur) + len(sent) <= target:
            cur += sent
        else:
            if cur.strip():
                out.append(cur.strip())
            while len(sent) > target:
                out.append(sent[:target].strip())
                sent = sent[target - 60:]
            cur = sent
    if cur.strip():
        out.append(cur.strip())
    return out
```

## Real calls

fast-anything recorded 400 real calls (out of 400 while the app ran). A few:

```
chunk_text("聖\n聖\n聖\n聖\n禮記集說序\n前聖繼天立極之道莫大於禮後聖垂\n世立敎之書亦莫先於禮禮儀三百威\n儀三千孰非精神心術之所寓故能與\n天地同其節四代損益世遠經殘其詳\n不可得聞矣儀禮十七篇…  ->  ["聖\n聖\n聖\n聖\n禮記集說序\n前聖繼天立極之道莫大於禮後聖垂\n世立敎之書亦莫先於禮禮儀三百威\n儀三千孰…
chunk_text("一\nスープ\n分去母求多疑事母質直而勿有\n若夫扶坐如尸立如齊\n齊\n齊\n禮從空使去從俗\n夫扶禮者所以定親疏決嫌疑別同異\n明是非也禮不妄說\n悅人\n人不辭費禮\n不踰節不侵侮不好\n…  ->  ["一\nスープ\n分去母求多疑事母質直而勿有\n若夫扶坐如尸立如齊\n齊\n齊\n禮從空使去從俗\n夫扶禮者所以定親…
chunk_text("辭主人肅客而入主人入門而右客\n入門而左主人就東階客就西階客\n若降等則就主人之階主人固辭然\n後客復就西階主人與客讓登主人\n先登客從之拾級聚足連步以上上\nここに\n日\n2\n莫\n深\n…  ->  ["辭主人肅客而入主人入門而右客\n入門而左主人就東階客就西階客\n若降等則就主人之階主人固辭然\n後客復就西階主人與…
chunk_text("吏\n食\n似\n居\n人之\n左羹居人之右膾炙\n布\n庾\n上下\n同\n外醯\n醬處內蔥滓\n裔\n處末酒漿處右以脯\n脩置者左胔\n劒\n右末客若降等執食\n與辭主人與辭於客然後客坐主人…  ->  ["吏\n食\n似\n居\n人之\n左羹居人之右膾炙\n布\n庾\n上下\n同\n外醯\n醬處內蔥滓\n裔\n處末酒漿…
chunk_text("四郊多壘此卿大夫之辱也地廣大荒\n而不治此亦士之辱也\n臨喪不惰\n祭服敝則焚之祭器敝則埋之龜筴敝\n禮言\n尚君\nト\n則埋之牲次則埋之\n凡祭於公者必自徹其俎\n卒哭乃諱禮不諱嫌名二名不偏…  ->  ["四郊多壘此卿大夫之辱也地廣大荒\n而不治此亦士之辱也\n臨喪不惰\n祭服敝則焚之祭器敝則埋之龜筴敝\n禮言\n尚君…
chunk_text("辱士見\n現於大夫大夫拜其辱同國\n始祖見主人拜其辱君於士不答拜\n也非其臣則答拜之大夫於其臣雖\n賤必答拜之男女相答拜也\n國君春田不園澤大夫不掩羣士不取\n麤述卯\n歲凶年穀不登君膳不祭肺馬…  ->  ["辱士見\n現於大夫大夫拜其辱同國\n始祖見主人拜其辱君於士不答拜\n也非其臣則答拜之大夫於其臣雖\n賤必答拜之男女…
chunk_text("天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見…  ->  ["天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n見\n見\n天子當依上而立諸侯北面而見\n…
chunk_text("1\n禮言\n田禮下\n能御也問士之子長曰能典謁矣幼\n曰未能典謁也問庶人之子長曰能\n負薪矣幼曰未能負薪也\n問國君之富數上地以對山澤之所出\n問大夫之富曰有宰食力祭器衣服\n不假問士之富以車…  ->  ["1\n禮言\n田禮下\n能御也問士之子長曰能典謁矣幼\n曰未能典謁也問庶人之子長曰能\n負薪矣幼曰未能負薪也\n問…
```

## Rules

- Same result for every input, edge cases included: empty input, zero, negatives, NaN and infinity, non-ASCII text, very long input. verify tests these too.
- Python `str` indexes by Unicode code point: use `.chars()` (or bytes only after checking `is_ascii()`).
- Python ints don't overflow. `i64` is fine unless the recorded values are bigger.
- Float results are compared with a relative tolerance of 1e-9. Keep the same order of operations.
- Where Python raises, raise too (`PyValueError::new_err(...)`, `PyKeyError`, ...).
- Make it fast: no needless allocation or cloning, borrow inputs, `with_capacity`, fast paths for common cases.
- std only, unless a crate clearly pays off. Keep the function and module names as they are.
- Note: calls _split_long, they get ported together with it.

## Check

Run `cargo check` here. Then fast-anything builds the crate in release mode and replays all 400 recorded calls against it
(`fast-anything verify app.documents.chunk_text`).
