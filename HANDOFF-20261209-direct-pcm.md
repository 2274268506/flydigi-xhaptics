# 交接：PCM 持续模式（直连）与生命周期（2026-12-09）

本文件只记录本轮（2026-12-09）的事实。全局背景、历史证据与约束仍以 `HANDOFF.md` 为准。区分三类状态：**已验证**（有测试或实测记录）、**离线模拟**（仅合成数据或临时资源）、**未验证**（尚未在真机或浏览器中确认）。

## 1. 当前结论

PCM 持续模式不能“一键生效”。它由三部分组成：Moonlight 客户端导出原生 PCM，消费者（`live_grip --grip-source pcm`）读取并驱动手柄，观察器可选地录制或转发。直连模式下客户端直接发给消费者，观察器不运行。

本轮完成的是离线的控制面：门控、状态机、只读预检、消费者启动/停止、会话授权，以及网页的显示与授权控件。2026-12-10 又将 `DirectLifecycle` 接入设置服务：准备 PCM 观察时进入 `prepared`，消费者就绪需显式请求并通过 fresh preflight，授权撤销会复位尚未运行的准备状态；服务关闭清除内存授权和服务侧生命周期记录，但不向手动启动的消费者发信号。**真机输出尚未通过**。

## 2. 已完成（离线）

### 录制与观察器
- 网页“PCM 录制”：`tools/pcm_record_web.py` 调用 `moonlight_observe.py --prepare`，时长 1–60 秒，manifest 指向 `evidence/moonlight-pcm-recording-20261207/build.json`。转发 socket 在系统临时目录创建（0700，路径 39 字节），观察器结束后保留，下一次准备或服务关闭时清理。
- 录制上限已改为 60 秒，包上限 12000。C++ 侧 `src/MoonlightFeedbackExport.h` 已同步（`kMaxRecordSeconds = 60`，`kMaxRecordPackets = 12000`）。补丁已重新生成至 `build/moonlight-pcm-recording-patch/`，旧版本备份于 `evidence/moonlight-pcm-recording-60s-20261209/previous-10s-patch/`。
- 客户端已重编译：`build/moonlight-vrr-compile/app/moonlight`，SHA-256 `a90ca476…`，113054464 字节。构建记录 `evidence/moonlight-pcm-recording-20261207/build.json` 已更新，`pre_sdl_license_smoke` 与 `dynamic_libraries_complete` 为 true（离线验证：`--lz4-license` 退出 0，`ldd` 无缺失）。**60 秒录制的运行时长度尚未验证**，最近一次运行只到 28.8 秒，且录制本身是成功的。

### 直连
- `tools/pcm_live_consumer.py`：`direct` 参数（默认 `False`）。`True` 时开启 `SO_PASSCRED`，用 `recvmsg` 取内核凭证，凭证 PID 与包头 PID 不一致则拒绝并计入 `credential_mismatch`。默认观察器模式行为不变。
- `tools/live_grip.py`：`--pcm-direct` 开关，默认关闭。
- `tools/moonlight_observe.py`：`direct_client_command(binary, consumer_socket, player)` 生成直连环境（`XHAPTICS_FEEDBACK_SOCKET`、`PLAYER`、`OBSERVE_ONLY=1`、`PCM_OBSERVE=1`）。`OBSERVE_ONLY` 保留，使物理输出只来自消费者。
- `tools/start_moonlight.py`：`build_pcm_command(..., pcm_direct=True)`，默认输出 `--pcm-direct`，`pcm_direct=False` 时为观察器模式。

### 门控与生命周期（纯逻辑 + 只读）
- `tools/pcm_session_gate.py`：`check_pcm_request`（要求 `pcm_confirmed`、绝对路径、长度 <108）、`check_socket_ready`（socket 须属于当前用户，目录 0700），以及 `SessionGrant`（服务进程内的会话授权，重启即清空）。
- `tools/direct_lifecycle.py`：状态机 `idle → prepared → consumer_ready → running → stopping → idle`，`error` 只能回到 `idle`。转换可注入门控，失败时状态与历史不变。
- `tools/direct_preflight.py`：只读预检，检查输出锁（`owner_busy`，只探测不获取）、转发 socket、手柄接口（`candidates()`）。`guards()` 把它绑定到 `prepared`（需路径）与 `consumer_ready`（需 socket 已绑定、锁空闲、接口可见）。
- `tools/direct_consumer.py`：`start` 需要 `confirm_vibration=True` 或有效的 `SessionGrant`，且处于 `consumer_ready`，并在启动前重新预检。`stop` 只针对本对象启动的 PID，信号函数可注入。
- `tools/pressure_input.py`：`select_physical_vendor` 按 USB 父设备去重后再选接口。这一修改只在离线测试中成立（见第 4 节）。

### 网页与服务
- `tools/settings_ui.py`：`GET /api/direct/status` 返回授权、生命周期阶段/历史和只读预检；`POST /api/direct/grant`、`POST /api/direct/revoke` 管理会话授权。连续模式准备只保留私有路径，PCM 启动须同一服务会话授权、rumble-off 确认及同一路径；`RuntimeManager` 成功 bind consumer、启动 observer 并收到 observer ready-file 后才返回 Moonlight 命令。停止由 RuntimeManager 先停 observer、再停 supervisor，清理后 lifecycle 回 idle。服务关闭按相同次序清理。
- `ui/index.html`、`ui/app.js`：运行区有“PCM 持续模式”开关与“已确认手柄将震动”勾选（每次启动仍需勾选）；勾选后显示顺序提示与预检面板，两个按钮分别调用授权与撤销。
- 启动请求仅在 PCM 模式下带 `grip_source:'pcm'`、`pcm_confirmed:true`、`pcm_socket`；未勾选时请求与旧版一致。
- `pcmSocketCache` 由“准备录制”的状态（`forward_socket`）填充，网页不自行拼路径。

## 3. 验证记录

- 离线测试通过：`test_pcm_record_web` 7、`test_pcm_session_gate` 7、`test_pcm_live_consumer` 10、`test_haptic_pcm_record` 19、`test_direct_lifecycle` 10、`test_direct_preflight` 4、`test_direct_consumer` 10、`test_pressure_input_selection` 3、`test_pcm_profile_gain`、`test_pcm_supervisor`、`test_runtime_manager` 12。
- `app.js` 与 `index.html` 语法检查与解析通过；`settings_ui.py` 等 Python 模块编译通过。
- 只读预检在真实系统上运行一次：输出锁空闲，转发 socket 未准备，手柄接口可见 1 个。
- **未验证**：浏览器中的任何点击（准备、启动、授权、撤销）；服务重启后的新路由；Moonlight 客户端按直连环境启动后的收包；真机压力输入；基线身份选择；卡顿原因。

## 4. 已知问题与根因

