# Flydigi Linux X-Haptics 项目交接文档

更新日期：2026-12-07（Asia/Shanghai）。本文件描述当前状态；旧的逐轮交接已归档到 [HANDOFF-before-consolidation.md](evidence/handoff-20261207/HANDOFF-before-consolidation.md)。复制给新会话的精简指令见 [HANDOFF_PROMPT.md](HANDOFF_PROMPT.md)。

## 0. 当前权威总览（2026-12-09，优先读这段）

**当前状态（以此为准）**
- 2026-12-10 PCM 映射离线评估：新增 `tools/analyze_pcm_mapping.py`，只读严格验证后的录音，比较350/375/400Hz候选FIR频响、源内容频带能量、代表样本输出及边缘/短突发响应。37个录音目录中22段非空录音通过校验（269.8秒、255个完整1秒FFT窗+19个尾窗）；14段缺包索引、1段不连续被排除。350–500Hz源功率占约2.2%。当前769-tap Hamming在350Hz−6dB/500Hz−58.9dB，400Hz候选在400Hz−6dB/500Hz−47.7dB。代表28秒录音RMS变化<0.25%；每档精确计数28260输出帧/56520通道样本，候选相对350Hz超过1e−4的帧分别为2096/3141，无削波。合成120Hz/20ms突发在0.0545增益下显示启动前数字预振铃约为峰值3.3–3.8%；停止后超过峰值1%的数字尾部3–5ms，不能当马达机械尾音。**无执行器频响与手感对照，因此保留350Hz默认、不改运行代码/增益，也不自动补尾。**9项分析测试、全量 CTest45/45通过；报告 `evidence/offline-pcm-mapping-analysis-20261210/report.json`。
- 2026-12-10 离线回归收口：全量 CTest **44/44通过**。此前6项失败现由测试辅助层对明确 sandbox `EPERM` 标为 skipped，并修正设置服务测试过时的启动文案断言；真实断言仍执行。重跑日志 `evidence/offline-pcm-reader-20261209/ctest-full-20261210.log`。单测中的 SO_PASSCRED/socket 能力用例会跳过，44/44不能解读为内核 credential/socket 行为已在此沙箱验证。
- Moonlight 诊断与录制 manifest/hash 不一致已查清：现有客户端 `a90ca476…` 已含 60秒录制和有界 PCM diagnostics 符号/字符串，但默认 manifest 只登记录制能力；旧 diagnostics manifest 绑定到旧 hash `d50f060e…`。依据 ELF 符号/字符串、对象构建时间、`--lz4-license`（1311字节）、157个动态库解析结果生成组合认证 `evidence/moonlight-pcm-recording-diagnostics-20261210/build.json`。`moonlight_observe.py --preflight --pcm-observation --pcm-diagnostics --player 0 --seconds 30 --manifest …` 通过，输出 scope 明确为 preflight only。没有重编译或启动 GUI/串流/录制/消费者/马达。
- 本次接手（2026-12-09）离线修复两项分析工具缺陷：PCM转换器原上限10秒/2000包已与录制端同步至60秒/12000包，并增加4MiB索引、帧数、录音声明时长与时间戳跨度检查；时间线混合器帧上限也同步到60秒（事件仍≤2000）。已保存28.26秒/5652包真实PCM文件通过 `--verify-only`、预设对比及legacy候选转换；此为既有录音离线处理，没有新录音或播放。质量评估器现在默认取共享运行cap0.30，且支持 `--cap`，整形与`at_cap_ratio`口径一致。新增边界用例与文档/证据已更新。
- 上一轮PCM直连统计与控制器重复路径检查仍在：PCM输出积累握把/扳机量化动态、映射削波/软整形及消费者包计数，诊断摘要读取字段。2026-12-10 测试夹具将明确 sandbox `EPERM` 改为 skipped、修正文案断言后，全量 CTest 两次均 **44/44通过**；最近完整日志 `evidence/offline-pcm-reader-20261209/ctest-full-20261210-streaming.log`。被跳过的系统级 socket/credential 行为仍未在本 sandbox 验证。没有启动 Moonlight、消费者、音频采集或马达输出。
- 只读环境检查：`/dev/hidraw8` 可见，但没有准备转发 socket；替代临时路径上的协作租约探测为空闲。默认运行时租约位于只读沙箱挂载上，无法读取。现有客户端为 SHA-256 `a90ca476…`，与诊断构建清单的 `d50f060e…` 不匹配，因此 PCM 诊断预检拒绝继续；未重编、未启动客户端。完整检查见 `evidence/direct-pcm-offline-20261209/environment-check.json`。
- PCM 弱信号增强已优化并接入 UI/profile：`pcm_grip_boost` 1–4，默认 1（关闭），默认增强目标 0.06。新实现用当前块峰值约束增强增益，不放大低于噪声门限的块，避免包络滞后导致新增削顶；较强块不衰减，左右声道共用增益。PCM 扳机也使用增强后的信号。16 段录音各前 1 秒的离线对比及条件见 `evidence/pcm-envelope-optimization-20261209/README.md`；未验证实机手感或浏览器交互。Python 64 个测试文件、CTest 41/41、网页基线门控 5 项通过。已有配置默认不启用。
- 全局运行上限 `SAMPLE_CAP = 0.30`，线路准入上限 `WIRE_CEILING = 0.30`（`tools/safety_limits.py`）。两个 profile（`generic-audio-trigger-candidate.json`、`user/custom-audio123.json`）的 `sample_cap` 与 `trigger_sample_cap` 都是 0.3。改动前备份在 `evidence/config-backups-20261209/`。
- 用户报告以 `bash tools/probe_level.sh 40 40` 的实机测试为依据，将全局上限定为 0.30，并反馈等级越高增幅越不明显。仓库另有一条 level 40 记录 `evidence/cap-ramp-probe-20261209T050338.109934Z/result.json`：发送 1047 报告、信号停止、RAM 未变、清理无错误；不能断定该记录就是用户所指的那次运行。记录中的运行上限 0.1、探针上限 0.5 是当时设定。按当前代码 level 40 幅度约 0.314，超过 0.30，已被拒绝。
- 实机发热数据未记录；主观反馈不等于温度或持续运行验证。
- 探针上限 `PROBE_AMPLITUDE_MAX = 0.30`，可运行的最高整数级为 level 38（幅度约 0.298）。
- 下文较早的状态与数值按历史记录阅读；个别工具保留低于全局上限的独立限制。

