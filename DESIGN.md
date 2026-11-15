---
name: 知识库问答 · RAG + 知识图谱
description: 深夜知识引擎——自托管 RAG×图谱问答工作台的暗色精密设计系统
colors:
  ink-canvas: "#0b0e14"
  ink-inset: "#070a0f"
  panel: "#10141c"
  panel-raised: "#171e29"
  hover-wash: "#1d2533"
  line: "#202836"
  line-strong: "#2e3950"
  text-high: "#e3e9f2"
  text-mid: "#b9c3d3"
  text-muted: "#8f9bab"
  signal-blue: "#4f8cff"
  signal-blue-hover: "#6b9fff"
  signal-blue-down: "#3f7aef"
  signal-blue-wash: "rgba(79, 140, 255, .15)"
  signal-blue-text: "#9cc2ff"
  confirm-green: "#3dd68c"
  alert-red: "#f87171"
  warn-amber: "#e7c25f"
typography:
  title:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif'
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "0.01em"
  body:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif'
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.6
  label:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif'
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.6
    letterSpacing: "0.02em"
  code:
    fontFamily: 'ui-monospace, SFMono-Regular, "SF Mono", "Cascadia Code", Consolas, monospace'
    fontSize: "12.5px"
    lineHeight: 1.6
rounded:
  sm: "7px"
  md: "10px"
  lg: "14px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  "2xl": "24px"
components:
  button-primary:
    backgroundColor: "{colors.signal-blue}"
    textColor: "#ffffff"
    rounded: "{rounded.sm}"
    padding: "7px 14px"
  button-primary-hover:
    backgroundColor: "{colors.signal-blue-hover}"
  button-secondary:
    backgroundColor: "{colors.panel-raised}"
    textColor: "{colors.text-mid}"
    rounded: "{rounded.sm}"
    padding: "7px 14px"
  button-secondary-hover:
    backgroundColor: "{colors.hover-wash}"
  input:
    backgroundColor: "{colors.ink-canvas}"
    textColor: "{colors.text-high}"
    rounded: "{rounded.sm}"
    padding: "8px 10px"
  card:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.text-high}"
    rounded: "{rounded.md}"
    padding: "18px 22px"
  nav-item-active:
    backgroundColor: "{colors.signal-blue-wash}"
    textColor: "#dbe7ff"
    rounded: "{rounded.sm}"
    padding: "8px 11px"
  badge-done:
    backgroundColor: "rgba(61, 214, 140, .13)"
    textColor: "{colors.confirm-green}"
    rounded: "{rounded.pill}"
    padding: "2px 9px"
---

# Design System: 知识库问答 · RAG + 知识图谱

## Overview

**Creative North Star: "深夜知识引擎"**

整个界面是一间深夜运转的知识引擎舱：深墨蓝的画布上，文档、图谱与问答在各自的仪表位上
安静工作。系统的性格是**精密工具感**——信息密度稳定、控件退后、内容是唯一的主角；
不存在装饰性的颜色与形状，每一处视觉差异都对应一种状态或层级。

深度由背景色阶（画布 → 面板 → 抬升 → 悬停）与 1px 描边表达，阴影只点睛浮层。
信号蓝是舱内唯一的指示灯：它只出现在可点击、选中与进行中的位置，稀疏即语义。
控件遵循**仪表级克制**：紧凑（按钮 7px 圆角、12–13px 字号）、精确、状态靠色彩与
描边表达而不靠体积。动效短促（约 180ms）、快出缓停（`cubic-bezier(.16,1,.3,1)`），
从不弹跳。

**Key Characteristics:**

- 五阶背景色阶 + 1px 描边构建全部层次，浮层才有投影
- 信号蓝 ≤10% 占有率，是唯一的强强调色
- 字号阶梯窄（11–15px），层级靠字重与文字色彩表达
- 4px 基数的间距节奏（4/8/12/16/20/24/28）
- 圆角语言分级明确：控件 7 / 容器 10 / 浮层与气泡 14 / 徽章胶囊 999
- 图标一律内联线性 SVG（16–20px，1.8–2 描边），无网络字体、无图标字体

## Colors

调色板是一套带蓝墨倾向的暗色中性阶，加一盏信号蓝和三支状态语义色；
所有颜色都在深底上校准过对比度。