1. **“Saved UUID is absent or ambiguous”**：根因是同一把手柄的三个 hidraw 接口（`hidraw7/8/9`，同在 USB `3-5` 下）全部计为候选，数量不为 1。已改为按物理设备去重（`controller_selection.choose_identity`），有离线测试。真机上未通过：此后 `hidraw7/8/9` 消失，当前 `candidates()` 为空。
2. **“pressure input unavailable: expected one matching vendor interface”**：同一根因，出现在 `pressure_input.physical_input_node`。已按父设备去重修复，离线通过；真机因手柄未枚举而未能验证。
3. **消费者“没有震动”**：最近的消费者在身份检查阶段就失败（`stop_reason=signal_before_output`），没有输出。观察器的 `pcm_forward_dropped` 与之相关，因为消费者未绑定 socket。
4. **转发目录提前删除**：旧逻辑在观察器结束时删除目录，导致消费者 `No such file or directory`。已改为保留，下次准备或服务关闭时清理。
5. **运行中的残留进程**：消费者 PID 502970（`live_supervisor`）与 502971（`live_grip`）仍持有输出锁，观察器 PID 502934 仍在运行。它们不是我启动的，我未发送任何信号。在它们退出前，`owner_busy` 会报告锁被占用。
6. **网页启动被拒绝的反馈**：`runtimeAction` 在门控不满足时直接返回，没有提示；已加入提示文字，但未在浏览器中验证。

## 5. 未决的设计决定

- **自动启动**：用户已选择“自动检测”。我的实现采用“会话级授权”（`SessionGrant`），由用户在页面上明确授权一次，之后生命周期预检通过即可自动启动。**网页的启动路径尚未切换到生命周期**，仍是旧运行管理器。切换后，预检通过且已授权时手柄会自动震动，这一点需要用户在真机前提满足后再确认。
- **运行管理器与生命周期的关系**：目前两套并存。统一的方案尚未决定。

## 6. 下一步（按顺序，每一步需用户确认）

1. 重启设置服务（`bash settings.sh`），刷新页面，勾选“PCM 持续模式”，确认预检面板显示四项状态，并依次点击“允许本次会话自动启动”与“撤销授权”。这两步只改内存标志，不驱动手柄。
2. 确认残留进程（PID 502970、502971、502934）是否由用户停止；只读预检随之显示输出锁状态。
3. 手柄连接后，只读确认 `candidates()` 能找到接口，压力输入的 evdev 节点可解析。
4. 通过只读检查后，才考虑一次 10 秒的授权短时输出，然后逐步延长。
5. 启动路径切换到生命周期，需单独确认。

## 7. 不要做的事

- 不要在未确认时启动消费者、Moonlight 直连或任何 `--run` 命令。
- 不要替用户停止不是本项目启动的进程（包括上述残留 PID）；只停止由本管理器启动的 PID。
- 不要把“离线测试通过”或“预检通过”写成“真机已验证”。
- 不要把观察器当成可选装饰：它是 PCM 的唯一来源（非直连模式）。
- 不要改 `OBSERVE_ONLY`，除非用户明确要求；它保证物理输出只来自消费者。
- 上限保持 0.30（`SAMPLE_CAP`/`WIRE_CEILING`），每轮不超过 30 秒。

## 8. 本次接手更新（2026-12-09）

- 2026-12-10 完成全量离线回归：CTest 44/44通过，日志 `evidence/offline-pcm-reader-20261209/ctest-full-20261210.log`。Unix socket/SO_PASSCRED 环境用例在 `EPERM` 时明确 skipped；设置服务旧文案断言已更新。通过数只表示测试框架成功，不表示此沙箱已验证被跳过的内核能力。
- 诊断 manifest/hash 阻塞已离线解决：当前客户端SHA `a90ca476…` 匹配60秒录制构建记录，ELF内也有 `pcmDiagnostic`、`observePcm`、`exportRawPcm`、`registerPcmSlot` 符号及 diagnostics 字符串；SDL前许可证 smoke 1311字节，157个动态库均解析。新组合清单 `evidence/moonlight-pcm-recording-diagnostics-20261210/build.json` 同时记录录制与diagnostics能力，30秒 PCM diagnostics 只读预检通过。无重建/GUI/串流/新录制/消费者/马达。
- PCM 长录音读取缺陷已修复：录音端60秒/12000包，旧转换器却限制10秒/2000包和2MiB索引。读取器现在与录音器共享60秒/12000包上限，原始PCM最多11.52MB、索引最多4MiB，并校验文件类型/符号链接、严格数值类型、实际帧数、录音声明的limit_seconds、包总数及时间戳跨度。普通震动时间线混合器和合成样本生成器同步支持60秒，事件仍限2000个。边界测试涵盖超大PCM/索引、过量包、布尔型数值元数据、超时戳跨度和符号链接拒绝。
- 转换器命令行路径已改为 `load_recording_source` + 可重复 `RecordingSource` + `filter_stream`：按1MiB块重读原始PCM，只保留769-tap FIR所需窗口和1kHz输出；旧 `load_recording` 列表API保留。对1、47、48、49、385、480、769、4800、48000帧混合信号，流式滤波与原 `filter_pairs` 逐值相等。
- `filter_stream` 现为惰性生成器，不缓存全部1kHz映射；`compare_presets` 一次FIR遍历用常量级累积器计算全部预设统计，避免每档重复滤波及保留整段滤波数组。列表API对照和重读计数用例通过。
- 既有 `evidence/pcm-observation-20261209T095308.733897Z-18f8b2156bae/` 28.26秒连续录音（5652包，索引1,126,473字节，PCM5,425,920字节）原先在转换器的原始数据字节限制处被拒绝。修复后只读验证、`--compare-presets` 与 `/tmp` 候选转换通过：legacy0.03输出峰值0.031171、28260帧、0削波；universal_safe0.0545峰值0.056628、0削波；content_150033产生24个削波通道样本。未播放、未接控制器、未新录制。
- 修复 `evaluate_haptic_quality.py` 把 `at_cap_ratio` 固定为0.06的问题：默认共享当前cap0.30，支持`--cap 0.06`复算历史数据，整形及cap比例统计共用所选cap。当前0.30合成峰值2×cap的正弦硬削波比例64%，soft为0%，soft峰值约0.280且RMS更低；仅是合成指标。
- 2026-12-10 更新：录音/合成/时间线混合模块26项中25通过、Unix socket集成用例遇沙箱`EPERM`时标记skipped；`haptic_pcm_stress` 21项、质量10项通过，Python编译通过，全量 CTest 44/44通过。既有28.26秒PCM的流式compare/recommend与此前报告一致，推荐universal_safe0.0545（0削波）。日志 `evidence/offline-pcm-reader-20261209/ctest-full-20261210-streaming.log`，预设证据 `streaming-preset-comparison.json` / `streaming-preset-recommendation.json`。
- PCM 映射候选离线评估：新增 `tools/analyze_pcm_mapping.py` 和9项 `pcm_mapping_analysis_offline` 测试。37个目录中22份通过完整hash/索引/序号/时间戳验证（269.8秒、255个完整FFT秒窗+19个尾窗）；14份没有包索引、1份时间戳不连续，排除。350–500Hz源能量占比约2.2%；FIR当前350Hz在350Hz−6dB、500Hz−58.9dB；400Hz候选在400Hz−6dB、500Hz−47.7dB。代表录音输出精确统计28260帧，候选RMS变化<0.25%；375/400候选各有2096/3141帧在0.0545增益下偏离350参考超过1e−4，无削波。短突发预振铃和停止尾部仅为合成数字FIR响应。因为没有执行器频响和受控手感A/B，不改350Hz默认、不提高增益、不补尾。报告 `evidence/offline-pcm-mapping-analysis-20261210/report.json`，CTest45/45通过。
- `DutyGuard` 原有峰值保持包络判据与离线合成探针通过；本次未修改其时间常数，也未做热/机械验证。
- 补齐 PCM 直连统计：`live_grip` 的 PCM 输出帧现在填充 `result.dynamics`；`result.pcm_mapping` 记录映射削波和软整形；`result.pcm_consumer` 记录接受/拒绝包、帧与 kernel credential PID mismatch。`run_diagnostics.py` 已展示这些字段。动态统计加入达到当前运行 cap 的 `at_cap` / `at_cap_ratio`。此前 `dynamics` 只接在 DSP 路径，是直连的新缺口。
- `controller_selection.choose_identity()` 现在拒绝同一个 hidraw 路径被重复探测的 observations；多个不同 hidraw 接口仍按 USB 父设备去重。
- 环境只读核对：`/dev/hidraw8` 可见，压力输入节点可解析为 `/dev/input/event23`，转发 socket 未准备；检查没有发现旧交接提到的 PID 502934/502970/502971，也没有发现本项目的消费者、观察器或设置服务进程。没有向任何进程发信号。系统默认租约路径在沙箱内只读不可打开；改用 `/tmp` 的只读占用探测为空闲。
- 2026-12-10 生命周期服务整合：`tests.test_direct_lifecycle`、`tests.test_direct_consumer` 与 `tests.test_settings_ui` 合计 41 项，39 通过、2 项 loopback HTTP 测试因沙箱 `EPERM` 跳过；全量 CTest 45/45 通过。生命周期 `consumer_ready` 的 HTTP 往返因此未在当前沙箱实际验证；状态机与消费者独立测试通过。当前没有手柄，预检不满足时就绪转换会拒绝。网页仍不自动启动消费者，RuntimeManager 启动链路未切换，`running` 尚不能由此控制面映射。
- 2026-12-10 PCM 持续启动链路离线接通：连续准备验证组合 manifest 和当前客户端 SHA，仅预留私有 0700 转发路径，不运行进程；用户点击启动且授权通过后，RuntimeManager 启动持有继承租约的 supervisor。PCM `live_grip` 在设备 admission 前先 bind consumer socket，设备/基线检查完成后才等 PCM；manager 确认 bind 后启动连续 observer。observer 在绑定自己的 socket 后写 ready-file，RuntimeManager 等待 ready-file 后才向 UI 返回指向 observer socket 的 Moonlight 环境命令。客户端启动由用户手动执行。RuntimeManager stop/close 先停止 observer，再结束 supervisor 并释放租约；运行中禁止单独删除转发路径。PCM supervisor 使用 gap=0。
- 连续转发最长 3600 秒，手柄/PCM/消费者重绑后的实际时序仍需真机检查。消费者仍是每轮最长 30 秒进程；轮间会重新 bind socket，observer 可能计入 `pcm_forward_dropped`，不能据此承诺无间断震动。当前没有手柄，本轮没有启动 Moonlight、observer、supervisor 或马达输出。
- 组合清单 `evidence/moonlight-pcm-continuous-composite-20261210/build.json` 将当前 binary SHA `a90ca476…` 与源码/ELF continuous 能力记录合并；旧 continuous manifest SHA 已过期。该组合证据来自当前 ELF 字符串/源码实现与现有构建 attestation 的离线核对，没有重建或运行客户端。首次真机启动仍需检查客户端是否接受并导出连续 PCM。
- 本轮定向 Python 85 项通过，全量 CTest 45/45 通过；Python 编译、`node --check ui/app.js` 通过。验证未覆盖手柄输出、Moonlight 实际 PCM 到达、observer 的真实持续收包和 30 秒轮间丢包率。
- 历史状态（12-09）：当前客户端 SHA-256 `a90ca476…` 与当时 PCM diagnostics 清单 `d50f060e…` 不匹配，因此预检拒绝。12-10 已通过 ELF 符号/字符串和构建时间核实同一客户端含录制与diagnostics能力，创建组合清单并通过只读预检；详见 `evidence/moonlight-pcm-recording-diagnostics-20261210/build.json`。客户端仍未启动，实际PCM接收未验证。
- 定向 Python 64 项、核心 CTest 6/6、Python 编译和 `node --check ui/app.js` 通过。完整 CTest 44 项为 37 通过、7 失败；7 项涉及 Unix socket / `SO_PASSCRED`，沙箱返回 `EPERM`。完整输出和环境核对见 `evidence/direct-pcm-offline-20261209/`。这不构成真机或浏览器验证。
- 已同步更新 `README.md`、`HANDOFF.md` 与 `evidence/progress-summary.json`。若继续真机验收，先解决客户端构建清单与二进制哈希不一致，再按原第 7 节顺序进行；不要越过确认步骤启动输出。