离线文档与测试同步（2026-12-09，无硬件操作）：最近 Python 测试 64 个文件全部通过，CTest 41/41 通过。以下新增功能经过离线测试，相关新增模式的手感尚未经过硬件验证。下方早期探针与映射研究条目记录当时过程，现行上限与实测情况以上方当前状态为准；数字 RMS 比率不代表实际电机强度或功率。
- 长PCM转换修复见 `evidence/offline-pcm-reader-20261209/`：既有28.26秒录音的索引1,126,473字节、PCM 5,425,920字节、5652连续包，旧工具以“recording exceeds bounded format”拒绝。现在读取上限为60秒/12000包，原始数据≤11.52MB、索引≤4MiB，校验实际帧数和时间戳跨度；普通震动混合器接受60,000个1kHz帧，事件仍≤2000，合成样本生成器也支持最长60秒。命令行通过可重复 `RecordingSource` 和惰性 `filter_stream` 流式处理，预设对比一次FIR遍历累积全部档位指标，旧列表 API 保留。对既有录音只读验证及预设对比结果：legacy0.03峰值0.031171、削波0、8级；universal_safe0.0545峰值0.056628、削波0、16级；content_150033出现24个通道削波样本；推荐universal_safe。临时60秒合成录音（12,000包、2,880,000帧）验证约12.45秒、转换约12.31秒，峰值RSS约43/47MiB，输出60,000帧。测试：录音模块26项中25通过、1项因socket `EPERM` skipped；PCM stress21项通过、质量10项通过；全量 CTest 44/44通过。
- `tools/evaluate_haptic_quality.py` 默认从共享 `SAMPLE_CAP=0.30` 读取上限，也支持显式 `--cap`；`shape_sample` 与动态 `at_cap_ratio` 均按同一cap工作。合成指标不代表主观震感。
- 本轮同步更正 `README.md` 中 soft shaping 的说明：其拐点为当前 cap 的2/3（当前0.30时为0.20），旧0.04仅对应历史cap0.06。
- `tools/trigger_curve.py`（`TriggerCurve`，单调 Hermite）；`live_grip --pcm-trigger-curve` 默认关闭。
- `tools/trigger_motor.py`（`TriggerMotor`，hold/pulse，尾音上限 1000 ms，pulse 在终点前静音）。已可选接入 `live_grip` 的 PCM 扳机分支，详见下文。
- `pcm_trigger_gain`：profile 字段（默认 0.3，范围 (0,1]），`tools/start_moonlight.py` 读取。
- `tools/sync_moonlight_exporter.py`：默认 dry-run，`--apply` 未执行。
- `tools/event_log_budget.py`：PCM 占观察日志 1 MiB 预算的 80%，按类型统计省略数，已接入 `moonlight_observe.py`。
- 明细已写入 `evidence/progress-summary.json` 的 `offline_trigger_docs_20261209`。
- 二值门控 `tools/binary_trigger_gate.py`（按压阈值 128、消抖 10 ms、释放尾音 150 ms，10 个测试）。
- 模式选择 `tools/trigger_mode.py`：未决用线性；连续 3 次干净 0→255 切为二值；出现中间值即切为线性并保持到 `reset()`（9 个测试）。`pair_gains()` 按左右两侧各自的选择器计算增益。
- `live_grip --pcm-trigger-mode {linear,auto}`，默认 `linear`，仅在 `--pcm-trigger` 下生效。默认路径不变。
- `live_grip --pcm-trigger-motor {off,hold,pulse}`，默认 `off`，需 `--pcm-trigger`，与 `--pcm-trigger-mode auto` 互斥。启用时 `TriggerMotor` 输出替代该侧的压力斜坡（不叠加）。尾音用 `--pcm-trigger-motor-release-ms` / `--pcm-trigger-motor-pulse-ms`（0..1000 ms）。曲线默认由起点/满点百分比生成三点（0/50/100 形状）。离线测试在 `tests/test_live_grip_trigger_mode.py`（9 个）。手感、曲线形状和尾音时长未经真机验证。
- 运行时采样上限现为 `SAMPLE_CAP = 0.30`（`tools/safety_limits.py`，2026-12-09 更新，见本节开头）。
- profile 键：`tools/start_moonlight.py` 的 `pcm_trigger_mode_args()` 读取 `pcm_trigger_mode`（linear|auto）、`pcm_trigger_motor`（off|hold|pulse）、`pcm_trigger_motor_release_ms` 与 `pcm_trigger_motor_pulse_ms`（0..1000）。键不存在时不添加参数。`auto` 与 motor 互斥。测试在 `tests/test_pcm_profile_gain.py`。UI 已提供这些 PCM 控件。
- `ui/app.js` 预览中的 `sample_cap` 与 `trigger_sample_cap` 已不再写死，改为读服务端 `state.policy.sample_cap`（当前 0.3）。
- 上限逐级探针：`tools/cap_ramp_probe.py` 每次仅运行指定侧握把的一个等级，具有基线检查、渐变和清理。当前幅度上限 0.30，最大 level 38；25 级以上需同级确认，单次最多 10 秒。用户报告此前运行过 level 40，主观反馈等级越高增幅越不明显；当前代码拒绝 level 40。具体记录与用户报告的对应关系未确认。任何硬件步骤均需事先明确授权。
- 映射与上限研究（离线）：13 份录音的历史分析显示幅度分布中包含较弱纹理与较大峰值。提高上限不能单独放大低于旧上限的样本；软限幅可改变峰值形状，但数字 RMS 和削波统计不能直接等同于主观手感、电机功率或发热。PCM 已接入可选软限幅，实际手感未验证。当前上限 0.30。
- 按压数据分析（离线）：9 条含压力的运行中分析了 5 条二值侧轨迹和 9 条线性侧轨迹；默认三次二值按压仅识别出其中一条二值轨迹，所选线性轨迹没有进入二值模式。样本量有限，模式识别为启发式，不能据此推断物理切换原因或一般误判率。报告见 `evidence/trigger-press-stats-20261209T035623Z/result.json`。
- UI 重构（2026-12-09）：去掉左侧栏和右侧会话栏；顶栏放品牌、配置标签、上限提示与运行徽标；会话控制改为吸顶的单行条；“声音与震感”页为 2×2 卡片（声音来源｜震感质量，DSP｜PCM），控件为左标签右控件的行；说明文字大幅精简。删除三个跳转按钮和 `jumpToControl()`。`pcm_trigger` 在 `pressure_linked` 关闭时自动取消勾选。已用无头 Chrome 检查 1440/900/420 px 布局和 PCM 控件的启用规则；未点击启动、停止、保存或基线按钮，未做硬件操作。
- UI 布局已按输出通路拆分（此条为重构前的描述）：`ui/index.html` 的 `card-dsp`（01，双握把 + 扳机 DSP，两栏）与 `card-pcm`（02，PCM 握把增益 + PCM 扳机），原处理卡片编号为 03。PCM 区块不再依赖 DSP 扳机开关，只依赖 `pcm_trigger` 与 `pressure_linked`。
- 新增可选 profile 键 `pcm_grip_gain`（默认 0.3，范围 (0,1]，`tools/settings_ui.py` 校验；启动器经 `pcm_gain_from_profile` 读取）。
- 上下文栏与握把提示中的样本上限文本由 0.06 更正为 0.10；现已改为读取服务端 `policy`，随运行上限变化。
- 后端 `tools/settings_ui.py` 的 `OPTIONAL_PCM_FIELDS` 与 `validate_pcm_trigger_values()` 接受 PCM 键，缺省时不影响现有请求。测试见 `tests/test_settings_ui.py`（21 个）。未经浏览器实际操作，未经硬件验证。
- 上述离线项的明细见 `evidence/progress-summary.json` 的 `offline_trigger_mode_20261209` 与 `offline_profile_trigger_keys_20261209`。Python 59 个测试文件全部通过，CTest 41/41 通过。

最新离线融合（扳机预览渲染）：新增 `tools/trigger_render.py`（纯函数：扳机预览电平 + 二值按压时间线 → 1 kHz 每侧样本，峰值钳位 ≤0.06，释放/无效静音，频率仅作元数据，不合成载波）与 `tools/render_trigger_preview.py`（离线 CLI，只读输入、只新建输出、拒绝覆盖与超上限，不开设备、不播放）。测试 `tests/test_trigger_render.py`(8) 与 `tests/test_render_trigger_preview_cli.py`(4) 通过。未接入实时链，未做任何硬件写入。
最新实机（2026-12-08，已授权）：修复 `watch_playback.py` 误用 include_sinks 导致监视器每次轮询抛错、音频被提前中止（根因）；陈旧序列号回退到唯一 Moonlight 流。仅握把、30 秒一轮完成，3750 报告、ram 未变、无 HID 失败；主观震感待用户确认，扳机路径未验证。
握把感受确认（2026-12-08）：Moonlight 上临时配置 gain=1.0 可感知；连续 10 轮×30s 无失败，SIGTERM 正常结束。已保存配置 gain 仍为 0.2512，未改动。扳机未验证。
PCM 握把增益定为 0.3（`tools/live_grip.py --pcm-gain` 默认值）。依据：0.1/0.3/0.6 的真机帧统计与用户感受，0.6 与 0.3 无明显差别；上限 0.06 不变。包络归一化未实现，待批准。
连续 PCM 握把（2026-12-08）：客户端 `XHAPTICS_FEEDBACK_PCM_CONTINUOUS=1` 连续导出（仅观察模式）；观察器 `--continuous-pcm --forward-pcm`（转发模式观察上限 3600 秒）；`live_supervisor --grip-source pcm` 多轮运行。已真机验证：单轮 30 秒（3750 报告、HID 失败 0）；5 分钟连续验证（观察器 300 秒 duration_limit，转发 37492 / 丢弃 900，8 轮返回码 0，信号停止）。未验证：1 小时运行、扳机、已保存配置中的 PCM 增益字段。注意：头文件改动后需手动触碰 includer 源文件（Makefile 未跟踪头文件依赖）。
运行上限已提高到 0.10（握把与扳机，用户确认），之后由用户改定为 0.30（见本节开头）：共享常量 `tools/safety_limits.py`；用户配置与通用候选配置已改并备份。0.06 保留在离线转换预设、探针、`native_rumble`（默认关闭）中。0.10 尚无真机发热证据，真机需逐步授权（10 秒起）。
离线开发（2026-12-09）：新增握把包络整形器（默认关闭，`--pcm-grip-head-db`）、导出器同步工具（默认只报告）、观察器日志预算（PCM 占 80%，按类型统计省略）、配置可选 `pcm_grip_gain`（命令行优先）、录制离线扫描工具。以上均为离线实现与测试，未做真机验证；`pcm_trigger_gain` 配置字段尚未加入。
验收清单草案 `evidence/acceptance-checklist-20261208/ACCEPTANCE.md`（按效果类定义“接近 DualSense”的判定标准，尚无任何硬件证据，判定人与盲测对照待定）。
观察汇总 `tools/summarize_observation.py` 新增 `adaptive.render_peak_estimate`（每侧 `level×0.06` 钳位上界，假定完全按下，因观察器不记录按压状态；仅为离线估计，不是真实按压门控渲染）。
上一步离线融合：修正 adaptive `0x05` 为停止，按字段解码 `0x21/0x25/0x26`，未知/无效静音，微动扳机要显式按下才给出候选振幅；不生成扳机输出波形。握把转换支持显式录音相对时间线 `--rumble-timeline` 和独立 `--rumble-gain`，到期/零时长清除普通震动、混合后统一限幅 0.06。已存真实 PCM + 合成普通震动的 5000 帧离线测试通过，峰值 0.03938、零削波；不证明实际两路同步、断流恢复或手感。未接实时链、未启动串流或马达。

