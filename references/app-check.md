# App 读取、验收与修订

## 先定位影响范围

```sh
python3 scripts/ssroutine.py doctor
python3 scripts/ssroutine.py app-check plan.json
python3 scripts/ssroutine.py app-check review.json --output draft-check.json
python3 scripts/ssroutine.py check-review review.json --measure-video
python3 scripts/ssroutine.py app-check example.ssroutine --output targets.json
python3 scripts/ssroutine.py app-check example.ssroutinesigned
python3 scripts/ssroutine.py app-check example.ssroutinesigned --payloads
```

app-check 只读。它接受计划、分析稿、提取出来的清单、无签注包和带签注包。JSON 清单没有真实媒体和内嵌课表，核对成品时传文件本身。退出码 2 表示发现阻断。退出码 0 仍要看 catalog.status、observations、草稿 unconfirmed 和 proposedTemplates。分析稿可以包含候选动作，已确认章节才会用于播放推演。只有成品才按最终录音时钟检查。带签注包仅读取外层边界和原包结构，独立验签仍由发布者或 App 完成。verify 检查未签注包的媒体摘要。qa_preview 复测实际媒体。没有实际 App 运行证据时始终保持 appImportVerified 为 false。

verify 遇到首个错误会停止。要区分录音绑定失败与媒体损坏，使用 app-check --payloads 逐项读完并查 payloads.verified 和 failures。该选项只核对内层清单与实际媒体摘要，不能替代签注校验。

## 身份与排课

`doctor` 中的 catalogDetails 标明可用快照、适用版本、所含期数和摘要。目标版本变化时先核实是否仍为同一份曲库。若 catalogIssues 非空，修复对应快照后再核对受影响项目。其他项目仍可独立制作。

原生曲库由授权的制作环境在本地提供。将 SSPLAYER_CATALOG_DIR 指向目标版本实际生效的目录，或放入制作配置目录的 catalog 子目录。默认使用 ~/.config/ssplayer_package_creator/catalog，支持 XDG_CONFIG_HOME 或 SSPLAYER_CREATOR_CONFIG_DIR。按项目使用 bodypump、bodycombat、bodyjam、rpm 对应的 *-catalog-v2.json，检查项目和内容摘要。用户曲库、路径与媒体不要随 Skill 公开。若目标 App 会在加载时补充或重排曲目，应使用从目标版本导出的有效快照。快照可附 snapshotBuild 和原始 baseHash，hash 是去掉 hash 后按键排序、无多余空白、UTF-8 无 ASCII 转义 JSON 的 SHA-256。每次更换目标版本重新核对。

- matched 表示每首在目标原生曲库中唯一对应。核对同节录音、别名与用途。conflict 时先看 matches 中的 candidates，结合曲名、原谱、时长和实际录音选择精确的 catalogTrackID。两个版本可能同名或同号，禁止按候选顺序猜测。未识别文件由模型比对后补回清单。
- unverified 表示未提供曲库。保留正常制作能力，同时说明尚未验证原生录音。显式指定的目录缺文件、摘要不符或项目不符时先修正目标。customFallback 表示该原生项目本期在所给曲库没有登记，先排查期号拼写和快照时效。确认后按自建项目处理。custom 同样检查同节同版本和音频字节重复。
- plan.music 中的 variant 是 App 录音身份。当谱面标签与实际 App 录音身份不同，额外设置 scoreVariant 为核实的谱面版别，原生录音绑定 catalogTrackID。自建项目依据原谱的实际课型与正曲、替代录音关系决定 variant。例如指定课型中的 BONUS 08B 有正曲和 ALT 替换曲，应用内可保持该小节的正曲及替代身份，谱面另存 bonus。举例说，曲库登记为 bonus，而原谱是 45 分钟合并曲，填写 variant=bonus、scoreVariant=combo45，在对应分析录音的 classEdition 填写核实的 minutes=45、page 和 approved。课时不会自动改变原生曲库身份。
- nativeClasses 列举新资料库按包内顺序的原生自动填充。positions 按录音顺序从 1 起算，ties 提醒核对同一位置可替换的录音，missing 提醒必选位置会留空。跨套路混排以其他套路补齐为预期。组合版的课时、是否替代和小节代码都影响自动选曲。不要为消除提示虚构身份、删掉表中要求或改变动作所属曲。自建课表按实际可用录音查验，模板和用户已有编辑仍需 App 核实。

## 验收点与故障定位

目标清单用于安排真实操作。每首的 `samples` 给出实际包中应显示的动作、Block、独立计数列、物理页、音乐时间和可定位的视频时间，覆盖代表性长行、跨页、组界及定位范围切换。选与这套课风险相关的位置在 App 中点按，等待自然播放跨到下一行或组，核对实际高亮、视频时间、原谱和音乐切换。课表的 `declaredMinutes` 与 `filledMusicSeconds` 用于比较预计课程配置和已自动选入的音乐时长，课程原谱可能标的是包含休息与教学的近似课时，结合原件判断。