## 2026-12-10 后续离线闭环修复

- 新增完整 RuntimeManager 模拟会话测试：仅运行 Python stand-in 和私有 Unix socket，验证消费者 bind 后启动 observer、命令指向 observer 接收端；observer 提前退出后停止消费者、wait 回收、清除命令、释放输出租约，最终报告 error。没有运行 Moonlight 或真实 HID 输出。
- supervisor 新增显式 `--pcm-forwarded`，网页托管 PCM 使用此模式，避免默认直连凭证 PID 校验拒绝 observer 转发包；独立直连模式仍保持默认凭证检查。
- 页面删除已不存在的 consumer-command 控件引用；每次 renderRuntime 更新或隐藏客户端命令，避免启动后不显示、停止后保留旧命令。
- 修复路径父目录不存在时未初始化变量；ready-file 改为先写临时文件、fsync 后 rename 发布，避免读到半写路径。
- PCM 仍先 bind socket，但预填充等待恢复到控制器准入之前；不在已准入设备上等待长达 300 秒。设备身份/基线检查继续由原流程执行。
- observer 任意提前退出（含等待超时/观察上限）都会触发托管消费者停止；用户主动停止保持正常停止语义。生命周期查询可同步 supervisor 自行退出后的停止状态。
- 定向 58 项与全量 CTest 45/45 通过，JS 语法检查通过。模拟测试没有证明实际 Moonlight 连续 PCM 能力、机械感受或轮间丢包率。30 秒轮间 socket 重绑仍未消除。

## PCM 接收端跨轮保持（2026-12-10）

- supervisor 在 PCM 会话开始时绑定 consumer socket，持有至会话清理；每轮通过 `pass_fds` / `--pcm-socket-fd` 传递接收 fd。每轮消费者只关闭副本，不删除共享路径。独立 consumer 默认仍自行绑定与清理。
- 继承端验证 AF_UNIX/datagram 类型及绑定路径；直连模式继续保留 SO_PASSCRED。轮次开始前最多清理 256 个排队包，旧包仍需通过既有 freshness 校验。此变更消除轮间 unbind/rebind，不保证轮间无输出间隔或内核队列永不满。
- supervisor 仅在绑定成功且 inode 未变化时删除自己的 socket；绑定失败不删除已有端点。
- 离线跨两轮测试验证 socket inode 不变、轮间可发送、下一轮可接收，未访问 HID。相关 54 项及 CTest 45/45 通过。30 秒设备清理/重新准入的实际停顿和丢包率仍未真机验收。

## PCM 轮间诊断（2026-12-10）