**范围（2026-12-08 收敛）**：私人定制、不做跨平台维护；**仅 Moonlight 单流**。全局输出设备（Audio/Sink 混音）模式、`xhaptics-render-monitor` 及其构建工具已移除；旧 `audio_source_mode=system` 配置会被明确拒绝。原“主机音频选择器”界面已备份到 `ui-classic/host-audio-baseline-20261208/`（含文件 SHA-256），可在其他场景直接复用。运行时只用基础 `xhaptics-render`，同步 Moonlight 上游不再需要维护 renderer overlay。证据 `evidence/private-moonlight-scope-20261208/`。

**状态**：离线工具链已闭环，CTest **39/39**；补丁版 Nonary VRR 客户端已构建（实例感知所有权 + 有界诊断 + 有界记录），原 `Moonlight-VRR.AppImage` 与 `moonlight-vrr` 启动器**未改**。**当前没有本地手柄**，因此原生 PCM 观察、输入兼容、马达输出全部暂停——PCM 能力在“手柄到达”时才注册，无手柄则主机不会创建虚拟 DualSense，也就没有 PCM。

**已完成的离线能力**
- 增益：`tools/haptic_gain_advice.py`（区间）、`convert_haptic_pcm.py --gain-preset {legacy|universal_safe|content_150033}`、`--compare-presets`、`--recommend`；`gain` 是钳位前缩放系数(0..1)，输出恒硬限 cap 0.06。
- 会话判定：`tools/summarize_observation.py <dir>`（单会话结论/原因/根因假设）、`--scan evidence`（多次趋势）。
- 观察流程：`tools/moonlight_observe.py --preflight`（只校验）、`--prepare ... --summarize`（观察结束自动出 `verdict.json`）。
- 记录/转换：`--record-pcm-seconds 1..60` + `convert_haptic_pcm.py`（哈希/连续性校验、`--verify-only`、`--make-sample`）；命令行转换采用有界流式窗口，兼容 `load_recording()` 仍可供测试读取列表。
- 流式预设对比见 `evidence/offline-pcm-reader-20261209/streaming-preset-comparison.json`：一次读取完成三个gain统计，既有28.26秒样本结果与列表参考相等，推荐 `universal_safe 0.0545`（0削波）；stress测试21/21及全量 CTest44/44通过。最近一次仍为离线处理，未新增录音/输出。
- PCM滤波候选分析复现：`python3 tools/analyze_pcm_mapping.py --recording-root evidence --representative evidence/pcm-observation-20261209T095308.733897Z-18f8b2156bae --out evidence/offline-pcm-mapping-analysis-20261210/report.json`。输入只包含严格校验连续录音，所有失败/不完整目录在报告中列明并排除。候选不进入运行映射。
- 关键结论：150033 峰值 22542 → 内容相关推荐 0.0634、满幅通用安全 `cap/1.1≈0.0545`、旧默认 0.03 仅用 delta2（欠用级）。

**唯一未定位的关键问题**：会话 `pcm-observation-20261207T152757…` 收到 3882 条 `pcm_blocked`、0 条 `pcm_observed`、raw 0 字节；旧日志未开诊断，具体拒绝条件未知。已加 `--pcm-diagnostics`（每原因≤4条、无原始样本），**需要一次手柄在线的实机诊断复现**才能定位，不能靠离线猜。

**诊断版构建**：`evidence/pcm-self-heal-20261208/build.json`，binary SHA `7920c5dad30c9f3bb34a9779c12676a03ea80aea84b4242bdc5e332b8016b754`（含 observePcm/exportRawPcm/registerPcmSlot 符号）。观察入口默认校验此清单。**构建坑**：qmake 不追踪被复制进 build 树的 `MoonlightFeedbackExport.h`，只改 header 不会重编；改 header 后必须复制到 build 树并 touch 四个包含它的 .cpp（gamepad/dualsensehaptics/steamcontrollerhost/input），再用 `nm` 确认符号、`sha256sum` 确认哈希变化。

**下一步（手柄接上后，需明确授权，cap0.06、单轮≤30s）**
1. `--preflight` → `--prepare --pcm-observation --pcm-diagnostics --summarize`，用新打印命令启动，回车开始，读 `verdict.json` 与原因分布定位根因。
2. 短时 `--record-pcm-seconds 5` 取真实片段，`--compare-presets`/`--recommend` 选档。
3. 单独授权的短时播放（先左右脉冲再推荐档位），不做长跑。
**无手柄时**：只做文档收口、合成压测加固；“补丁客户端普通串流回归”可做但需你手动启动、不带观察环境变量。

最新诊断进展：152757录制会话accepted3888/pcm_blocked3882/observed0/raw0；明确客户端observePcm拒绝，但旧日志不知具体条件，不能断言root cause或说已修复。新增opt-in --pcm-diagnostics（需pcm-observation），header每进程每原因最多4条metadata，注册/reset/移除/receiver/disabled/invalid/lock/未注册/歧义/duplicate/outoforder等，字段owner/gen/received+previousseq，无raw。stderr同限额，observer记录pcm_diagnostic_samples但不计作accepted反馈/不触发观察计时。旧准入/物理抑制不变。独立VRR已重build，当前d50f060e41bbe006c4b9725ed711e378d92c1c724de587348def879fb1fd5820，原AppImage/launcher不改；入口默认attest evidence/moonlight-pcm-diagnostics-20261207/build.json。9pcm+10timing+9guard/37totaloffline以及cleanpatch/links/preSDLlicense过，未新stream/诊断/录制/马达。下一步用户正常退出旧patched，命令python3 tools/moonlight_observe.py --prepare --pcm-observation --pcm-diagnostics --player 0 --seconds 30，用新打印命令，不加record先定位。证据evidence/moonlight-pcm-diagnostics-20261207/。

历史记录能力实施记录（初版，2026-12-07）：`moonlight_observe` 默认只统计，PCM原始录制显式启用；之后录制上限在2026-12-09调整为1–60秒、最多12000包、11.52MB。包身份/时间/序号/连接代次校验、hash与包索引、默认不导出及不覆盖等边界继续有效。转换器仅离线处理，cap0.06，不归一化、不去DC、不播放、未按执行器校准；当前读取器上限与录制器一致，普通震动时间线混合也支持60秒，细节见本节开头和 `evidence/offline-pcm-reader-20261209/`。这段历史中的旧构建hash及10秒测试结论不代表当前客户端状态；原AppImage/launcher未被该构建替换。记录能力早期证据 `evidence/moonlight-pcm-recording-20261207/`。

最新基础实测已完成：用户明确确认原生直连震动已关并授权短测试；当前123基线092105...身份/config/RAM匹配，同一lease下左/右80Hz cap0.06各512ms、间隔2s，均64reports/rc0/cleanup[]/RAMtrue，lease释放。用户明确“左右正确，停止安静”。只证明本次握把路由/正常停止，不是nativePCM映射/扳机/游戏输入/长时验收。证据 `evidence/grip-route-acceptance-20261207/summary.json`、user-observations已追加。

最新观察器计时修复：用户120s多次在GUI准备期间超时。moonlight_observe --prepare默认wait-seconds600先绑定socket持lease等待，回车或首条有效反馈才开始seconds1..120；0等待保留immediate，stdinEOF/invalid不触发。计时开始原因/等待时长/观察时长/stop_reason写摘要，waiting_timeout明确observation_started=false，不算有效零反馈观测。自动保存evidence/pcm-observation-*/summary.json与1MiB有界events.jsonl，Ctrl+C/SIGTERM保存并释放socket/lease，旧socket命令不可复用。7项虚拟时钟/本机合成datagram测试及36/36通过，未动真实串流/主机/马达。用户主机DualSense HID+音频端点已在上轮只读看到，当前PCM非零仍未证实；不要把这次旧summary全零当作协议失败。证据evidence/observer-timing-20261207/。

最新入口不可见问题：主机apps磁盘仍5项且c123da8d...哈希未变，新增Observer存在；疑因服务尚未重载进程内目录。用户明确确认退出串流并批准一次重启，已执行ApolloService一次，SunshinePID184016→171740；配置不变，四端口47984/47989/47990/48010 loopback连通通过。State字段为null导致Get-NetTCPConnection -State筛选误导，未重复重启。客户端新目录是否出现未直接验证，需重新打开DXY-PC列表；不再添加重复入口。上次observer120s全零，客户端约149s后才launch串流，且launch controller bitmap为0，不能判定PCM不支持。接下来先确认应用入口/手柄在线，再新开有界观察窗口。未新开GUI/串流/马达，证据evidence/host-app-reload-20261207/summary.json。