实际验收记录至少能定位到准确成品摘要和 App build，并说明新导入、原位更新、保存重开、视觉与交互各自实际完成的范围。若操作失败，定位是源素材、包内字段、签注、目标 App 读取还是实际界面行为，修复对应原因后重测。修订无需重复编码无关媒体。根据用户的交付条件和实际可用性决定是否还需 App 验收。

nativeClasses 按曲库身份、时长和包内顺序推演。customClasses 推演自建课表，优先解决候选少的位置，按课时与版本比较，检查连续段能否用同一版排全。positions、candidates 均以清单中从 1 开始的录音位置表示。可选项留给教练。多个同等级候选如 A 或 B 可以手选，若要求 A 接 B 则核对是否确为连续段。不要把教练的原始选择硬改为首个候选。只按本套全新导入检查，其他套路、保留选择、手工修改和不可用媒体须在 App 中复验。

tracks 的 columns 统计乐句、拍数、次数、多行动作和骑行参数所在行。看实际原页有没有这些列，按运动项目和该首内容决定保留哪些。没有 REPS 的呼吸或自由组合可以没有次数。核对分组开头与 samples 中的真实可跳时点。未提供曲库时不要以“未核对曲库”为由把原生项目改成自建。

| 现象 | 从哪里查 | 接下来做什么 |
| --- | --- | --- |
| 同一套在某设备打不开 | 检查下载字节和摘要，记录来源、版次、App 版本和错误。查签注、容器、曲库、各媒体摘要 | 先对照同一文件的新资料库与已有资料库，避免误改正常包 |
| 有动作但视频不跳 | 找 tracks 中的 clock、videoTargets、samples。musicOnly 无视频定位，chapterOnly 可进章节，partial 限定区间，full 表示整曲映射 | 每个 Block 起点、首中末和区间边界选择代表动作，实测点按、继续播放跟随、高亮、切回音乐和切换录音。空 videoTime 对应音乐阅读 |
| 时间偏移或尾段漂移 | 检查实际录音与共谱版本，区分固定偏移、整体变速和独立片尾 | 用 review 的 scoreClock 做一次换算。成品 scoreClock 仅正片头偏移，变速证据独立存入 sourceScoreClock。动作秒数已经换算。两条同节同版参考录音用 referenceCatalogTrackID 消歧 |
| 看到日期或封面不对 | 查 releaseDate、显示名、所有内嵌封面，核实导入后再重开 | 区分旧版、缓存、App 持久化与包内元数据。制作日期不能代替发行季度 |
| PDF 入口、卡片或排课异常 | 查 pdfPage、实际第一动作页、Block 起点、版别、课型页和录音时长 | 旧包可从带来源的首动作页定位。检查长动作、换行、可选段、最后一行和课表选中的实际曲名 |

## 修订已经发布的资料

1. 核实正在发布的文件及完整签名。使用对应无签注原件，或通过发布者工具校验后取回原件。别编辑签注外壳。工作目录与正式目录分开。
2. 用 `manifest 原件.ssroutine --output review-manifest.json` 提取。只修正已核实的字段。旧版写错位置的变速证据会移到 sourceScoreClock，动作秒数保持不变。运行 `revise 原件.ssroutine review-manifest.json --output-dir 新目录`，再核对原媒体、模板、身份和版次。
3. 用新文件重跑 app-check、严格媒体质检和实际 App 能力检查。特别测试重复导入、重开后曲目与日期是否保留、不同版本是否仍独立可选。真实设备无法使用时分别列出已做和未做项目。已授权发布才执行后续签名、校验和替换。
4. 批量替换先验证新文件并备份上一版。发布和下载均按整包 SHA-256 回读。必要时回退。用户指定的网盘层级、平铺命名和目录条目保持一致。不要因抽帧误报或已确认的原始素材限制重制正常包。

### 修订原谱中能够确认的广告和排版问题

判断文字或浮层是否为无关广告，保留课程标识、教学、原版版权声明和原件页序。仅处理能够用原页验证的部分。对叠印水印和文字，优先编辑独立对象或文字层，逐页对比实际渲染、可读文字、计数、颜色和物理页。`pdf-study` 可帮助比较原件与处理后的 PDF。若新原谱内容或页序确有变化，重新核对曲目入口、逐行动作、课型和证据引用。

`revise 旧包.ssroutine 已复核清单.json --pdf 新原谱.pdf --output-dir 输出目录` 允许替换实际 PDF，同时原音乐与视频载荷沿用。清单中的 `pdf.asset`、`pageCount` 和绑定原谱摘要的证据必须符合新文件。如果课型文档含原谱指纹，则使用 `--class-templates` 提供已核对的新文档。保留准确原始证据，只有确认相应页、动作和课型内容仍一致时更新指纹。全部通过实际媒体与 App 读取复核后签注。