- 提取 `drain_pcm_queue`，每轮最多丢弃 256 个排队 datagram，返回实际丢弃数与是否达到上限，不进行无限 drain。
- SessionRecord 新增 `pcm_queue_drained` 事件、累计 `pcm_boundary_discarded_datagrams`、`pcm_boundary_drain_limit_hits` 与最新清空报告。此计数表示主动丢弃旧队列，不等于内核/转发丢包，不转换为 PCM 帧数。
- 网页监督会话表在既有 `max_stream_gap_ms` 旁展示轮前主动丢弃包数与上限命中次数。旧会话缺少字段时不虚构零值。
- 合成 socketpair 测试验证清空上限、残留包下一次清空及事件/摘要累计。相关 49 项通过、JS 语法检查通过、CTest 45/45 通过。未运行 Moonlight 或 HID 输出；实际轮间主机间隔与机械停顿仍待真机测量。

## PCM 接收诊断（2026-12-10）

- PCM 消费者记录有效包、非零 PCM 包、固定标签拒绝原因、最后有效包的主机单调时间；轮次结束时记录距最后有效包的年龄，读取器在本地生成，不跨重启比较。
- 诊断页显示已结束轮次的接收/非零/拒绝包、PCM feed 欠载和关闭时距最后有效包的时间；旧记录缺字段显示未知。零内容的有效 PCM 包仍计入接收，不等于数据中断。固定拒绝标签中格式/身份/时效合并，不能据此确定具体根因。
- 修复 PCM 路径缺少 stream_end_monotonic_ns，既有会话轮间主机时间统计现在可用于 PCM。数据是历史快照，不代表当前状态或机械停顿。
- 合成 PCM 和诊断测试 22 项通过，增加 PCM 轮次起止时间断言；全量 CTest 45/45、JS 语法及 Python 编译通过。未启动 Moonlight、采集或设备输出；实时 PCM 状态/断流告警尚未实现。

## 实时 PCM 状态（2026-12-10）

- PCM 每轮子进程使用独立低频线程约每秒将状态写入本会话 `pcm-live.json`，不在 8ms 输出循环中写盘。快照包含会话与轮次、接收/拒绝/非零包数、最近包内容是否非零、最后有效包时间和欠载数。
- RuntimeManager 只采信当前会话、当前轮次且 3 秒内更新的快照；最后有效包超过 500ms 标为数据暂时中断。500ms 仅用于界面诊断，不改变马达输出或自动恢复策略；无首包为等待，快照缺失/过期为不可用。状态基于主机收包，不证明实际机械输出。
- 界面显示等待、有效零包、非零包、暂时中断和状态不可用，刷新随现有运行状态轮询。测试覆盖状态恢复、过期/错误轮次与零包；合成 PcmFeed 验证队列耗尽补零、后续 PCM 恢复映射，不是手柄验收。
- 定向 62 项和 CTest 45/45 通过，JS 语法/Python 编译通过。没有启动 Moonlight、手柄或马达。完整跨两个实际 30 秒输出轮次的端到端模拟尚未完成；实时快照可能落后约 1 秒。

## PCM 两轮离线调度模拟（2026-12-10）

- 新增 supervisor 两轮调度测试：真实绑定一个私有 Unix datagram socket；用进程内消费者替身接收合成 PCM，每轮各发送一个过期包与一个新包，验证旧包拒绝、新包接受、socket inode 跨轮不变、实时快照必须匹配当前会话和轮次，第二轮请求停止后 socket 路径删除。
- 该用例的输出子进程为测试替身，轮次未持续真实 30 秒，也未连接真实 observer、Moonlight、HID 或马达；RuntimeManager 已有另一项模拟测试覆盖 observer 退出后消费者停止和租约释放。上述测试不能替代完整跨进程两轮及真机验收。
- 定向测试 93 项通过；全量 CTest 45/45、JS 语法检查通过。

## PCM 跨进程两轮模拟（2026-12-10）

- 新增真实子进程测试：supervisor 启动两个 Python 消费者替身，分别通过 `pass_fds` 继承同一个私有 Unix datagram socket；独立合成发送线程持续发送有效 PCM 包。验证两轮子进程均收到数据、socket inode 相同、轮次结果正确归属、退出后 socket 清理且 supervisor 不再持有子进程。
- 轮次缩短并使用测试替身；未运行真实 observer、Moonlight、HID 或马达。停止联动和租约释放另由已有 RuntimeManager 模拟用例覆盖，尚未构成真实设备全链路验收。
- 相关 53 项测试通过，CTest 45/45 通过。

## Observer 转发诊断与计时修复（2026-12-10）

- 修复纯 PCM 转发时未启动观察计时的问题：首个通过校验的转发 PCM 包启动观察窗口，不再因没有其他反馈事件而停留在准备等待并超时。
- observer 使用独立低频线程写 metadata-only `observer-live.json`；RuntimeManager 只展示 3 秒内的新鲜快照，含有效 PCM 接收、成功入消费者 socket 队列、转发失败、拒绝和距最后有效包的时间。成功入队不代表消费者已处理或马达输出。
- observer 非主动退出时 RuntimeManager 记录退出码并停止托管会话；既有停止清理策略不变。
- 合成 socket 测试验证只有 PCM 时计时启动、目标不存在时失败计数；定向 69 项和 CTest 45/45、JS 语法及 Python 编译通过。未运行真实 Moonlight、observer 长时串流或设备输出；3600 秒到期提前提示及退出原因细分仍待实现。

## Observer 时限提示（2026-12-10）

- 实时 observer 快照增加准备/观察阶段、剩余秒数和最终退出原因；结束时发布最终快照。页面展示剩余时间，观察期最后60秒提示即将到期。
- 非主动退出时管理器读取同一运行目录的最终快照，保留 waiting_timeout、duration_limit、interrupted；页面显示中文原因。仍保留退出码和联动停止。
- 相关33项测试通过，Python编译与JS语法检查通过。虚拟时钟覆盖最终阶段/原因；未执行真实一小时串流或硬件输出。

## Observer 转发失败分类（2026-12-10）

- 非阻塞转发增加固定标签 queue_full、consumer_unavailable，实时状态和页面展示对应计数；保持失败丢弃、不等待消费者的行为。
- 本地 Unix datagram 测试实际填满消费者队列，确认失败数与 queue_full 一致；目标不存在计入 consumer_unavailable。相关39项及JS语法检查通过。未启动Moonlight或设备输出。

## Observer 错误日志与最终快照（2026-12-10）

- 托管 observer stderr 保存到本轮 observer-error.log；页面只读末尾4KiB，启动失败也保留日志路径供查看。
- 最终快照改为先停止周期发布线程再写入，避免旧快照覆盖最终退出原因；异常路径发布 error 原因及最多1024字符错误信息。
- 相关33项测试、Python编译和JS语法检查通过；未运行真实客户端或设备输出。

## 按用户要求简化启动确认（2026-12-10）

- 移除“已关闭手柄原生直连震动”和“已确认 PCM 启动后手柄将震动，并已通过基线检查”两个网页确认框，以及相关事件、重置和按钮门控。
- 点击启动仍提交现有 rumble_off/pcm_confirmed 接口字段；会话授权、实际设备身份/基线检查和输出租约继续执行。删除框不代表程序自动核实原生震动已关闭。
- JS语法检查、设置服务22项测试通过；未启动输出。

## 移除单独会话授权操作（2026-12-10）

- 按用户要求移除“允许本次会话自动启动”和撤销按钮，PCM启动不再要求单独SessionGrant；准备路径后点击启动直接提交托管会话。设备/基线、路径归属、配置版本、输出租约检查保留。
- 旧grant/revoke接口暂保留兼容，但不控制网页启动门控。页面去除授权提示及按钮引用。
- 设置服务22项测试与JS语法检查通过，包含不调用grant即可从准备路径启动的模拟用例。未启动设备输出。