最新主机变更已经用户明确选择“允许，仅新增入口”：运行Vibepollo2.17.3远程apps.json从4项到5项，新增XHaptics PCM Observer，uuid2ad974e2-8ae8-42e4-abca-7bac61e55e4a，dualsense-haptics=true、allow-client-commands=false、exclude-global-prep-cmd=true、无启动/准备/退出命令。原四项及其他顶层字段逐项一致，sunshinePID仍184016，服务未重启、未装驱动/改全局gamepad/开串流/马达。原子备份和审计留在主机Apollo/config，精确路径/前后哈希/回退条件见evidence/host-pcm-observer-entry-20261207/summary.json，工具tools/host_pcm_app.ps1默认Plan，Apply/Rollback都需精确revision。此次仅内存执行脚本，凭据不存项目，工具未安装远程。下一步是显式观察+人工打开patchedVRR刷新应用列表选择新入口，先验证USB音频端点和非零PCM，不能说已验收。现有AppImage与本机输出配置不动。

最新已实现显式PCM仅统计接收：header增加PCM_OBSERVE=1且必须同时socket+observe-only+selectedplayer，私有receiver就绪后到达时独立registerPcmSlot声明LI_CCAP_HAPTICS_PCM，不冒充物理renderer/hapticsAttached，不改type/input。所选slot多owner时拒绝，拔出/会话进出清注册及sequence、本地generation递增；协议无设备generation，不能保证旧网络包跨重连的绝对归属。receive优先observePcm，240帧上限、trylock、S16LE48k双通道peak/RMS/nonzero统计，无原始PCM存储或导出、无DSP/马达。observer校验metadata并统计pcm_observed非零包，区别blocked。生成器新--pcm-observation审计第4个input.cpp生命周期文件，四文件清单/完整和增量补丁build/moonlight-pcm-observation-patch，构建已应用增量并编译通过。最新binary588ae2f8ab9a9c71a026822dc850c3bb7e4e9e3a99561f9e49d2488e6854115d，113007456bytes；原AppImage/launcher不改。入口tools/moonlight_observe.py --prepare --pcm-observation --player0 --seconds30验证新buildmanifest/hash，持lease打印客户端命令但不运行。7PCM+8guards+11feedback、35/35总测试与完整cleanapply/links/preSDLlicense通过，未真实监听PCM/GUI/串流/改远程/抓输入/马达。证据evidence/moonlight-pcm-observation-20261207/。下文旧能力阻断诊断和旧buildhash均历史；下一步才是明确安排主机复合DualSense配置与只观察串流试验。

最新远程主机只读调查：用户授权SSH/PowerShell，已核对运行Vibepollo2.17.3、Vibeshine HID0.1.0.92、usbip-win2 running和随包文件、binary usbip_ds5/nonzero actuatorPCM/queue标记。无活动Sony复合设备/音频端点，配置无gamepad/dualsense覆盖；没修改远程任何配置/服务/驱动。关键客户端阻断：当前观察guard使DualSense attach=false，而gamepad只在hapticsAttached时声明LI_CCAP_HAPTICS_PCM；连接级feature存在仍不足以让主机发PCM。下一步必须先实现独立显式PCM仅观察能力、离线协商/槽位寿命测试，不能直接让APEX冒充具备物理DualSense renderer；再经明确授权才改主机配置及真实串流。凭据不写文件。证据 `evidence/windows-pcm-readonly-20261207/summary.json`。

最新观察保护扩展已完成：审计发现gamepad旧SDL探针、DualSense attach/PCM/speaker及Steam主机触觉/设置能绕过传统三出口。新增`tools/prepare_moonlight_observation.py`从固定HEAD读取三个源文件，按签名/输出所有权校验生成完整observation.patch及当前树incremental.patch；不改checkout，previous-manifest三文件hash变化须复核accept，无关工作改动拒绝。独立树已应用并增量build成功：binary SHA9b5854bec2379481aa0167468dc3ba02fa0ce19b5cd0b4afbcf2c5a6953d084b；原AppImage/launcher未改。header新增OBSERVE_ONLY=1，在socket显式opt-in时抑制所有玩家的已审计反馈、仅导出selected；防cap探针，selected DualSense后端不创建，PCM/speaker/Steam只记录blocked类型。LED/传感器/驱动初始化/外部应用不保证全局屏蔽。`tools/moonlight_observe.py --prepare --player0 --seconds30`核对build哈希、持输出租约、开私有临时observer并打印patchedVRR命令，不自动启动GUI；直接listen也租约互斥。仅无设备夹具11+6专项、34/34全套及预SDLlicense验证，未实际观察游戏/开GUI/串流/输入grab/马达，旧overlay继续禁用。证据`evidence/moonlight-observation-20261207/`。下方旧三入口范围/835a初次build哈希为历史。

最新下一步已完成独立完整VRR构建：Nonary固定93c43e74e7eacf1a2d37c22d26891c765153d0c4，build/moonlight-vrr-source独立clone+递归submodules，仅gamepad7行出口+header改动；build/moonlight-vrr-compile/app/moonlight已编译链接。初次缺系统Vulkan头，shadow qmake递归加源码固定的Granite/khronos/vulkan-headers/include后通过，不装包不禁用VRR/Vulkan/Wayland/VAAPI。ELF SHA256=835a70273235eb5a8fc65c6a110731c67d36a5205bcb18d1c1c4e8853d09da77，112958496bytes，所有动态库找到、exporter符号已链接；仅运行源码确认在SDL前提前返回的--lz4-license，及纯CPU上游摇杆合并/9反馈测试，不开GUI/串流/设备。原AppImage及launcher哈希未变。不是AppImage/部署，不宣称VRR输入/实时反馈验收。下一阶段先审计Nonary额外反馈路径再显式安排只观察测试，旧overlay仍禁用；证据evidence/moonlight-vrr-build-20261207/，README有复现构建参数。

最新用户明确要求Moonlight使用VRR并方便同步上游。已找到真实入口`~/.local/bin/moonlight-vrr`→`~/Applications/Moonlight-VRR.AppImage`及Nonary桌面项，区别于/usr/bin发行版；AppImage精确commit未知，未替换/运行它。反馈补丁工具改为支持`--source-tree`实际HEAD和`--check`无写检查，或`--download-source --repo Nonary/moonlight-qt --ref REF`解析不可变commit（默认Nonary/master）。不再强制整文件等于官方6.2.0哈希，而校验3个唯一签名/物理出口/adaptive释放，保留函数体及VRR输入/渲染；输出完整含header的feedback.patch和来源/commit/哈希manifest。`--previous-manifest`对比三个函数体，无关VRR更新可过；反馈体变化须复核后显式`--accept-feedback-changes`，结构不兼容仍拒绝；不改/同步/提交上游树。实际Nonary93c43e74e7eacf1a2d37c22d26891c765153d0c4及官方v6.2.0均通过生成和git apply--check，9项反馈测试、33/33总测试。Nonary额外DualSenseHaptics/ControllerHaptics/SteamControllerHost路径未覆盖，不能宣称全部反馈接管，继续仅观察、不接马达。完整VRR客户端尚未构建/运行，原AppImage/隔离配置/ref/用户profile不动；维护流程见README，证据`evidence/moonlight-vrr-upstream-20261207/`。

最新任务按顺序完成Web布局重构和Moonlight出口原型。Web四区tune/processing/device/diagnostics，桌面运行右栏sticky、窄屏运行在前，保留字段ID/租约/确认/基线管理，折叠配置身份、命令、禁用原型；快捷跳转切区，校验打开无效字段区域，novalidate后JS显式reportValidity。1440/390px封闭夹具无横向溢出、保存/切区/跳转通过；截图模型不可读，不称视觉验收。

Moonlight本机6.2.0-3、SDL2接口。`tools/prepare_moonlight_feedback.py --download-source` 校验官方v6.2.0 gamepad.cpp SHA256=4c7f83d38335eb9131205fc0ac1ca56c85bf973a08fce650427c8b044a3e2f86，生成patched gamepad/header/diff/manifest到build/moonlight-feedback-patch；系统二进制与reference不改。`src/MoonlightFeedbackExport.h` 在握把/扳机/adaptive出口显式env opt-in，所选玩家导出Unix非阻塞datagram且永远抑制该出口物理转发（接收端失联不回退）；其他玩家保留原行为，输入处理不改。`tools/moonlight_feedback.py --listen --socket PRIVATE_PATH --player0 --seconds30`只观察、验证用户凭据/PID/时间/序号，不混合、不输出、不创建虚拟设备。完整patched客户端尚未构建/运行，观察器+header无SDL夹具7项通过；不能称Moonlight集成或原生震动已验收，旧overlay仍禁用。未来先独立构建patched客户端，反馈观察阶段保持本项目输出停止，再决定回调续时/失联和混合器接入。33/33offline，证据 `evidence/layout-moonlight-exit-20261207/`，NOTICE已补GPL归属。

