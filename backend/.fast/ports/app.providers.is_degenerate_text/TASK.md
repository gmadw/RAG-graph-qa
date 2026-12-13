# Port `app.providers.is_degenerate_text` to Rust

You're in a Rust crate fast-anything generated for this: `D:\AI\RAG-graph-qa\backend\.fast\ports\app.providers.is_degenerate_text`.
Write `is_degenerate_text` in `src/lib.rs` so it behaves **exactly** like the Python below, and runs fast.
Only edit files in this folder. Don't touch the Python project.

## The original (app/providers.py:953)

```python
def is_degenerate_text(text: str, min_cover: float = 0.5) -> bool:

    clean = re.sub(r"\s+", "", text or "")
    if len(clean) < 20:
        return False
    m = _REPEAT_UNIT.search(clean)
    if not m:
        return False
    return (m.end() - m.start()) >= len(clean) * min_cover
```

## Real calls

fast-anything recorded 500 real calls (out of 70,176 while the app ran). A few:

```
is_degenerate_text("也外則敎之以尊其君長內則敎之\n以孝於其親是故明君在上則諸臣\n服從崇事宗廟社稷則子孫順孝盡\n其道端其義而敎生焉是故君子之\n福部\n祭\n三\n十\n事君也必身行之所不安於上…  ->  False
is_degenerate_text("臣及僕驂乘從服唯君所服服也公\n爲卿大夫錫衰以居出亦如之當事\n則弁經大夫相爲亦然爲其妻往則\n服之出則否凡見人無免\n如\n字\n經雖朝\n於君無免\n同\n上\n經唯公門有稅…  ->  False
is_degenerate_text("134\n循经取穴：尺泽（主穴）、孔最、列缺。\n表里经取穴：曲池、合谷。\n随症取穴：\n痰多：丰隆。\n发热：大椎。\n针灸法：急性支气管炎取1--2穴，采用泻法，每日可针\…  ->  False
is_degenerate_text("云厥辟璧不辟璧烝厥祖于云父母\n在不稱老言孝不言慈闔門之內戲\n而不歎君子以此坊民民猶薄於孝\n而厚於慈子云長民者朝廷敬老則\n民作孝子云祭祀之有尸也宗廟之\n有主也示民有事也脩…  ->  False
is_degenerate_text("1、孙子曰：兵者，国之大事，死生之地，存亡之道，不可不察也。 \n2、故经之以五事，校之以七计，而索其情。 \n3、一曰道，二曰天，三曰地，四曰将，五曰法。道者，令民于上同意，可…  ->  False
is_degenerate_text("本腑发生病变，影响本经经气异常时，就会发生自汗出，眼外眦痛，颊痛，耳后、肩、上臂、肘、前臂部的外缘都痛，无名指活动不便。\n\n十一、足少阳胆经病候\n\n这一经脉有了异常变动，…  ->  False
is_degenerate_text("謀於長者必操几杖以從之長者問不\n辭讓而對非禮也\n凡爲人子之禮冬溫而夏清昏定而晨\n省在醜夷不爭夫扶爲人子者三賜\n不及車馬故州閭鄉黨稱其孝也兄\n弟親戚稱其慈也僚友稱其弟也執…  ->  False
is_degenerate_text("1、孙子说：火攻形式共有五种，一是火烧敌军人马，二是焚烧敌军粮草，三是焚烧敌军辎\n重，四是焚烧敌军仓库，五是火烧敌军运输设施。实施火攻必须具备条件，火攻器材必须随\n时准备。放…  ->  False
```

## Rules

- Same result for every input, edge cases included: empty input, zero, negatives, NaN and infinity, non-ASCII text, very long input. verify tests these too.
- Python `str` indexes by Unicode code point: use `.chars()` (or bytes only after checking `is_ascii()`).
- Python ints don't overflow. `i64` is fine unless the recorded values are bigger.
- Float results are compared with a relative tolerance of 1e-9. Keep the same order of operations.
- Where Python raises, raise too (`PyValueError::new_err(...)`, `PyKeyError`, ...).
- Make it fast: no needless allocation or cloning, borrow inputs, `with_capacity`, fast paths for common cases.
- std only, unless a crate clearly pays off. Keep the function and module names as they are.

## Check

Run `cargo check` here. Then fast-anything builds the crate in release mode and replays all 500 recorded calls against it
(`fast-anything verify app.providers.is_degenerate_text`).