## 初始未插手柄等待（2026-12-10）

- 硬件 supervisor 每轮启动前先检测候选接口；初始未插入时进入 waiting_device，保持会话与PCM常驻socket，支持停止。候选返回后按settle等待，再校验配置并启动原有设备/基线验证流程。
- 运行中设备丢失继续采用既有 cleanup→retry_device→等待重连；身份、UUID、RAM和配置不匹配仍停止，不自动接受新设备。
- 初始缺失等待中停止、初始缺失后连接恢复及既有重连/身份拒绝等相关43项测试通过。未做实体插拔验收；observer准备等待600秒与观察3600秒上限仍适用。

## 游玩与诊断入口拆分（2026-12-10）

- 网页PCM游玩RuntimeManager不启动observer，Moonlight命令直接指向常驻consumer socket；supervisor不传pcm-forwarded，恢复默认直连凭证校验。游玩不再受observer准备600秒/观察3600秒限制，消费者首包等待仍有自身超时。
- 网页增加独立PCM诊断录制入口，使用单独PcmRecordController和pcm-diagnostic接口，observer仅用于该限时录制。设备检查、30秒输出轮次和热插拔等待继续保留。
- 设置服务与RuntimeManager相关测试通过，JS语法/Python编译通过。真实客户端和设备输出尚未验收。

## 简化网页启动操作（2026-12-10）

- PCM点击启动时自动准备新私有连接并提交启动，取消必须手动准备路径才能点击启动的限制；启动按钮随模式显示“启动PCM游玩/启动音频震动”，活动会话锁定模式选择。
- 命令生成后提示复制命令启动Moonlight并滚动到命令位置；手动准备保留为高级操作，停止/清理连接文字区分。
- 诊断准备轮询等待异步生成命令；运行期间禁用诊断准备，服务端拒绝诊断进行中启动游玩。
- 设置服务22项及JS语法检查通过。未做浏览器交互或设备输出验收。

## 启动界面文字精简（2026-12-10）

- 缩短运行状态标签：运行中、等待手柄、等待串流、切换轮次、停止中、已停止；技术计数保留运行详情。
- PCM说明简化为启动后复制Moonlight命令；连接检查及维护操作默认折叠，移除observer/socket等重复技术说明。诊断入口命名为PCM诊断录制。
- 设置服务22项、JS语法检查通过；未做浏览器视觉验收。

## 设备基线页面操作优化（2026-12-10）

- 检查结果分为匹配、可更新配置差异、设备/连接方式不匹配；只有can_update时显示确认和更新区域。
- 前端预览120秒后清除并提示重新检查，更新仍由后端重新读取与校验；切换配置清理定时器。
- 简化只读检查说明，修正参数下一轮生效的旧说明为保存并重新启动。
- 基线管理与设置服务36项、JS语法检查通过；未连接设备或执行基线更新。

## DSP吸收PCM诊断设计（2026-12-10）

- DSP已具有有界缓冲、预填充、欠载补零和断流停止。本次补充每轮结束时握把/扳机最后数据年龄与队列剩余样本，并在诊断页展示；数据是DSP worker输出到达情况，不等于源音频静音或机械状态。
- 保留DSP断流停止策略，没有移植PCM自动续收或原生触觉映射。此轮完成历史诊断接线，DSP实时状态发布尚未实现。
- 相关24项、追加诊断用例、JS语法及Python编译通过。未运行采集或设备输出。

## 普通震动兼容首版（2026-12-10）

- 直连消费者接收Moonlight grip JSON事件，通过内核PID、player、时效及事件序号验证；左右强度合成65/150Hz载波，走现有PCM滤波/增益/cap链路。仅直连启用，observer转发不新增普通事件转发。
- 普通事件最多保持250ms；本轮收到任何有效PCM（含全零）后关闭回退并清除旧回退缓冲。本轮PCM优先锁存，跨轮是否保留能力状态尚未实现；下一轮无PCM时可能重新接受普通震动。
- 首版未添加独立网页开关，跟随PCM直连启用；握把普通震动支持，不包含trigger/adaptive转换。相关33项通过，Python编译通过；未真机验证。

## 普通震动兼容开关与会话优先（2026-12-10）

- PCM握把设置新增普通震动兼容开关，保存为pcm_rumble_fallback，缺省开启；关闭后命令传递no-pcm-rumble-fallback。
- supervisor为各轮传递同一会话的pcm-seen标记；有效PCM首次到达后记录标记，后续轮次保留PCM优先，即使零PCM也不回退普通震动。新会话重置。
- 相关41项和JS语法检查通过；未真机验收。

## 普通震动回退停止语义修复（2026-12-10）

- 过期时间按原始事件时间戳计算，避免延迟收包延长震动；停止/过期指令清除回退映射缓存与滤波历史，防止残留。
- 命令构造严格校验pcm_rumble_fallback为布尔值，关闭开关传参新增测试。
- 相关42项通过；未做实际手柄输出验收。

## 普通震动响应映射首步（2026-12-10）

- 新增纯逻辑rumble_mapping：复用已有独立实现的三点曲线，输入16位左右马达强度，默认线性；默认8ms幅度渐变。普通PCM兼容载波使用该包络，停止/过期仍立即清空，不增加释放拖尾。
- 曲线、渐入和reset合成测试通过；相关消费者/原生混合/命令测试通过。当前仅接入PCM普通兼容，DSP原生输入适配与融合、网页曲线编辑尚未实现。未真机运行。

## DSP Moonlight原生震动输入适配器（2026-12-10）

- 新增moonlight_rumble.MoonlightRumbleFeed，直接接收Moonlight Unix datagram，SO_PASSCRED验证PID/UID/player/时效/序号，转换16位马达强度后交给现有DSP原生混合器；最大250ms指令有效期和停止清零，统一cap0.30。
- 与旧虚拟Xbox代理分离，不创建虚拟手柄或独占按键。相关12项离线测试通过。
- 适配器尚未接入DSP实际会话启动与网页，不能据此宣称融合模式可用；未执行设备输出。

## DSP Moonlight普通震动会话接线（2026-12-10）

- supervisor新增moonlight-rumble-socket输入，持有常驻datagram socket并将moonlight-rumble-fd传至DSP子轮；消费者创建MoonlightRumbleFeed，使用现有混合循环和统一cap0.30，不依赖虚拟代理心跳或独占按键。
- 与PCM模式及其他原生输入源互斥。相关38项测试及Python编译通过；网页/RuntimeManager融合入口尚未接通，未运行真实DSP采集或手柄。

## DSP＋游戏原生震动网页接通（2026-12-10）

- 启动区新增DSP＋游戏原生震动选项，与PCM互斥；自动准备私有路径并由RuntimeManager向supervisor传moonlight-rumble-socket。生成Moonlight命令仅导出普通事件，不启用PCM；不启动observer或虚拟代理。
- 反馈socket常驻，DSP子轮继承接收fd；混合仍使用当前profile原生增益，cap0.30。身份/基线和音频播放流检查保留；真实Moonlight输入与设备尚未验收。
- RuntimeManager/设置服务/适配器/混合器相关测试通过，JS语法和Python编译通过。

## DSP融合界面收口（2026-12-10）