最新便利性：`bash settings.sh` 现在 `--reuse --open --port18769`，私有per-project注册锁+认证/api/service探测复用已运行的同用户服务；端口冲突回退空闲端口，不按PID/端口盲目接管。旧未注册服务第一次需手动停止输出并Ctrl+C退出再升级。代码revision不同只警告，不自动重启/停止会话。`bash settings.sh --install-shortcut` 可选安装KDE应用菜单项（Terminal=true，不自动运行输出）。Web顶部新增配置重新载入和声音/震感/基线快捷跳转，重载保留选择但需确认丢弃未保存修改，清空输出确认，不热更新会话。7项服务回归包含不可输出的独立子进程复用，封闭假服务浏览器重载/取消/跳转通过；32/32离线测试，未创建真实音频或马达输出、未安装实际快捷方式。证据 `evidence/web-convenience-20261207/`。

最新09:11重复退出原因仍是待确认基线，而非新DSP崩溃：09:10 baseline-check成功（RAM5长度335→496、config61127→31421，其余身份/slot/RAM1/4/6一致），无adoption记录，123仍指向旧快照。不能替用户自动接受变化。RuntimeManager现在通过cycle_result校验只展示本session精确轮次错误并缓存；前端同版本已知不匹配阻止重复启动、提示检查后明确确认更新。新匹配预览或更新profile版本解除旧门控。31/31与纯JS门控测试通过，无新设备查询/输出，证据 `evidence/baseline-pending-restart-20261207/`。

最新故障修复：09:00启动前拒绝包含真实config state61127→31421差异，以及固件tuple/list相同值被直接比较为不同的诊断误报。`identity_comparison`统一固件序列比较，live_grip复用；baseline_manager同时修复真实protocol tuple被list-only校验拒绝的问题，mock测试改用tuple。真实配置/固件变化仍拒绝，未读真实设备、未自动改baseline或启动输出。请重启服务后用Web只读检查/差异确认。08:39另一次是scheduler_late（35.393ms写尾），本修复不解决它。31/31离线测试，证据 `evidence/firmware-comparison-fix-20261207/`。

最新：Web新增基线管理 POST `/api/baseline/check|update`，`tools/baseline_manager.py` 实现。检查须idle且获取输出租约，ReadOnly白名单+verified fd下两次完整一致读；预览绑定profile/revision/旧基线hash/新snapshot hash，120s有效。用户确认差异后再次读设备并复核文件，只有身份/固件/连接/活动槽位一致的自定义profile可仅更新baseline；旧snapshot、profile-before.json、adoption.json保留，不自动接受变化或启动输出。预置需先另存，运行中拒绝操作。31/31离线与封闭UI验证，无实机读取/采集/输出；新Web硬件流程未验收。人声新增 moderate（与strong相同启发评分，门限0.45/0.8、min_gain0.25、confirm3/hold3），比strong浅且短，仍误判音乐/纯音。现有balanced/strong不变，用户123任务开始即balanced，本次未改。证据 `evidence/baseline-management-20261207/`。升级须重启服务使用新链接。

最新运行修复：08:22UTC 123会话因config state不同在任何输出前拒绝。新读UUID/固件/连接不变，status[1]30499→61127、RAM5/6稳定变化（原因不明，不能直接归因微动或VAD）；两次只读快照一致。仅123 baseline改为 `evidence/readonly-20261207T082411.743920Z/snapshot.json`，保持gain0.0184/trigger0.8736/soft/strong等参数，配置RAM预检通过、恢复帧从快照离线规划，未输出。用户需刷新/重选123使revision更新。其他profile不自动改。证据 `evidence/profile-state-refresh-20261207/summary.json`。下方早期基线路径为历史，当前运行以所选profile文件为准。

人声抑制最新：新增 opt-in `voice_filter_profile=balanced|strong`，仍需 voice_vad 开启，旧配置默认 balanced，用户文件未改。strong 用30ms滚动窗口和较低音量依赖的未校准 band/ZCR 评分，门限0.25/0.5、最低增益0.03、确认2/保持10个默认10ms窗口；EOF或250ms失更仍释放。它压低整段握把/扳机而非分离人声，纯中频音调/音乐会误判。合成与封闭UI验证、CTest30/30，无新采集或马达输出，真实对白/音乐准确率未验收。证据 `evidence/voice-strong-20261207/`。

震感质量最新进展：新增 opt-in `peak_shaping=hard|soft`（UI/启动器/live_grip 已接通，旧配置默认 hard，用户文件未改）。soft 在增益后的 DSP 样本 abs<=0.04 不变，超过后平滑压缩趋近同一 cap0.06，既有 duty/VAD/压力衰减保留，不做增益提升/抖动/量化变更。queue 的 clip_ratio 仍是处理前样本对触达 cap，新增 output_at_cap_ratio 为处理后饱和；shaped 为超过 knee 的样本对。合成过载峰值平顶减少但 RMS 也降低，不得称已证明手感更好或解决量化纹理。29/29 离线、封闭浏览器保存/重载通过，未采集/未输出/未抓输入；需明确授权后同场景 unchanged-gain A/B。原生叠加继续禁用。证据 `evidence/haptic-quality-20261207/`。

**最新纠正：原生叠加已因实机输入失控禁用。** 用户启用后无法操作，代理在没有游戏虚拟输入接收确认前便 EVIOCGRAB 实体节点。已核对 session 后 SIGTERM 正常停止，代理/虚拟节点销毁、租约空闲、五轮 RAM 一致且清理无错。`custom-audio123.json` 仅将 overlay 改回 off；UI、启动器、监督器、live_grip、native_proxy 入口快速拒绝 overlay，不能重新运行旧代理。下面叠加实现描述仅为历史原型，不代表可用。下一步先非抓取识别/映射与消费者兼容验证，不能再无条件 grab。证据 `evidence/native-overlay-input-failure-20261207/summary.json`。

最新增加实验性原生叠加（默认 off）：`native_rumble_mode=off|overlay`、`native_rumble_gain=0..1`，UI 保存及额外虚拟路由/输入独占确认，CLI `--native-rumble-virtual-only`。显式 run 且只读基线通过后，session-owned `tools/native_proxy.py` 创建 BUS_VIRTUAL 手柄 **Flydigi XHaptics Native Overlay**，转发同 USB 实体 evdev 按键/轴、接收虚拟 FF_RUMBLE，不向实体转发 FF、不打开实体 HID；私有 socket 送到单一 live_grip 输出者，65/150Hz 载波与音频相加、总 cap0.06，仅握把，非官方 Fusion。代理跨30秒轮次存活，失联/停止/输入丢事件走清理；evdev grab 不屏蔽直接 hidraw 写，用户须关闭实体原生直连震动，仅对虚拟手柄启用。需要 evdev/uinput 权限、可能重新映射/重启游戏。28/28 离线及封闭浏览器验证，未创建真实代理/抓取/采集/输出，不得声称叠加硬件验收；说明见 README，证据 `evidence/native-overlay-20261207/`。已有用户全局音频会话未接管或停止。

项目位于 `/home/dxy/项目/flydigi-xhaptics`。Linux 原生链路为 **指定程序 / 所选输出设备混音 → PipeWire → Go DSP → 0x57 → 双握把/扳机**。现有本地浏览器 UI 已支持声音来源选择、设置、保存/导出/删除自定义配置、复制命令、显式启动/停止持续会话、运行状态、日志与诊断。

**软件功能实现和硬件验收必须分开。** 握把/扳机、压力联动、接收器和有界运行有本机记录；UI/生命周期与长时稳定性仍需用户主观停止及完整验收。最新程序选择/全局声音仅经元数据、离线和封闭浏览器验证，没有新增采集或马达输出。最近完整 CTest 为 **27/27**，证据 `evidence/audio-source-selection-20261207/ctest.xml`，不是手柄实测次数。

声音来源：UI 新增 `audio_source_mode=application|system`，程序按应用名+明确 serial 选择，系统按显式输出设备 node.name 选择；只允许播放流/Audio/Sink，绝不回退麦克风。全局是所选设备混音，不聚合多设备、不自动跟随默认输出。程序重启后流 serial 失效需重新选择；输出设备返回时监督器可重新解析同名 sink。旧配置缺字段保持唯一 Moonlight 流语义。配置运行中不热切换。

全局 DSP：`python3 tools/build_audio_renderer.py` 或 CMake `audio-monitor-renderer` 目标生成 `build/native/xhaptics-render-monitor`，通过 Go overlay 扩展显式 Audio/Sink 目标，不改参考源码和原 renderer；MIT 归属见 NOTICE，哈希见 `build/native/audio-renderer-overlay/build.json`，全局会话对该二进制指纹校验。升级需退出旧设置服务、重新 `bash settings.sh` 使用新链接（新增后端接口，不能只刷新旧页面）。

已定位用户全局列表为空的直接原因：旧服务 `/api/audio-sources` 返回 404，而本机元数据可枚举内置输出设备。前端现明确提示重启旧服务，分开显示程序流/设备数量。页面以 localStorage 记忆同源（含端口）已选 profile ID；刷新恢复，删除时回退。未保存参数、原生震动确认和输出启动不持久化。验证使用不可运行硬件的假服务，证据 `evidence/ui-source-refresh-20261207/summary.json`。

