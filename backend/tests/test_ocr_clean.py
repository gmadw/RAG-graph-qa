"""OCR 后处理：版面标记清洗与复读幻觉过滤。

回归背景：PaddleOCR-VL 1.5 输出 <BLOCK>text[x, y, x, y]<FORK>正文 的标签式版面，
旧清洗正则只认「text [x, y, x, y]」行前缀格式，导致 88% 分块残留坐标噪音；
噪点页复读退化（'.1.1.1…'、'麻麻麻…'）整页入库后被检索命中。
"""
from app.providers import clean_ocr_text, is_degenerate_text, strip_repeats

# 真实《礼记.pdf》OCR 输出的节选（保留原格式）
PADDLE_VL_SAMPLE = (
    "<PAGE><BLOCK>image[25, 0, 964, 1000]<FORK>\n"
    "<BLOCK>header[891, 27, 950, 100]<FORK>礼言\n"
    "<BLOCK>text[327, 210, 427, 844]<FORK>曲禮上第一\n"
    "曲禮下第二\n"
    "<BLOCK>text[270, 21, 300, 800]<FORK>檀弓上第三\n"
    "<BLOCK>page_number[942, 683, 950, 700]<FORK>八\n"
    "<MERGE>"
)


def test_strip_paddle_vl_layout_tags():
    out = clean_ocr_text(PADDLE_VL_SAMPLE)
    # 标记与坐标全部剥掉，块内正文按阅读顺序保留
    assert out == "礼言\n曲禮上第一\n曲禮下第二\n檀弓上第三\n八"


def test_strip_legacy_layout_prefix():
    text = "title [34, 88, 370, 172]INVOICE 4471\ntext [34, 200, 370, 260]Date: 2024-01-01"
    assert clean_ocr_text(text) == "INVOICE 4471\nDate: 2024-01-01"


def test_normal_text_not_touched():
    text = "曲禮曰：毋不敬，儼若思，安定辭，安民哉。[1] 参见第 [34, 88, 370, 172] 号文件"
    assert clean_ocr_text(text) == text


def test_degenerate_repeats_detected():
    assert is_degenerate_text(".1" * 250)
    assert is_degenerate_text("麻" * 500)
    assert is_degenerate_text("。。。" * 200)
    assert not is_degenerate_text("曲禮曰毋不敬儼若思安定辭安民哉" * 3)
    assert not is_degenerate_text("")  # 短文本交给上层 min_chars 处理


def test_strip_repeats_keeps_real_content():
    # 少量复读 + 大段真实内容（复读覆盖 < 50%）：整页不算幻觉，但复读片段要剪掉
    real = "曲禮曰毋不敬儼若思安定辭，安民哉。敖不可長，欲不可從，志不可滿，樂不可極。"
    mixed = (".1" * 100) + real * 6
    assert not is_degenerate_text(mixed)
    assert ".1" not in strip_repeats(mixed)
    assert "曲禮曰" in strip_repeats(mixed)
    # 复读占绝对主体：整页判为幻觉，剪完为空，调用方按「未识别到文字」处理
    assert is_degenerate_text((".1" * 100) + real)
    assert strip_repeats("麻" * 500).strip() == ""


def test_clean_ocr_text_full_pipeline():
    # 版面标记 + 复读幻觉同时出现
    out = clean_ocr_text(
        "<BLOCK>text[327, 210, 427, 844]<FORK>曲禮上第一\n"
        + ".1" * 300
    )
    assert "<BLOCK>" not in out and "[327" not in out
    assert ".1" not in out
    assert "曲禮上第一" in out


def test_whitespace_separated_repeats():
    # 扫描件竖排装饰行：「正 正\n正 …」重复符之间隔着空白也要剪掉
    page = " ".join(["正"] * 9) + "\n禮言"
    assert "正" not in strip_repeats(page).replace("禮言", "")
    out = clean_ocr_text(page)
    assert "正正" not in out.replace(" ", "")
    # 正常正文里隔词重复不受影响（未达 5 连阈值）
    keep = "曲禮曰 毋不敬 儼若思"
    assert clean_ocr_text(keep) == keep


def test_latex_formula_hallucination():
    # 印章/烂版字形被 OCR 退化成 LaTeX 复读：剥包装后剩余复读剪空
    tex = " ".join(["$ \\text{ふ} $"] * 50)
    assert clean_ocr_text(tex).strip() == ""
    # 真实公式只去掉 $ 与 \text{} 包装，内容保留
    real = r"成本 $ \text{收入} $ 合计"
    assert "\\text{" not in clean_ocr_text(real)
    assert "收入" in clean_ocr_text(real) and "成本" in clean_ocr_text(real)