- 原生强度从旧禁用原型折叠区域移到调参页并开放编辑，启动按钮区分DSP＋原生震动。旧虚拟代理禁用保持；Moonlight直连输入使用新路径。
- 定向52项通过；全量CTest初跑44/45，唯一旧native_overlay测试仍断言0.06，更新为当前0.30后14项单测通过并重跑该CTest。未做浏览器和设备验收。

## 网页融合启动错误修复（2026-12-10）

- 用户报错PCM consumer exited before binding the prepared socket。读取当前服务状态确认启动失败；新DSP原生路径的moonlight_rumble_socket未转换为字符串，SessionRecord JSON序列化在bind之前失败，修复清单序列化。
- RuntimeManager日志pump提前至子进程启动后、等待socket之前，避免启动错误被未读取的pipe隐藏。相关66项及Python编译通过。
- 运行中的设置服务需要重启载入修复；未自动重启用户服务或启动输出。

## Moonlight网页入口（2026-12-10）

- 游玩反馈连接就绪后展示“打开Moonlight”按钮，经认证的runtime/moonlight接口使用当前会话生成命令启动，不接受外部命令。会话匹配/活动检查与重复启动保护，日志保存moonlight.log；保留复制命令。
- 用户选择游戏和停止串流仍在Moonlight完成；停止震动不会强行结束客户端。
- 相关41项与JS语法检查通过，启动测试mock进程，未实际打开Moonlight或输出。

## 后台切换迟到退出与重启修复（2026-12-10）

- 实际日志最后一轮scheduler_late、29.57ms迟到，cleanup_errors空且ram_unchanged=true；没有证据证明是PCM协议故障。
- PCM轮次迟到仍立即终止输出；仅无error且清理/RAM验证成功时，supervisor延迟250ms重启准入，会话累计最多3次，超限停止，不能绕过身份或清理失败。
- 准备新路径时若旧RuntimeManager已结束，同步RUNNING/STOPPING→IDLE，修复再次启动非法状态转换。
- 相关49项离线测试通过，含连续迟到最多重试3次；真实后台调度与设备恢复未验收。

## 准入前停止误报修复（2026-12-10）

- 用户所报PCM stopped before device admission，对应events明确先有stop_requested；消费者等待首批PCM期间收到停止，原先InterruptedError被记录为error。
- 改为signal_before_output且device_admitted=false，不伪造RAM校验成功；仅停止请求存在、无error/cleanup错误且明确未准入时监督器按正常signal结束。相关42项测试与Python编译通过。

## 准入前PCM等待超时续等（2026-12-10）

- 实际末轮accepted=0,rejected=0,rumble_events=21；前轮5414个有效非零PCM。会话PCM优先标记阻止普通回退符合设计，不能把该超时解释为socket失效。
- PCM准入前TimeoutError改为pcm_wait_timeout/device_admitted=false，无错误/清理异常才续轮等待；socket仍由supervisor持有，停止仍可响应。非PCM或准入后超时仍异常。
- 相关61项及JS语法检查通过，未进行真实输出验收。

## 清理状态容差（2026-12-10）

- 用户要求放宽：清理中配置状态短暂不匹配时，最多3次、每次50ms复核；恢复原状态后继续RAM6检查及清理。UUID变化、持续配置变化或RAM变化仍拒绝过期回放。复核值写入cleanup_state_rechecks。
- 探针安全9项通过；未进行实际设备写入。

## PCM 持续设备生命周期（2026-12-10）

- 网页 PCM 游玩默认传递 --pcm-continuous：只在启动时准入和初始化；30秒不再结束输出。停止、断连、调度迟到等异常仍走原清理与监督恢复。DSP仍按原有短轮次运行。
- 后台每30秒写 pcm-segments.jsonl 和 pcm-segment-latest.json，保存累计与差值；历史每文件1MiB、2个备份，实时观察仍手动开关。统计包括等待阶段，不是机械输出时长。
- 连续模式传输trace仅保留最近4096条，映射队列最多100ms并记录discarded_pairs；最终hid_write仅描述保留记录，不是整场计数。
- 离线验证：模拟时间跨越30秒继续发送并响应停止，观察关闭时仍保存统计；PCM16、运行管理21、安全11、监督会话28、消费者16项通过（后两组在前一检查点运行）。未启动真实马达，未重启用户服务，实际轮间空档消除及长期运行待实测。

## 持续会话信号来源切换（2026-12-10）

- pcm_seen仅记录历史，source区分waiting/pcm/rumble。有效PCM（包括零内容）500ms内保持优先；断流后仅允许未过期的普通震动回退。关闭回退仍不会生成普通震动。
- 每次来源切换清空映射队列并重置滤波状态，普通震动握把转扳机规则读取队列来源而非历史标记；网页观察显示普通震动回退状态。
- 新增零PCM刷新优先窗口、断流回退及PCM恢复清空旧队列测试。消费者17、PCM输出17、监督会话28、运行管理21项通过；未进行实机串流验证。

## PCM 分段统计完善（2026-12-10）

- 分段保存提取到 tools/pcm_telemetry.py::SegmentStats，停止时保存不足30秒的final分段，记录elapsed_seconds、source及普通震动/队列丢弃计数。
- 统计写入失败不推进差值基准，后续重试补齐累计量；失败次数记录在result.telemetry_write_errors。LogRotator新增append选项，使同一监督会话子进程恢复后保留已有历史。
- 统计模块1项（含写盘失败恢复、尾段和重开保留历史）、PCM17、日志轮转5、监督会话28项通过。未重启用户服务、未进行实机测试。

## 扳机转移规则与输出计数（2026-12-10）

- 普通震动转移规则提取为pressure_mix.transfer纯函数，按侧关闭握把，未按侧不衰减；PCM混合仍调用原apply。
- PCM nonzero_reports改为仅在emit完成后检查编码样本列（含扳机）非中性值；trigger_output_peak单独保留，output_peak仍为握把峰值。解决双侧握把关闭而扳机输出时被计为零的问题。
- 压力混合9、PCM输出18项通过；覆盖左右/双侧/释放、半按和扳机独占输出计数。未进行实机验证。

## 调度恢复窗口（2026-12-10）

- PCM调度迟到后的恢复由整场累计3次改为任意60秒最多3次。只有无error、cleanup_errors为空、RAM一致且无设备丢失时进入此恢复路径；额度耗尽记录pcm_scheduler_retry_exhausted。设备热插拔仍沿用独立恢复路径。
- 监督会话30项离线测试通过，包含时间窗口边界、连续失败限制和失败清理不重试。未中断实际游玩服务。

## PCM 拒绝原因结构化（2026-12-10）

- decode_packet新增PcmPacketError(ValueError)和稳定reason，分别记录用户、协议、玩家、发送者、长度、帧数、generation、过期与未来时间；原250ms新鲜度和所有准入条件保持。消费者统计不再将这些合并为invalid_identity_format_or_freshness。
- 观察面板显示数量最多四类拒绝原因。旧日志不会重新归类。
- 消费者18、录制26、观察11项及JS语法通过，包含250ms边界；未进行实际输出测试。

## Select 映射触摸板（2026-12-10）

- 集成客户端gamepad.cpp对pcmOptIn选定玩家将BACK_FLAG替换为MISC_FLAG，同时通告支持触摸板按键；非PCM保持原映射。纯按键函数位于src/SelectTouchpad.h及构建源码副本。原Select组合快捷键逻辑仍保留。
- 增量构建完成并原子替换默认客户端路径；旧二进制硬链接备份和构建记录位于evidence/select-touchpad-20261210。更新连续PCM组合清单SHA，其他历史清单未重写。当前运行客户端未中断，需退出重开一次。
- 五项编译映射断言、license启动冒烟、ldd依赖检查通过；实际主机PS5触摸板响应尚未验证。