先读本文件，然后读：

1. [README.md](README.md)：使用说明、历史实验与限制。
2. [progress-summary.json](evidence/progress-summary.json)：机器可读进度。历史键保留早期状态，优先看 `current_status`、`ui_runtime_control`、`supervisor_session_journal`、`upstream_absorption_audit`。
3. [user-observations.json](evidence/user-observations.json)：用户实际感觉和停止反馈；包写成功不替代这类反馈。
4. [NOTICE.txt](NOTICE.txt)：许可、固定依赖与归属。
5. [upstream absorption assessment](evidence/upstream-absorption-20261207/assessment.json)：最新上游吸收范围及占空比保护缺陷。

本次交接整理仅核对文件、配置与既有测试报告；没有重跑采集、发送身份查询、驱动马达或新增实机结论。

## 2. 目标、当前范围与协作约定

最终目标参考官方 X-Haptics：总开关、握把/扳机关闭/纯净/全感/声感、原生增强与音频补充、预设/强度、自动增益、人声抑制和配置管理。**当前只完成音频声感主链及部分设置，完整四模式和 Fusion 仍未实现。**

用户使用 Moonlight VRR 串流；远端《漫威蜘蛛侠 2》曾用于测试，游戏名来自用户标注，不是本地识别结果。当前方向是**通用化、手动选择配置，不做自动按游戏切换**。不要从本地 Moonlight 进程名推断远端游戏。

用户希望直接推进常规开发，避免重复确认。先只读核对、给出证据，再做最小修改；已有明确授权范围内持续完成工作。实现 UI 启动能力不等于授权助手自动点击它做硬件测试，旧短测同意也不应被扩展为自动长测。需要实际采集/输出时依据当前会话的明确授权；UI 中用户勾选确认并主动点击启动属于显式操作。

## 3. 必须保留的边界

- 正常样本上限 **0.06**，单个输出轮次 **1–30 秒**。持续模式是多轮循环，不能描述成已验收的无限长单会话。
- 硬件入口必须显式 `--run --rumble-off`；后者是用户声明已关闭 Moonlight 原生震动，不是程序独立验证。不要让其他桥接程序和本项目重复写马达。
- 不刷固件、不恢复出厂、不改身份、不写手柄持久配置。`--allow-high` 仅供用户明确同意的特殊扳机探针，正常 profile 不用。
- 不绕过型号、features、固件、UUID、配置状态或 RAM 检查。有线/接收器切换必须重新采集并选择正确基线。
- 不修改 `reference/*` 源码。不能将其他型号、上游报告、离线算法、UI 截图或模拟进程结果写成本机硬件通过。
- 不接管/强杀其他 PID，不批量关闭用户服务。UI 只停止自己启动的监督器，外部实例由用户回原界面或终端停止。
- 保留原始失败记录与历史用户反馈；推导分析另存，不改原始结果。日志中的“进程退出 / RAM 一致 / 非中性报告”均不证明机械有感或已安静。

## 4. 环境、设备与资源

最近记录环境为 Surface Pro 8、EndeavourOS/KDE/Wayland/PipeWire、zsh；历史内核为 `7.3.6-arch1-1-surface`。接手后重新检查实际环境，不假定节点编号或当前连接状态。

| 项目 | 最近已有证据 |
|---|---|
| 官方识别名称 | 绝区零 妄想天使 触觉反馈精英手柄；用户称飞智 6 Pro |
| USB 家族 / 型号 | VID `37D7` / PID `2502`；SKU 153 / deviceType `0x99` |
| 固件 / 能力 | 主固件 9.0.8.6，原始字段 `0x9086`；features `0x9f` |
| 最近选定连接基线 | 接收器 `connection_mode=1`、接收器固件字 1289 |
| 有线历史基线 | `connection_mode=0`、接收器固件字 0；同一 UUID/RAM 不表示连接基线可通用 |
| 当前默认基线文件 | `evidence/readonly-20261207T044143.683945Z/snapshot.json`（2026-12-07 只读刷新；dongle/1289） |

以上是保存的记录，不是本次重新读取的设备身份。`/dev/hidraw2` 只是旧示例，拔插后会变。

官方资源当前依赖 Windows 分区：

```text
/run/media/dxy/Win11ProW X64/Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1/
```

预设在其 `extracted/{app}/config/x-haptics/dsp_profiles/` 下，`{app}` 是字面目录名。写交接时路径可读，但 ntfs3 挂载实际为 **rw**，不是早期交接所说的只读挂载；开发过程只读这些资源，不改文件或挂载方式。换机器/系统后先确认挂载路径，不能把 `C:\...` 当 Linux 路径使用。

第一阶段应读 `第一阶段分析报告.txt`。安装包为 Flydigi xHaptics Engine 5.0.2.12，SHA-256：

```text
097a867c9192c7b3104cd07ef6c2e0fdde31a2c7884a76dcdf885f200a89b0b8
```

170 个发布文件的长度/哈希曾全部匹配；目录含清单自身共 171 个文件。没有运行该安装包或固件工具，曾正常启动原已安装的官方引擎。官方认证接口未绕过，API 字符串候选不等于已验证接口规范。

## 5. 构建与日常入口

### 构建及离线测试

```bash
cd '/home/dxy/项目/flydigi-xhaptics'
cmake -S . -B build/native -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build build/native --parallel 4
ctest --test-dir build/native --output-on-failure
```

已有 renderer 位于 `build/native/xhaptics-render`，来自固定 OpenFlydigi 源码；普通 CMake 构建不应被假定会重新生成这个 Go 工具。23/23 是最近报告中的测试任务数，其中含模拟、临时文件、HTTP、短时普通 Python 子进程和 flock 测试，不包含实际音频/马达验收。

### 启动 UI 服务，不自动输出

```bash
cd '/home/dxy/项目/flydigi-xhaptics'
bash settings.sh
```

脚本选择 loopback 空闲端口并打开浏览器。无自动开浏览器需要时：

```bash
python3 '/home/dxy/项目/flydigi-xhaptics/tools/settings_ui.py' --port 0
```

使用终端本次打印的完整链接。端口和会话令牌会变化，不抄用聊天旧链接，也不把令牌写进交接。页面 GET 会读取配置/记录；诊断还读取 PipeWire 节点元数据和 sysfs，不录音、不打开 HID。真正输出仅由明确确认后的启动 POST 触发。

### 不采集、不输出的检查

纯文件诊断：

```bash
python3 tools/run_diagnostics.py --limit 12
```

只检查启动参数：

```bash
python3 tools/start_moonlight.py \
  --profile profiles/generic-audio-trigger-candidate.json --print-command
```

后者需要当前唯一 Moonlight 播放流，读取其节点元数据，但不采集、不打开手柄。**去掉 `--run` 而不加 `--print-command` 仍会采集和运行 DSP，不能当作离线检查。**

### 仅供明确授权后执行的输出命令

持续运行：

```bash
python3 tools/live_supervisor.py \
  --profile profiles/user/custom-audio123.json \
  --seconds 30 --cycles 0 --run --rumble-off
```

短时测试：

```bash
python3 tools/start_moonlight.py \
  --profile profiles/user/custom-audio123.json \
  --seconds 10 --run --rumble-off
```

可把 profile 换成默认通用候选；当前实际启动的自定义文件是 `profiles/user/custom-audio123.json`，已修复到 2026-12-07 新接收器基线并通过只读预检。`profiles/user/custom-audio.json` 仍指向旧基线，不要直接启动，需先重新保存/刷新。`--cycles 0` 持续循环，Ctrl+C 停止。每轮清理/校验会有停顿。UI 监督器 `supervisor.log` 已按大小轮转（`tools/log_rotate.py`，256 KiB×2），per-cycle 证据目录与 `events.jsonl` 仍未轮转。不要复制 `events.jsonl` 中带内部 FD/轮次标签的子进程 argv 去手动运行。握把输出开关：profile `grip_output`（默认 true）→ `live_grip --no-grip`；关闭时握把列仍使能但发中性样本（握把 DSP 仍运行），UI GRIP 开关与 `settings_ui` 字段已接入。无头浏览器已复核开关/预览/校验，并修复了 `slug` pattern 在 `v` 正则下报错（`-`→`\-`）；证据 `evidence/grip-toggle-browser-20261207/`。仍缺实机主观静音确认。

## 6. 配置与 UI 行为

唯一保留的项目预置是 [generic-audio-trigger-candidate.json](profiles/generic-audio-trigger-candidate.json)：握把 `hpss-balanced`、自动增益 `responsive`、gain 0.3；扳机 `hpss-punch`、gain 0.5333、auto 路由；压力联动与占空比原型开启，VAD/Fusion 关闭，样本上限 0.06。它是候选，不是跨游戏推荐配置的验收结论。底层 gain 不等同官方 UI 百分比。