### Primary
- **信号蓝 Signal Blue** (#4f8cff)：唯一的交互色。用于主按钮、选中态导航/会话项、
  链接与引用角标、聚焦光环、进行中指示。悬停提亮 (#6b9fff)，按下加深 (#3f7aef)；
  深底上的文字变体 (#9cc2ff) 用于蓝底之上的可读文本；15% 洗色
  `rgba(79,140,255,.15)` 作选中底色而非实心填充。

### Secondary
状态语义色，只出现在徽章、提示条与错误文案上，永远与「点/胶囊」形态同现：
- **确认绿 Confirm Green** (#3dd68c)：完成状态、AI 头像与助手气泡描边、图谱「章节」节点。
- **警示红 Alert Red** (#f87171)：失败状态、删除操作的悬停反馈、错误提示。
- **提示琥珀 Warn Amber** (#e7c25f)：处理中状态、注意事项提示条、图谱「数值」节点。

### Neutral
带蓝墨倾向的中性阶（色相恒定，靠明度分层）：
- **墨画布 Ink Canvas** (#0b0e14)：全局画布、输入框内底。
- **墨凹槽 Ink Inset** (#070a0f)：更深一层的凹面（代码块、行内 code 底）。
- **面板 Panel** (#10141c)：侧栏、工具栏、卡片、机器人气泡的常态表面。
- **抬升面板 Panel Raised** (#171e29)：次级按钮、悬停表面、控件常态底。
- **悬洗 Hover Wash** (#1d2533)：默认按钮/列表项悬停底。
- **线 Line** (#202836)：1px 常态描边与分隔线。
- **强线 Line Strong** (#2e3950)：强调描边（按钮边、浮层边、表头底线）。
- **高文本 Text High** (#e3e9f2)：正文与标题。
- **中文本 Text Mid** (#b9c3d3)：次级文本、控件文字。
- **弱文本 Text Muted** (#8f9bab)：标签、说明、占位、时间戳。

### Named Rules
**信号蓝稀有规则（The Scarce Signal Rule）。** 信号蓝及其变体在任一屏幕上的占用率
≤10%，只标记可交互 / 选中 / 进行中。想让某物"看起来重要"时，加的是字重与色阶，
不是信号蓝。

**墨色规则（The Ink Rule）。** 画布永远带蓝墨倾向（#0b0e14 系），纯黑 #000 不作为
任何表面色出现；白色仅用于主按钮文字与开关滑块小球。

## Typography

**Display/Body Font:** 系统栈 `-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", …`（无网络字体，离线可用是硬约束）
**Mono Font:** `ui-monospace, SFMono-Regular, "SF Mono", "Cascadia Code", Consolas`

**Character:** 全系统字体栈，中英混排开箱即用；字号阶梯刻意收窄（11–15px），
层级靠字重（500/550/600）与三级文字色表达——这是高密度工具界面的典型做法。

### Hierarchy
- **Title** (600, 15px, 1.3, +0.01em): 视图页头 h2、设置卡片 h3、空态标题。
- **Body** (400, 14px, 1.6): 界面基准字号；聊天消息正文 13.8px / 行高 1.8。
- **Label** (500, 11–12px, 1.6–1.7, +0.02–0.08em): 表单标签、状态徽章、表头
  （11.5px + 0.05em）、会话列表、时间戳（10.5px 等宽数字 `tabular-nums`）。
- **Code** (12.5px, mono): 行内 code 墨凹槽底 + 描边；pre 代码块同底圆角 7px。

### Named Rules
**字重代字号规则。** 层级只用字重与文字色（高/中/弱三档）表达，字号不越过 15px；
想强调时加 500–600 字重或换成高文本色，而不是加大字号。

## Layout

骨架是「固定侧栏 + 弹性主区」的仪表舱构型：左侧 232px 侧栏（徽标 → 导航 →
历史会话列表，flex 列，chat-list 占满剩余高度），右侧主区按视图切换
（`.view` 互斥显示，180ms 入场微动）。

每个视图共用页头（`.view-header`：12px 24px 内边距、1px 底线、panel 底）与
内容体（`.view-body`：20px 24px 28px 内边距、纵向滚动）。问答视图例外——
它没有页头，取而代之的是可换行的工具栏（9px 20px，13–14px 间距）。

密度与节奏：全部间距落在 4px 基数上（4/8/12/16/20/24/28）；卡片内边距 18px 22px，
表单栅格 2 列、间距 14px。

阅读线宽：聊天消息列 max-width 840px 居中（气泡内约 65–70 个中文字符）；
设置列 max-width 880px 居中；上传区说明文字 680px 居中。

响应式：≤1100px 隐藏工具栏右侧状态文本；≤860px 侧栏收窄到 200px、设置栅格转单列、
页头副标隐藏、图谱统计移到左下角；文档表格包在横向滚动容器内（min-width 680px），
保证「操作」列在窄屏仍可达。`prefers-reduced-motion` 下全部动画/过渡归零。

## Elevation & Depth

色阶分层为主、阴影点睛：深度首先由五阶背景（凹槽 → 画布 → 面板 → 抬升 → 悬洗）
与 1px 描边表达；阴影只属于浮出文档流的元素。悬浮表面（图谱实体面板、toast、
检索调试弹窗）额外叠加 `backdrop-filter: blur(8–10px)` 的毛玻璃底。

### Shadow Vocabulary
- **Rest Shadow** (`--shadow-1: 0 1px 2px rgba(0,0,0,.35), 0 2px 10px rgba(0,0,0,.22)`):
  静态卡片、工具栏内悬浮输入的贴地阴影。
- **Float Shadow** (`--shadow-2: 0 6px 16px rgba(0,0,0,.42), 0 16px 44px rgba(0,0,0,.34)`):
  浮层专属——实体面板、toast、模态框。
- **Focus Ring** (`--ring: 0 0 0 3px rgba(79,140,255,.25)`): 键盘焦点环（`:focus-visible`）。

### Named Rules
**浮层才投影规则。** 文档流内的静态表面（卡片、表格、面板）永不投影；
阴影出现即意味着这个元素浮在内容之上。

## Shapes

圆角分级明确、不成串：控件 7px（`--radius-sm`：按钮、输入框、导航项）、容器 10px
（`--radius`：卡片、气泡外层、滚动容器）、大面板与聊天气泡 14px（`--radius-lg`）、
状态徽章与建议问 999px 胶囊、行内小件（标签角、引用角标）4–6px。

聊天气泡有方向性收角：用户气泡右下角、助手气泡左下角收到 6px，指向说话者。
边框语言：常态 1px `--border`，强调态 1px `--border-strong`；上传拖放区用
1.5px 虚线（dashed）表达"可投放"。图标全部是内联线性 SVG，16–20px、
1.8–2 描边、圆帽端点。

## Components

### Buttons
仪表级克制：小体积、快反馈、状态靠色彩与位移。
- **Shape:** 圆角 7px（small 变体 6px）；默认 13px / 7px 14px 内边距，small 12px / 4px 10px。
- **Primary:** 蓝渐变底（#5c96ff → #4485f7）+ 上缘 1px 内高光 + Rest Shadow；
  悬停整体提亮，按下加深并 `translateY(1px)`。
- **Secondary:** 抬升面板底 + 强线描边 + 中文本色；悬停转悬洗底、文字转高文本。
- **Danger:** 常态低调（弱文本），悬停才显红底红字——破坏性操作的两段式确认。
- **Disabled:** 45% 透明、禁止 transform。

### Inputs / Fields
深底描边式：画布墨底、1px 线描边、7px 圆角、13px 字号；悬停描边转强线，
聚焦转信号蓝描边 + 3px 洗色光环。下拉自绘箭头（内联 SVG data-URI）。
探测结果的 hint 行 `:empty` 时不占高。

### Switch
34×20 胶囊滑块：常态抬升面板底 + 强线描边、13px 灰球；选中转信号蓝底、白球
`translateX(14px)`；位移走 transform（合成层动画）。键盘焦点有蓝环。

### Cards / Containers
- **Corner Style:** 10px。
- **Background:** 面板色 (#10141c)。
- **Shadow Strategy:** Rest Shadow（文档流内允许的唯一阴影档）。
- **Border:** 1px 线。
- **Internal Padding:** 18px 22px 20px；卡片间距 16px。
- **Header:** 28px 图标座（蓝洗底、15px 蓝图标本）+ 14px/600 标题 + 12px 弱文本说明。

### Navigation
侧栏导航项：13.5px / 500、8px 11px 内边距、7px 圆角、17px 线性图标；
常态弱文本，悬停抬升面板底，选中蓝洗底 + 28% 蓝描边 + #dbe7ff 文字。
历史会话项同构，另带 10.5px 等宽时间行与知识库小徽标（64px 截断），
删除按钮悬停才显形。

### Badges & Tags
状态徽章：胶囊 + 色点 + 语义色文字（13% 同色底），processing 带呼吸脉动动画。
标签 tag：4–6px 方角小片、抬升面板底、1px 线描边、11px，用于三元组/实体罗列。

### Signature: 引用角标 sup.cite
回答正文中的 `[n]` 引用角标：蓝洗底小方角、11px 等宽数字，悬停翻转为实心蓝底白字；
与下方引用来源面板的编号芯片同一视觉语言，点击可互相定位（闪段动画 1.6s）。

### 空态 Empty
56px 圆角图标盒（抬升面板底 + 1px 线）+ 3.2s 呼吸浮动；标题 15px/550，
说明 12.5px 弱文本；问答空态附 999px 胶囊建议问（悬停转蓝洗）。

## Do's and Don'ts

### Do:
- **Do** 用背景色阶表达层次：凹槽 #070a0f → 画布 #0b0e14 → 面板 #10141c →
  抬升 #171e29 → 悬洗 #1d2533，相邻层级至少差一阶。
- **Do** 保持 4px 基数的间距节奏（4/8/12/16/20/24/28），新间距先归档到这列值。
- **Do** 用状态徽章（done/processing/error/pending + 色点）表达异步状态，
  处理中配脉动动画。
- **Do** 键盘焦点一律用蓝环 `--ring`（`:focus-visible`），不用浏览器默认 outline。
- **Do** 图标内联 SVG（16–20px、1.8–2 描边），文案直接说操作（动宾结构），
  术语跨页面一致（「知识库」「文档库」「图谱解读」「检索调试」）。

### Don't:
- **Don't** 把信号蓝用作大面积底色、装饰或非交互强调——它只标记可交互/选中/进行中。
- **Don't** 给文档流内的静态表面加投影；阴影只属于浮层。
- **Don't** 使用纯黑 #000 表面或引入网络字体/图标字体（离线自托管是硬约束）。
- **Don't** 用字号制造层级——字号不越过 15px，强调靠字重与三级文字色。
- **Don't** 改名 `:root` 设计令牌变量（--bg/--panel/--accent 等被 app.js
  内联样式引用，改名即断链）。