## Select 补丁重建支持（2026-12-10）

- tools/sync_select_touchpad.py 默认预览，--apply 将src/SelectTouchpad.h及PCM按键/支持位补丁同步到兼容Moonlight源码。支持幂等操作，未知或歧义源码拒绝写入。客户端源码重建前需执行此同步。
- 测试tests/test_select_touchpad.py覆盖C++真实编译后的按下/松开/组合及非PCM保持、补丁幂等、预览不写入和未知源码保护，共4项通过。当前客户端源码已匹配，不需要再次构建；未中断运行进程。

## 设备输出会话重构（2026-12-10）

- 新增tools/device_output_session.py：DeviceOutputSession管理单次准入、初始化、发送及清理。描述符和claim仍由live_grip外层持有，保证清理结束后才释放；对象不自动重开设备。
- 生命周期new/verifying/verified/output/cleaning/closed/failed；检查失败不初始化，部分初始化失败也执行清理；退出无论成功或异常均撤销audit.admitted，拒绝会话复用和关闭后发送。实时主函数只负责准备信号并在会话上下文调用deliver。原身份、槽位、RAM6检查和恢复顺序保留。
- 设备生命周期6、安全11、PCM18、监督30、原生代理14、运行管理21项通过（合计100）。代理旧夹具补齐RAM6字段。未进行实机测试，未重启用户会话。

## 信号来源状态机重构（2026-12-10）

- 新增pcm_source.SourcePolicy，隔离waiting/pcm/rumble优先级、500ms窗口和转换计数；消费者继续负责包校验、映射、清空来源切换队列。有效零PCM保持优先，关闭回退时不选择普通震动。
- PCM超时且无有效普通震动进入waiting并清空旧映射队列；source_transitions写入实时快照和分段统计。
- 来源策略3、消费者19、PCM18、统计1、监督30项通过（合计71）；未进行实机验证、未中断用户服务。

## 映射器重置与累计计数（2026-12-10）

- PcmFeed统一reset_mapping/mapping_stats接口，来源切换与准入清空不再自行替换stream。重置时保留历史映射/削峰/软整形计数，并累计丢弃已映射样本，避免持续会话日志仅剩最后一种来源的统计。
- result.pcm_mapping使用生命周期累计值并新增mapping_resets。计数表示已处理样本（包括随后丢弃的部分），不等于实际发送量；实际发送仍看reports_sent。
- 映射21、消费者19、PCM输出18项离线测试通过（共58）；未重启用户会话，未进行实机验证。

## PCM 统计快照一致性（2026-12-10）

- 输出/接收所有者通过publish_pcm_status每秒发布独立快照，后台writer只读取已发布对象，不再跨线程读取正在更新的consumer.stats/feed/result计数。拒绝原因复制，旧快照不随之后的计数变化。
- 等待首包阶段同步发布；退出时强制发布最终快照，再通知writer结束并补尾段。写盘时不刷新采样时间，阻塞或旧数据保持实际时间戳。观察关闭不影响分段统计。
- PCM输出19、监督会话30、统计1项离线测试通过（共50），包含快照隔离、限频与强制最终发布；未中断用户服务、未实机测试。

## Select 协议标志修正（2026-12-10）

- 用户实测无效后检查当前进程，确认已经运行上一版映射二进制。根因：本分支MISC_FLAG=0x200000是Share/Mic，真实TOUCHPAD_FLAG=0x100000；旧上游组合键注释不能作为当前协议依据。修正PCM Select发送和按键通告，原生组合键未改。
- tools/sync_select_touchpad.py支持旧MISC补丁迁移；5项回归测试加入协议常量及源码接线检查。增量编译、license/ldd通过并原子安装，更新连续PCM组合清单；旧二进制备份在evidence/select-touchpad-flag-fix-20261210。
- 当前用户Moonlight进程未中断，需要退出重开加载修正版。仍需验证实际主机PS5映射和游戏响应；最近通告type0，不能凭客户端按键修正声称主机一定响应。

## 会话错误结构化（2026-12-10）

- 新增session_errors.SessionError(ValueError)，提供error/error_code/error_details；设备准入区分identity、slot、during-admission，RAM校验从源头携带blocks。live_grip结果持久化结构化字段，runtime缓存透传，监督器先按错误码判定。
- 网页启动门控和错误提示优先使用错误码，旧日志仍按旧文本兼容；检查范围、输出限幅与恢复条件未放宽。
- 设备会话7、安全11、运行管理22、监督30项通过（70），另通过基线界面回归及JS语法检查；未进行实际设备输出。

## PCM 遥测职责拆分（2026-12-10）

- pcm_status_snapshot/publish_pcm_status/pcm_status_writer全部移入pcm_telemetry.py，live_grip保留导入别名以兼容现有调用。输出线程只发布快照，统计模块独立管理观察开关、周期写盘和最终尾段。
- 新增telemetry_live_write_errors；telemetry_write_errors合计实时快照/分段/关闭写盘失败。写盘异常继续不影响输出流程。
- 遥测3、监督30、PCM19项通过（52）；验证磁盘失败仍正常退出、后台保存不刷新旧采样时间。未进行实机验证。

## Moonlight 客户端管理拆分（2026-12-10）

- 新增tools/moonlight_client.py，统一进程发现、旧版进程识别、构建清单校验、重复连接判断和客户端启动日志。RuntimeManager仅保留当前会话授权/命令选择，委托客户端对象启动；外部客户端只读识别，不接管或终止。
- RuntimeConflict移入session_errors，runtime_manager保留导入兼容；旧moonlight_client属性接口代理到客户端对象，便于既有调用迁移。没有改动当前客户端二进制。
- 客户端4、运行管理22、设置API22、服务7项通过（共55）。覆盖构建不匹配不启动、外部匹配进程不接管、旧版进程拒绝复用和启动失败不认领。未中断用户进程。

## PCM 实时输出拆分（2026-12-10）

- 新增tools/pcm_output.py，独立管理8ms调度、预填充、压力联动、普通震动转移和帧编码发送；live_grip仅负责参数、资源与设备会话并保留deliver_pcm导入兼容。
- TICK_SECONDS/MAX_LATENESS_SECONDS集中定义，发送前增加第二次迟到检查（同样24ms阈值），避免输入映射或日志处理耗时后仍发出过期帧。异常继续由外层设备会话清理和监督器处理。
- PCM输出20、监督30、原生代理14、设备会话7项通过（71），包含模拟30ms处理延迟时不发送任何帧；未进行实际设备输出测试。

## 波形传输层重构（2026-12-11）

- LiveTransport/live_report_allowed移入tools/motor_transport.py，live_grip保留导入兼容。持续模式有界trace由传输层构造参数统一控制。
- 新增O(1)整场波形写入计数、成功/失败数及耗时总和/最大值；result.hid_write不再从最近4096条trace反推，scope明确为全部实时波形尝试，不包括其他协议查询/恢复指令。trace_scope仍表示详细记录范围。
- 回归覆盖日志淘汰后早期写失败仍保留累计值、未准入拒绝不计实际写入尝试。已运行输出26、设备7、安全11、PCM20及诊断测试；未进行实际设备输出。