用户要求删除的两份 `moonlight-spiderman2*.json` 已移出预置目录，证据归档于 [removed-presets](evidence/ui-runtime-20261207/removed-presets/archive.json)。不要把它们恢复成可选预置；历史游戏测试与来源归属仍保留。自定义配置在 `profiles/user/`；删除移入 `.trash/`，可手动恢复。当前 UI 管理中正在运行的配置须先停止再删除。

UI 启动只接受已保存的 ID/revision，必须明确勾选 Moonlight 原生震动关闭；管理器和监督器分别复核版本。运行配置名称/版本与编辑区独立显示。切换编辑对象不热更新运行参数；保存改变文件后，新监督器在下一轮前停止，应用新值需重新启动。

UI 只控制当前服务启动的 Popen 子进程。外部输出占用时拒绝重复启动，不接管旧 PID。停止发送 SIGTERM 并等待清理，不强杀硬件进程；“停止中”不等于已安静。关闭/刷新标签页不会停止；设置服务正常退出会停止并等待，服务异常消失的生命周期管道 EOF 也会请求监督器停止。此链路只经过离线/模拟进程验证，尚需硬件验收。

## 7. 架构与关键文件

```text
设置 / profile
  → UI RuntimeManager（可选）
  → live_supervisor（会话、配置指纹、租约、循环）
  → live_grip（唯一一轮输出所有者）
      Moonlight 播放流 → 两个 Go -stream renderer → 波形队列
      只读 LT/RT → 压力门控 / 握把压低
      可选 VAD / duty guard → 路由、量化、0x57 → hidraw
      结束：中性、关闭路由、运行时恢复、RAM 复核
```

| 文件 | 作用 |
|---|---|
| `tools/settings_ui.py`、`ui/` | loopback 设置/API、鉴权、配置文件保护、页面 |
| `tools/runtime_manager.py` | 显式启动/停止自己的监督器、实际配置版本、日志尾部、生命周期管道；stdout 经 pipe+pump 进轮转器 |
| `tools/log_rotate.py` | UI 监督器 `supervisor.log` 大小轮转（默认 256 KiB×2）；子进程 stdio 契约不变 |
| `tools/live_supervisor.py` | 每轮重解析音频源、配置/资源指纹检查、重连等待、停止转发；每轮子树 CPU + 采样 RSS；`--keep-cycles` |
| `tools/session_record.py` | 独立会话目录、准确轮次归属、事件与原子摘要；`events.jsonl` 轮转、资源汇总、`prune_cycles` 去 trace |
| `tools/output_owner.py` | per-user flock 租约、父子继承、占用查询 |
| `tools/live_grip.py` | DSP 队列、8 ms 调度、输出准入、混合、清理及遥测；`write_latency` 关联与 `dynamics` 统计 |
| `tools/controller_selection.py` | 根据实际打开的 fd、身份、UUID 选择设备，不绕过能力检查 |
| `tools/trigger_route.py` | 单条扳机列的 auto/both/stereo/left/right 路由与帧检查 |
| `tools/pressure_input.py`、`pressure_mix.py` | 不 grab 的 LT/RT 读取；10% 起、20% 满；握把最多压低 20% |
| `tools/voice_detector.py`、`vad.py`、`voice_gate.py` | 启发式语音分数和后续衰减；非官方检测器、非人声分离 |
| `tools/duty_guard.py` | 峰值保持包络判据的持续高输出降幅；零交叉缺陷已离线修复 |
| `tools/run_diagnostics.py` | 既有记录与会话摘要读取；展示 write_latency/dynamics/clip_ratio 与资源汇总；CLI 本身不查音频或设备 |
| `tools/hid_writer.py` | 已失败的有界写线程原型；当前 runtime 未接入。A/B 证明 controller claim 跨线程冲突；若再做隔离需独立进程/所有权重构 |
| `tools/native_rumble.py`、`src/FeedbackTapMain.cpp` | FF_RUMBLE 回退混合骨架，不是 Fusion 或完整原生反馈接入 |

代码每 8 ms 打包 8 组 `(trigger,leftGrip,rightGrip)`，中性为 `0x80`；实际量化遵循 `gpa6.quantize()`，不要替换成未经对照的简化公式。代码设计对应 1 kHz 波形样本，不能把 125 Hz 发包率当作样本率，也不能据此声称测得了马达机械带宽。没有官方 USB PCAP，主机 trace 不是 USB 抓包。

### 会话与锁

`evidence/supervisor-<UTC>-<随机ID>/` 包含 `manifest.json`、`events.jsonl`、`summary.json`。每轮预分配唯一运行目录，结果须匹配 session ID/cycle/run ID，缺失、损坏或错属则停止；不再使用“最新结果目录”推断自己的子进程结果。

manifest 保存源/有效配置及配置、预设、基线 SHA-256；资源只记路径与哈希，不复制厂商文件。轮前指纹变化停止，不自动热更新；校验不是文件系统事务。会话经过时长包含等待，流循环累计包含中性样本，流循环间隔包含清理/重连/启动，均不等同机械震动时长或停顿。

`summary.json` 另记每轮子树 CPU（`RUSAGE_CHILDREN` 差分）与采样 RSS（子进程+直接子进程 `VmHWM`），仅用于容量/性能判断，不是机械或热指标。`events.jsonl` 达 4 MiB 轮转为 `.1`；`--keep-cycles N`（默认 0=保留全部）会对旧轮次去掉 `result.json` 的 per-write `trace` 并删除 `renderer.log`，保留指标并标记 `trace_stripped`。这是显式 opt-in，UI 固定命令未启用，不要在未说明时把原始证据当已清理。

全局租约覆盖新版 supervisor/live_grip 的轮间及重连等待，UI/监督器/子进程继承同一打开文件描述。父死子活仍持锁，子退出不提前解锁父。旧版本、探针、其他应用不参与这把锁；设备原有 claim 仍保留。锁文件/PID 或摘要 `recording` 不证明进程存活。

身份/RAM 不匹配优先停止；设备/压力输入丢失可等待后重新校验；音频停滞、未确认的成功、外来/缺失结果不得无条件续播。停止等待清理，不强杀硬件子进程。`--cycles N` 统计所有子进程尝试，失败也计数。运行后的 RAM 读取现用 `read_ram_after()` 对结构性错误做有界重试（4×1 s）；持久错误仍停止、内容变化仍判 `ram_unchanged=False`，不放宽真实变更（见 `evidence/ram-verify-retry-20261207/`）。

### 诊断语义

`renderer.log` 的 `input peak` 才是采集输入；`queue.source_peak` 是 DSP 输出。两个 renderer 共享日志，不能凭结束顺序猜握把/扳机归属。缺失显示未知，不补零。UI 峰值是每轮结束后的汇总，不是实时电平。最近运行列表不是单一会话记录，不能直接累加成连续在线时长；缺少结果的目录也不能当成活进程。

## 8. 已有证据与验收边界

| 证据 | 能说明什么 | 不能说明什么 |
|---|---|---|
| `user-observations.json`、`live-grip-20261206T121034.411764Z` | 用户确认 gain 0.3 握把可接受、输入正常、结束安静 | 通用跨游戏或官方等效 |
| `live-grip-20261206T143324.589648Z`、对应用户反馈 | 扣动 L2/R2 时 0x57 扳机有感，0.06 上限足够 | 静止扳机应有感、所有路由/强度均验收 |
| `live-grip-20261206T151210.270512Z` | 右侧 auto 路由及压力输入有线级记录 | 完整左右分离度/机械频响 |
| `live-grip-20261206T152015.715085Z` | 旧监督器热重连后完成有界周期的记录 | 新 RuntimeManager/租约/生命周期链路已验收 |
| `live-grip-20261206T153455.942858Z`、接收器基线 | 接收器模式有界输出记录 | 当前仍是接收器，或所有无线模式兼容 |
| `live-grip-20261206T164639.709792Z` | 两路原始输入峰值为零、报告中性 | 当前一直静音或应该盲目加增益 |
| `live-grip-20261206T172423.933296Z` | 一轮 30 秒、非零输出、队列无丢弃/过期/欠载，写入无失败 | 30 分钟稳定或用户主观手感验收 |
| `live-grip-20261206T172456.679217Z` | 压力输入丢失的异常记录 | CPU 性能不足的结论 |
| `evidence/ui-runtime-20261207/ctest.xml` | 23/23 离线任务通过 | UI 真实停止后马达安静 |
| `evidence/ui-runtime-20261207/browser-check.json` | 按钮/确认/状态/删除保护等浏览器交互；启动请求全部拦截模拟 | 真实服务已经启动/停止设备 |

其他软件阶段证据：`evidence/supervisor-sessions-20261207/`、`audio-diagnostics-20261207/`、`voice-offline-eval-*`。日期名是归档标签，具体运行时间看 UTC/单调时钟字段。

## 9. 关键缺陷与未完成项

### 占空比保护的零交叉缺陷（已离线修复）

