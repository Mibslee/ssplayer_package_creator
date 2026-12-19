# 把原谱读成教练能用的课

## 先解释整套，再落到单曲

先通读有代表性的几页。对这套课形成一个能被原件推翻的判断，例如“这是一首长录音，六个训练轮次随同一计时器连续推进”。找反例核实。下一页时间归零、不同歌名、视频新标题或录音重复都可能改变这个判断。检查前后页、曲长、片内动作和独立音轨后再定。无需让每份课程填写一张固定的调查表。

| 读到的结构 | 优先核实 | 在 App 中呈现 |
| --- | --- | --- |
| 力量、杠铃、核心 | 负荷改变、组次、组合动作、左右侧、恢复和准备是否共用一个起点 | 原谱有组时在开头写 block。把每行动作的 CTS 与重复次数、节奏如 2/2 区分开 |
| 舞蹈、有氧、操课、蹦床 | A/B 是音轨、组合名称还是左右方向。图例是否定义脚步、手臂、层次和强度 | 同步动作合在同一时刻，组合递进写进原行或分组标题。图例符号按原谱保留，教练熟悉的缩写无需展开 |
| 单车、划船、跑步 | 一条线代表速度、功率、阻力、区间或体感强度。图例和数值单位是否中途变化 | 与内置骑行列确实同义时才选骑行布局。其他项目用动作行保留配速、划频、坡度、功率及单位，不把参数塞进次数 |
| 间歇、体能、循环 | WORK、REST、换器械、倒数和示范是否占时。多站轮转与并行练习是否共享一次计时 | 从实测锚点累计持续时间，计入真实休息。原谱有轮次则按轮次分组，单个短间歇无需强制成卡 |
| 瑜伽、普拉提、身心与拉伸 | 呼吸、保持、转场和引导语。检查左右侧是否对称、教学叙述是否可定位 | 可用连续时间线，保留原有单位。不能从“3 次呼吸”直接推算秒数。只有区间可信时只放已核实的入口 |