## 输出计数语义统一（2026-12-11）

- 新增output_accounting.record_completed_frame，DSP/PCM仅在emit成功后累计发送帧、握把/扳机非零浮点块、非中性编码帧、扳机路由帧和首次非零时间。编码非中性按实际三列样本判定；微弱浮点但量化中性不会计为非零线级帧。
- PCM trigger_reports由发送前改为发送成功后，迟到丢弃或写失败不再误报扳机成功。PCM首非零时间及编码峰值与DSP字段对齐；候选浮点峰值/动态统计仍描述处理后的信号，不等于发送确认。
- 输出计数2、DSP26、PCM21、诊断11项离线测试通过（60）；包含扳机独占、量化归零及发送失败不计成功。未进行实际设备输出。

## 普通震动协议校验拆分（2026-12-11）

- Moonlight反馈validate_event/PCM诊断原因集合移至tools/feedback_protocol.py，观察器保留导入兼容；接收普通震动不再依赖观察器录制与汇总实现。
- DSP/PCM统一validate_grip_event、250ms有效期计算和rejection_reason；DSP新增reject_reasons统计，删除各自重复序列提交/截止计算。原新鲜度/玩家/凭据/序列限制不放宽。
- 协议4、DSP普通震动1、PCM消费者19、反馈11、PCM导出12、观察12项通过（59）；未进行实际设备输出。

## 普通震动握把→扳机倍率（2026-12-11）

- 新增配置pcm_rumble_trigger_multiplier/CLI --pcm-rumble-trigger-multiplier，0..4、默认1；仅source=rumble且扳机启用时，与pcm_trigger_gain相乘。压力联动、按侧握把关闭和最终TriggerRouter限幅保持。0倍扳机静音但对应握把仍关闭，网页已说明。原生PCM不受倍率影响。
- 网页PCM扳机区新增数值输入，旧配置缺省1，保存/校验/启动参数/实际输出已贯通；需保存并重启会话，服务需重启加载新代码。
- 配置启动12、设置22、PCM输出22项通过（56）；覆盖2倍、原生PCM不变、4倍最终限幅、0倍和非法参数，以及保存回读。另DSP输出26项通过。未实机测试，未改用户当前倍率或中断会话。

## PCM 数值参数定义统一（2026-12-11）

- 新增pcm_parameters.NumericOption及四项不可变配置定义：握把增益、配置弱信号增强、扳机增益、普通震动转移倍率。设置校验和profile启动读取共用定义；扳机增益与倍率也贯通CLI默认值/校验和输出层验证。旧字段缺省保持，未改变现有配置。
- 配置弱信号增强仍1..4；底层实验CLI原有更宽增强范围未在本次收紧。前端HTML数值范围保持现有。
- 统一拒绝bool/字符串/非有限值及超大整数，倍率0合法而扳机增益0仍不合法。共享参数3、启动12、设置22、PCM22、DSP26、运行管理22项通过（107）；未实机验证。

## 网页 PCM 参数定义同步（2026-12-11）

- NumericOption.public_schema包含default、数学边界、界面最小值和step；/api/state返回pcm_parameters。网页选择配置时同步四项PCM数值控件及增益滑块范围/步长，缺省值优先读后端定义，不覆盖已有配置值。
- 后端旧版缺schema时保留静态范围和缺省，范围异常时跳过界面更新。UI原增益最小0.01、配置增强1..4和倍率0..4保持。
- 参数定义4、设置接口22项通过（26），另通过参数界面兼容、基线门控JS回归及脚本语法；未进行浏览器视觉或手柄实测。

## 持续会话状态语义整理（2026-12-11）

- 新增session_progress.py只读状态投影：区分消费者启动次数、已结束运行和当前连接统计分段，分段文件限读8192字节并校验session_id/cycle/计数类型。旧连接、缺失、异常或过大分段不归属当前连接。
- RuntimeManager状态新增session_progress；网页PCM会话显示启动次数和本连接已保存段数，未知显示—，并将PCM运行详情中本轮改为本次连接。DSP短轮次语义保持。参数页旧30秒固定轮次文案同步修正。
- 状态投影4、运行管理22、设置22项通过（48），基线JS回归及语法通过；未进行浏览器视觉/手柄实测。

## DSP 原生叠加转扳机复用 PCM 机制（2026-12-11）

- NativeRumbleFeed暴露当前报告last_native_pairs（叠加前原生分量）；DSP在原生分量有效时将其按pcm_trigger_gain和pcm_rumble_trigger_multiplier送入对应扳机，与已有DSP扳机信号叠加后由TriggerRouter统一限幅。按侧压力生效时关闭对应混合握把，松开恢复；无原生分量时保持原DSP音频行为。
- 复用pcm_trigger开关、pressure_linked、PCM压力模式/马达模式和倍率。新增内部--native-trigger-transfer：build_command原生代理overlay及live_supervisor Moonlight DSP原生输入均接入；无需DSP trigger_preset即可启用硬件扳机通道，停止清理仍复用设备会话。
- DSP区补充共享控制说明，日志新增native_trigger_settings/native_trigger_transfer_reports，trigger_output含原生/PCM扳机路径。修正Moonlight DSP原生路径日志mode取实际mixer.mode。
- 专用DSP转移4、原生混合11、DSP输出26、原生代理14、PCM22、监督30、运行管理22、参数启动12、设置22、Moonlight普通震动1项通过（164）；包含左右单侧、释放恢复、无原生不转移、2倍/4倍限幅与0倍静音。未实机验证、未更改用户当前配置。


### 2026-12-11：DSP 混合配置与离线测试整理

- DSP 转移配置与 PCM 分开；`trigger_policy.independent_dsp_profile` 集中处理旧字段回退，保存前先迁移基础配置，避免 PCM 编辑改变旧 DSP 设置。
- DSP 原生握把使用握把增益，转移使用未缩放载波 × DSP 扳机增益 × 转移倍率；最终保留安全限幅。废弃的 DSP 独立转移增益保存时删除。
- 原生叠加监督测试显式模拟设备存在，并设置有限等待，避免无手柄环境挂起。`test_native_overlay.py` 全部 14 项离线通过。
- 尚未实机验证；不要据离线测试推断机械手感和长期游玩稳定性。


### 2026-12-11：客户端集中回归

- 组合运行 runtime_manager、supervisor、PCM、native、DSP、live_grip_pcm、direct_lifecycle、settings、pressure_mix 测试：293 项，全部通过（约 10 秒）。
- `node --check ui/app.js`、`test_native_mix_ui.js`、`test_pcm_parameter_ui.js` 通过。
- 覆盖独立配置保存、混合策略、输出限幅、设备等待、恢复重试、停止与清理、消费者状态及诊断映射；这些属于离线模拟，不能替代真实 Moonlight 断线重连、物理热插拔和长期机械输出验证。
- 主机源码诊断补丁仍未构建部署。本轮未启动物理输出或修改主机。


### 2026-12-17：整理提交前回归

401 项指定范围离线测试通过，网页语法与两组 UI 检查通过。整合 DSP 音乐／电影内容滤波、持续模式预填充等待、Linux 本地预设相对路径、三处身份就绪查询有限重试，以及 Moonlight 升级／回滚工具。主机官方版本为 2.24.36，本地诊断源码补丁未部署。近期实际游玩用户反馈较稳定，不代表新版全部场景已实测。