`DutyGuard` 从 DfoVibration 的“>85% 持续 10 秒，降至 60% 持续 5 秒”思路独立重写，阈值相对 0.06。早期实现按逐样本检查，任一低于阈值的样本都重置持续计时，因此 80 Hz 满幅正弦在零交叉处不断被打断、12 秒也不触发，而恒定 0.06 会触发。

已改为**峰值保持包络判据**（瞬时起、0.5 s 指数释放）再与同一上限相对阈值比较。离线探针确认恒定/80 Hz/20 Hz 满幅正弦均触发、低幅与间歇输入不触发（见 `tools/probe_duty_guard.py`、[probe-fixed.json](evidence/upstream-absorption-20261207/probe-fixed.json)、[assessment.json](evidence/upstream-absorption-20261207/assessment.json)）。

因此现在可以说“保护判据已按波形能量/包络修正并通过离线合成探针”，但**仍不能写成“等效能量/热保护已有效”**：释放/冷却常数需按真实热/机械行为复核，未做真实长时或热验收。默认通用候选仍开启该原型；不要擅自提高输出上限来弥补。

### 动态统计（已离线接入）

`tools/dynamics.py` 为 DSP 与 PCM 输出路径逐列写入握把/扳机浮点峰值、RMS、波峰因数、达到当前采样上限的样本数/比例、编码样本数、量化归零数/占比、使用级数及最小/最大 delta。DSP 队列仍记录缩放后削波比例；PCM 的 `result.pcm_mapping` 另记录 FIR 映射削波比例和软整形样本数，`result.pcm_consumer` 记录接受/拒绝包、帧与凭证不匹配数。运行诊断读取这些字段；没有样本时比例保留为未知。旧 0.06 cap 约 16 个编码级是历史动机，现行 cap 是 0.30，动态统计从当前 cap 读取。定向离线覆盖通过；没有真实 PCM 直连输出记录，尚未用于实机纹理评估。

### VAD、动态和细腻度

- 启发式 VAD 依赖中频能量、过零率和音量，不是训练概率。1500 Hz 纯音提高幅度也会触发衰减；真实对白/音乐/动作未验收。默认关闭。
- 门控参数对照过官方 JSON，但插值/迟滞与官方运行时等价性未验证。EOF/读取失败立即解除衰减，250 ms 失更后也解除，仍受原有输出上限限制。
- 0.06 上限配合当前 8 位量化约使用 16 个编码值，微弱变化可能消失。需要削波比例、量化归零比例、动态范围与瞬态统计；峰值到达上限不能证明持续削波。
- 旧 87 轮记录显示单次写尾延迟最高约 29.9 ms、下一帧迟到最高 23.68 ms（中止阈值 24 ms）、`late_after_write_ge_6ms` 4 次。本次同步 A/B 轮为均值 1.975 ms、最大 9.398 ms、最大迟到 3.383 ms、无慢写后迟到；一轮不能否定旧尾延迟证据。
- 简单 HID 写线程 A/B **失败并撤回 runtime 接线**：主会话线程全程持有 `ctrl.claim()`，写线程首个发送即 `DeviceBusy: another thread is using /dev/hidraw2`，实际波形写入 0。监督器/启动器不再暴露该功能；旧直连参数在设备打开前快速拒绝。正确隔离需独立进程拥有 controller/claim，或更大的 claim 所有权重构。证据 `evidence/hid-isolation-ab-20261207/`。
- 两个 v1/v2 握把预设因 HPSS band schema 被 renderer 拒绝，不能把“文件存在”当作兼容。
- 原生震动单一拥有者接入、Fusion、完整四模式仍未完成；现有回退载波不是 Fusion。

## 10. 官方引擎与上游吸收范围

### 官方 Flydigi 5.0.2.12

已分析预设/配置、PE 导入、模式观测和强度差异。握把四模式的 fusion/grip 位有官方页面切换证据；扳机独立映射未完整采集。官方扳机 UI 100% 并非统一 gain=1，不能全部简单除以 100。运行时游戏 Profile Collection 与本地调试模板不同。

可继续把官方作为行为对照：同一原创输入、相同设置、合法界面授权，比较输出包络/频谱/时序/混合。当前 Go renderer 是参考研究实现，不是官方代码；相同参数不保证相同效果。官方 EXE 为 Windows PE，不能简单改名变 Linux 原生。包内 Silero 模型版本、预处理与许可未完整核对，不能默认可分发或已接入。没有真实官方 USB PCAP，不要承诺完全一致或绕过 401 认证。

### 开源与外部参考

| 来源 | 当前用途 / 固定提交 |
|---|---|
| OpenFlydigi | Go DSP 和 Python GPA6 后端；`585ddf88bcc19ed308b9cbb91f921e225b8828dc`，本地只读 |
| ApexSenseBridge-Linux | 原生协议/枚举/hidraw 传输及参考；`05e3c279091aef44d7655f18fff61195ad7eee20`，本地只读 |
| senxppp/flydigi-xhaptics-bridge | 协议/稳定性思路参考，无直接源码依赖；审计 `ad632e09e4a3744a9195ce9450d153c7bf948168`。独立写进程、帧心跳分级恢复和 Windows USB/IP 整链未移植；不照搬 APEX 5 的命令到本型号 |
| 118coder/DfoVibration | 仅保护思路重写；审计 `82581a2a07032dc2290b58c55e93541070734708`。最新音频 DSP、非线性动态映射、Smart/B、C 模式背景/事件门控未移植；上游输出强度包络不等于本项目采样波形 |

上游版本以后可能变化，继续吸收时重新核对。审计材料在 `evidence/upstream-absorption-20261207/`；源码仅静态阅读，不是本机效果验收。项目 GPL-3.0-or-later，参考中 MIT 文件保留各自声明；DfoVibration LICENSE 将原项目 MIT 与新增/修改 CC BY 4.0 分开声明。厂商二进制/模型/专有预设不加入新源码分发；具体复用依文件许可与 [NOTICE](NOTICE.txt) 处理。

### 停止后再次启动（2026-12-07 修复）

前端不再在启动/active 轮询时清空用户的原生震动关闭确认；同页停止清理完成后可再次点击持续游玩，刷新仍需重新勾选。普通子进程重启回归及封闭浏览器模拟通过。首次浏览器拦截错误导致误启动，已停止本服务会话并确认三轮记录 RAM 一致、清理无错；详情 `evidence/ui-restart-20261207/summary.json`，不得称为授权硬件验收。

## 11. 下一步建议

1. **保护判据与动态统计已离线完成**：占空比改为峰值保持包络判据并补削波/量化归零/波峰因数统计；下一步在真实采集上复核释放/冷却常数并用动态统计评估纹理细腻度。
2. **短时 UI 实机验收**：用户准备并明确授权后，验证正常启动/停止、重复启动拒绝、断流、断连/重连、服务退出。输入正常、可控输出、停止安静、无旧波形重放分别记录；新控制链路目前未通过这些验收。
3. **写尾延迟与长时验收**：线程隔离 A/B 已否决；当前保留同步写。若尾延迟仍不可接受，下一阶段应先设计“独立 writer 进程拥有 controller/claim、心跳、身份与清理”的架构，不再重复线程方案。随后 10/30 分钟会话验证 CPU/RSS 采样、`--keep-cycles` 与轮转，并决定 UI 保留策略。
4. **细腻度与通用算法**：同场景对照软动态/攻击释放/瞬态保留/背景事件门控；VAD 先有真实标注材料再调。默认保持音频-only，不承诺“一套参数所有游戏”。
5. **官方行为对照与可选 Fusion**：先完善官方对照矩阵，再按需要单独做原生震动唯一拥有者和 Fusion；不以简单震动增益替代。最后考虑安装打包、依赖/权限引导和按具体型号/固件/连接方式记录的兼容矩阵。

## 12. 快速排查

- `pressure input unavailable`：先检查当前 sysfs 厂商接口、evdev 和权限，不靠关压力联动掩盖设备未识别，不硬编码 hidraw2。曾有一次报错时整机未枚举到飞智 USB 设备。
- 只有中性包：先看 `renderer.log input peak`，再看 DSP 队列和混合输出；输入为零不能靠加增益恢复。后续已有非零记录，不能把旧静音结论视为当前状态。
- 扳机静止无感：需扣动 L2/R2，属于已观察的行程门控。auto 路由不是两侧同时独立传任意新波形。
- 基线不匹配：确认实际连接路径、型号/固件，按条件重新只读采集；不放宽验证。重连瞬时 RAM 6 差异已有 settle 3 秒和 6×2 秒有界重读，持续变化仍拒绝。
- UI 显示外部占用：当前页面不接管旧实例。回原终端/页面停止；不要根据缓存 PID 或锁文件存在性批量 kill。
- 服务重启后链接失效：从新终端链接打开；旧令牌、端口和旧监督进程不能直接复用为新会话。

每次改动更新 README、进度与对应证据。完成离线工作时如实说明硬件剩余项，不为了交接或上下文切换把未验证内容写成“已完成”。