观察到不同结构时可混用。课程代码负责识别身份，动作字段按每条录音的实际内容选择。常用资料入口有 [BODYATTACK 与 Express](quality-check.md#bodyattack-替换曲express-与课型)、[BODYPUMP](quality-check.md#bodypump-block-与重复段)、[CORE](quality-check.md#core-30-与-45-分钟课型)、[BPH](quality-check.md#bph-课种与动作时间线)、[RPM](quality-check.md#rpm-阻力踏频与-pi-色带)、[SPRINT](quality-check.md#sprint-间歇负荷与训练方式) 和[肌肉塑造 LKMG](muscle-growth.md)。保留 RPM 在主课收尾之后的独立 OUTRO。BODYPUMP HEAVY 用 BPH。CORE 单独核实 CR45、实际标签和 MUSIC 顺序。

## 用图像、音频与视频解决分歧

```sh
python3 scripts/ssroutine.py inspect-score score.pdf --overview --output-dir whole
python3 scripts/ssroutine.py inspect-score score.pdf --pages 6-9 --output-dir detail
python3 scripts/ssroutine.py study review.json --track 3 --pages 7-8 --frames --output-dir track-03
```

先打开 whole 的图再决定细看哪些页。PDF 物理页从 1 起算，页脚可能另有编号。study 的 track 是录音清单中的顺序，含同节版本。原页、定位文字、波形和抽帧只用于比对，不会修改候选或替你批准。检查 study.json 的标题、页码、printedRows、targets 和 samples。蓝线是候选动作，红线是候选分组。若没有可靠视频映射，样本只取章节前中后，candidateRow 为空。局部映射只取范围内的候选。录音波峰常来自口令、重拍或叠音，结合歌词、相邻动作、音频和画面辨认。不要逐个波峰写动作。

原谱若为扫描、彩色块、双栏或全图，放大原图检查图例、横纵轴、格线、留白、箭头、同色标签和下一页延续方式。先判断阅读顺序与时间基准，再重建这一首。例子如下。

- 一张图横轴从 00:00 到 04:00，纵轴从 1 到 10，灰带标成 Recovery。以横轴的切换点为候选边界，灰带保留原时长，纵轴值只作强度。若图宽只是示意，就从录音和实拍动作找边界，不能按像素等分。
- 原谱给出三轮 40 秒工作加 20 秒休息。视频片头在整片 128 秒，音乐从 8 秒才进入第一轮。确认最后一轮有无休息、有无换边提示占时。可验证时才写第一轮 8 秒，第二轮 68 秒等。视频绝对时间另存到章节映射。
- 表头有 MUSIC、乐句、动作、CTS 和 REPS。同一动作从一行跨到下一行，先沿列追踪归属。用 musicPhraseCounts、counts、actionRows、repetitions 保持固定列。只印了整段总数时保留总数，不能给每个动作重复赋值。
- 解析器没有识别出动作页，仍可在 review.tracks 的对应录音上填写 sectionFunction、pdfOpeningPage、cues.pages、cues.rows 和 timelineLayout。逐个核实时间和页码。没有可确认的计时且只有教学说明，保留该页并说明限制。不要补造零秒动作或空 Block。

## 范例与纠错

以下是自建课某首录音的局部 review，示意两个真实起点。字段随原谱选用，选择录音、来源摘要、已确认信息和其他真实动作须从自己的分析稿保留。

```json
{
  "pdfOpeningPage": 7,
  "sectionFunction": {"name": "循环训练", "page": 7, "approved": true},
  "timelineLayout": "block-cards",
  "cues": {
    "approved": true, "pages": [7],
    "rows": [
      {"time": 8, "page": 7, "block": 1, "blockTitle": "第 1 轮", "action": "踏步\n侧点", "musicPhraseCounts": ["4x8"], "counts": "8\n8", "actionRows": [{"actionLine": 0, "counts": "8"}, {"actionLine": 1, "counts": "8"}], "repetitions": "2x"},
      {"time": 48, "page": 7, "action": "恢复 20s"}
    ]
  }
}
```

原页能辨认而功能标题提取不全时，可用 sectionFunctionReview 记录 page、observedHeading、recordingBasis。只有具体识别出 OCR 时间错误时，修正 review 中对应行的谱面时间，并在该条录音的 scoreTimeCorrections 保存单行证据。例如原谱写 0:48，候选读成 0:43。

```json
[{"page":7,"candidateTime":43,"observedTime":48,"printedAction":"恢复","recordingBasis":"原页 0:48 对齐恢复行，录音第 48 秒进入休息口令，下一轮第 68 秒开始"}]
```

复测会重读对应页，检查候选是否唯一、动作是否一致、时序与最终录音目标是否成立。已经能正确识别时去掉过时纠错。重复段展开、共用尾段、整首偏移和变速分别用相应证据处理。所有填写的文字仅写课程内容和必要证据，不写本机路径或私有信息。

## 处理工具和原件之间的分歧

先判断分歧对教练有没有实际影响。文字换行、同义缩写、翻译、同时进行的动作与真实漏行需要不同处理。工具候选可读时优先核正其中具体错误；解析器对图形、跨栏、扫描件、时间单位或印刷组合的理解仍不合适时，直接按原页和实际录音重建对应范围。无需为每种新运动增加专用解析器。

**动作页研判。** 在确实需要独立核对的 `review.tracks[]` 中添加 `sourceTimelineReview`。只覆盖已读懂的物理页，每页独立记录实际可见内容和所选录音的时间依据。填写模型从源资料看到的完整该页动作，各行时间采用实际录音秒数。最终包中的该页行数、动作及乐句、拍数、次数、分组和独立参数会与这份观察比较。正常解析的其他页继续用原有检查；特殊剪辑、重复映射和已确认区间的实测仍按其真实时钟验证。

```json
{
  "sourceTimelineReview": {
    "pdfSHA256": "从 review.pdf.source.sha256 取实际摘要",
    "audioPacketSHA256": "从所选录音的流摘要取 SHA-256",
    "pages": [
      {
        "page": 7,
        "sourceReading": "这一页横轴是累计间歇秒数，纵向两条动作同时使用同一首录音。",
        "recordingBasis": "录音第 8 秒开始第一轮，第 48 秒的恢复口令对应原图休息开始。",
        "rows": [
          {"time": 8, "action": "踏步\n侧点", "block": 1, "blockTitle": "第 1 轮"},
          {"time": 48, "action": "恢复 20s"}
        ]
      }
    ]
  }
}
```

示例需替换成当前原件的真实摘要和实际观察；动作列有计数时在观察行和交付行均保留。获取音频流摘要可以运行 `ffmpeg -v error -i "实际录音.mp3" -map 0:a:0 -c copy -f streamhash -hash sha256 -`，取等号后的摘要。它和原谱摘要绑在包内，改封面保持音频包不变时仍有效。对于确实无可核实时点的小节，先查看录音、画面和续页，尽可能保留可靠入口和区间。仍只有无计时教学内容时，研判页的 `rows` 可以为空，记录为何没有可靠时钟并指定 `pdfOpeningPage`。包内保留原谱、音乐及实际视频章，质检报告注明这一使用范围。不要为了通过检查把真实动作表声明成无时点。

自动识别的小节标题确实与肉眼可见标题冲突时，核对整个来源页与录音身份，可在 `sectionFunctionReview` 的已有标题、物理页和录音依据外补充 `parserDisagreement`，写明导致误识别的实际原因。对应 `sourceTimelineReview` 页须包含所见标题与录音依据。原生曲库身份与真实文件的检查继续生效。

**课型研判。** 课型表可由模型根据图形、列、课时、原谱选曲和实际录音重新理解。按 `format.md` 写真实 `classTemplates`，为需要独立核对的课型添加 `sourceFormatReview`：

```json
{
  "sourceFormatReview": {
    "pdfSHA256": "实际原谱摘要",
    "pages": [5],
    "sourceReading": "两列属于同一课型的任选曲，末段按 A 接 B 的顺序组合。",
    "minutes": 30,
    "candidateKeys": ["此表在 analyze 中的候选 key"],
    "slots": [
      {"printed": "02 或 03", "selection": {"sectionNumbers": [2, 3]}},
      {"printed": "04A 接 04B", "selection": {"sectionNumbers": [4], "sectionCodes": ["T4A", "T4B"], "selectionMode": "consecutive"}}
    ]
  }
}
```

实际 `slots` 必须保留核实的相同选择语义。源表涉及特定版本、课时、可选项或跨套路时写出对应字段；有跨套路范围时在研判和成品中记录同一 `selectionScope`。候选没识别出表时可省略 `candidateKeys`。原谱确有 App 无法表达的组合，先尽可能用可读字段和真实录音表达；若自动模板会误导教练，则在 review 顶层 `sourceFormatDecisions` 记录该候选 `key`、`page`、`pdfSHA256`、`sourceReading`、`basis` 和 `disposition: "pdfOnly"`，保留原谱课型页并报告手选范围。确实只是音乐目录或技术说明的误识别候选使用 `"notClassFormat"`，写实际依据。其余已识别课型继续制作与试排。
