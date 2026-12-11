> 历史开发记录归档：内容按当时状态记录，可能与当前实现不同。当前功能与使用入口请阅读 [README](../README.md)。

# Flydigi APEX 6 Pro Linux X-Haptics bring-up

> **Windows 主机部署与当前改动**：请先阅读 [主机配置说明](../docs/windows-host-setup.md)。下文包含历史开发记录，旧状态不代表当前部署情况。

接手开发先读 [当前交接文档](../HANDOFF.md)；新会话可复制 [交接提示词](../HANDOFF_PROMPT.md)。

已接通本机连续实时 PipeWire→Go DSP→握把，并在 Moonlight VRR 串流《漫威蜘蛛侠 2》时完成两轮 10 秒实测。用户确认增益 0.3 的震感可接受、游戏输入正常、结束后安静。后续本机记录已验证扳机输出（需扣动 L2/R2）、压力联动、监督循环和设备热重连，并有接收器运行记录。当前仍是单次不超过 30 秒的实验工具集；原生震动单一拥有者/Fusion、可靠人声检测及官方全模式效果尚未完成。

`apex6-inspect` 只发送一次查询身份的 `GetInfo (0x01)`，保存应答原文，不开启马达、不改配置、不创建虚拟设备。它复用固定提交的协议与 Linux 传输代码；这不构成协议已在本机硬件上验证。

## 本地设置与运行控制

在项目目录运行（仅需 Python 标准库和本机浏览器）：

```sh
bash settings.sh
```

脚本优先使用 **127.0.0.1:18769** 并打开浏览器；再次运行 `bash settings.sh` 会认证并复用本项目已有服务，不重复开服务、不启动输出。固定端口让浏览器更容易保留上次配置选择；若端口被其他程序占用则回退空闲本机端口，不接管其他程序。服务令牌仍每次新启动生成；不要把裸地址当作完整登录链接。运行中的版本落后时，重新打开会提示到原终端停止输出并重启，不自动中断会话。

旧版通过随机端口直接启动的服务没有新注册记录，**第一次升级请先停止输出，在原终端 Ctrl+C 退出旧服务，再 `bash settings.sh`**。本项目私有注册记录位于用户运行目录，权限0700/0600，只有带原令牌的本机认证成功才复用；不按PID或占用端口盲目接管。也可使用 `python3 tools/settings_ui.py --port 0` 启动独立实例（不参加复用），或 `python3 tools/settings_ui.py --reuse --open` 使用固定默认端口复用入口。

可选安装应用菜单快捷方式（只写入启动项，不启动服务或输出）：

```sh
bash settings.sh --install-shortcut
```

之后在 KDE 应用菜单搜索 **Flydigi XHaptics**，点击即可打开/复用 Web。快捷方式保留终端，方便 Ctrl+C 退出；项目搬家后重新安装即可。关闭浏览器标签不停止服务或输出，须显式“停止输出”或退出原服务。

页面顶部新增“重新载入配置 / 选择声音 / 调整震感 / 检查设备基线”。重新载入会保留当前配置选择、更新磁盘版本；若有未保存修改先询问，可取消。重载不停止/启动输出、不应用热更新，重新清空启动确认。无需为了载入外部修改的profile反复刷新整页。

### 控制台布局

Web 已按任务拆成四区：“声音与震感”“过滤与保护”“设备与基线”“运行诊断”。桌面编辑区在左、真实运行卡片在右常驻；窄屏运行卡片在前、编辑区在后。配置名称/文件、终端命令以及已禁用的原生原型折叠收纳。快捷按钮会切到对应工作区；保存仍检查所有参数，并展开无效字段所在区域，不因折叠隐藏跳过校验。编辑值与实际运行配置继续分开，切换区域不保存或启动输出。

1440px和390px浏览器夹具验证无横向溢出，参数保存、区域切换、快捷跳转及诊断可见性通过；生成截图但本环境无法读取图像，不宣称完成视觉美观验收。证据 `evidence/layout-moonlight-exit-20261207/`。重启旧设置服务后加载新版页面。

### Moonlight 原生反馈出口：观察阶段

Windows主机只读核对补充：运行Vibepollo2.17.3，具有usbip_ds5代码标记、usbip-win2驱动及包文件，但未看到活动DualSense复合设备/音频端点，也没有显式gamepad/app触觉覆盖。旧audio DLL/EXE仅是历史实现文件，不能据此认定PCM链路打通。当前观察版阻止DualSense后端attach，导致hapticsAttached=false、不声明手柄级LI_CCAP_HAPTICS_PCM；连接级callback存在并不足够，主机可能因此不发PCM。下一步需独立、显式的PCM仅观察能力及离线协商测试，然后才经授权配置主机/新建串流。未修改远程配置或驱动。证据 `evidence/windows-pcm-readonly-20261207/summary.json`。

不再创建虚拟手柄或抓取实体输入。**实际使用以 VRR 分支为准**：本机 `~/.local/bin/moonlight-vrr` 指向 `~/Applications/Moonlight-VRR.AppImage`，桌面入口为 Nonary；`/usr/bin/moonlight` 是另一个发行版安装，不能代替它。原 VRR AppImage 的精确构建提交尚未确认，原文件及隔离配置启动器不修改。

补丁工具默认显式下载源为 `Nonary/moonlight-qt master`，先解析为不可变提交再下载；支持从自己的 VRR Git 源码树读取并记录实际 HEAD，更适合同步上游：

```sh
python3 tools/prepare_moonlight_feedback.py --download-source
# 或检查自己的干净 Nonary 源码树（只检查不写文件）
python3 tools/prepare_moonlight_feedback.py --source-tree /path/to/moonlight-vrr --check
# 生成补丁到源码树以外，不修改上游文件
python3 tools/prepare_moonlight_feedback.py --source-tree /path/to/moonlight-vrr \
  --out build/moonlight-vrr-feedback-patch
# 官方分支仅用于兼容回归，需要明确指定
python3 tools/prepare_moonlight_feedback.py --download-source \
  --repo moonlight-stream/moonlight-qt --ref v6.2.0 --out build/moonlight-official-feedback-patch
```

输出包含 `gamepad.cpp`、`MoonlightFeedbackExport.h`、仅入口差异的 `gamepad.patch`、**含头文件新增的完整 `feedback.patch`** 及 `manifest.json`。清单记录 repository/ref/commit、源/头文件/补丁哈希、三个反馈函数体哈希及额外触觉路径警告。输入原文件、系统客户端和 `reference/` 均不修改。结构检查允许无关 VRR 改动，但要求三个函数签名唯一、已知物理出口及 adaptive report 的释放方式仍匹配；改动异常、重复补丁均拒绝。整文件哈希用于溯源，不再强制等于官方6.2.0。上游版权与GPL见NOTICE。

**这还不是已安装可用的原生叠加。** 已在独立源码树编译完整 Nonary VRR 反馈补丁客户端，产物为 `build/moonlight-vrr-compile/app/moonlight`；没有覆盖原AppImage，也未启动GUI/串流。当前验证限于链接、反馈导出符号、SDL初始化前的许可证命令和设备无关单元测试，VRR显示效果、真实手柄输入及串流回调尚未验证。

本地源码固定在 `93c43e74e7eacf1a2d37c22d26891c765153d0c4`，完整子模块提交记录于 `evidence/moonlight-vrr-build-20261207/submodules.txt`。源码树只改 `gamepad.cpp` 七行反馈入口并新增导出头文件；输入/VRR渲染源码未改。产物是依赖本机库的ELF，不是可拷贝到其他系统的AppImage。

复现本机构建（源码与已审查补丁已就绪时）：

```sh
cd '/home/dxy/项目/flydigi-xhaptics/build/moonlight-vrr-compile'
qmake6 -r ../moonlight-vrr-source/moonlight-qt.pro CONFIG+=release \
  "INCLUDEPATH+=/home/dxy/项目/flydigi-xhaptics/build/moonlight-vrr-source/pyrowave/pyrowave/Granite/third_party/khronos/vulkan-headers/include"
make -j4 release
```

本机首次编译缺少系统`vulkan/vulkan.h`；使用源码已固定的Vulkan头文件路径并递归更新qmake后成功，没有安装系统包或禁用VRR/Vulkan/Wayland/VAAPI。二进制SHA-256为 `835a70273235eb5a8fc65c6a110731c67d36a5205bcb18d1c1c4e8853d09da77`，具体构建和安全smoke证据见 `evidence/moonlight-vrr-build-20261207/`。不要把本地构建成功写成原有AppImage已更新；原`moonlight-vrr`启动器仍指向旧AppImage作为回退。

#### 方便同步上游的维护方式

#### 当前推荐：保护版仅观察入口

#### PCM 仅接收统计（新增，显式开启）

#### PCM 被拦截时的有界诊断

最近记录会话 `pcm-observation-20261207T152757.611667Z-0542dbf9a1dc` 收到3882条`pcm_blocked`、0条`pcm_observed`、raw0字节；说明回调到了，但旧日志没有具体拒绝原因。不要把它解释为游戏没有PCM，也不要播放/转换空文件。新独立构建仅增加诊断，没有放宽槽位/序号安全条件。

```sh
python3 tools/moonlight_observe.py --prepare --pcm-observation \
  --pcm-diagnostics --player 0 --seconds 30
```

正常退出旧补丁客户端后，用本次新打印的完整命令启动诊断版；先不加原始记录开关。诊断显式默认off，每个进程每类原因最多4条，包含注册/移除/reset、接收端不存在、槽位未注册/歧义、锁竞争、重复/倒序、负载不合法。记录owners、generation、当前/上一PCM序号，无波形样本。`pcm_diagnostic_samples` 仅是限额后的样本数，不是完整拒绝总数；初始化/注册诊断不会自动开始30秒观察计时，仍可回车开始。socket失效时同一限额元数据会写客户端stderr，不会回退物理震动。

当前入口默认核对 `evidence/moonlight-pcm-instance-20261208/build.json`，新binary SHA256 `0f96dce30abe4e5021dbb33b77b5171b0fa550cfa41483472c9ae1589ac0d0b9`，取代同一路径上一构建但原AppImage/launcher不变。独立build/clean补丁applycheck/links/preSDLlicense和37/37回归通过，未自动重试串流或录制。须下一次明确观察才可定位实际原因，不宣称原始记录故障已修复。

离线修复：单手柄合并模式会把多个本地控制器映射到同一玩家槽位，旧注册表只按槽位计数，重复到达可能被误判为歧义、旧设备移除可能影响新设备。现按 SDL 实例 ID 注册/注销：同一实例重复到达幂等，不同实例共用同一玩家仍拒绝 PCM，陌生实例移除只报告不误删；新增 `already_registered/unknown_removal/invalid_instance` 诊断。这是所有权模型修正，不等同于已定位 3882 条拦截的实际原因。证据 `evidence/moonlight-pcm-instance-20261208/summary.json`。

#### 只读手柄能力检查（含陀螺仪）

```sh
python3 tools/check_controller.py
```

只读输出：本项目的 vendor hidraw 候选、evdev 手柄节点与解码后的绝对轴、以及 SDL 报告的加速度/陀螺传感器能力（ctypes 调用 libSDL2，无需 C 工具链）。切换手柄模式（XInput/DInput/Switch/DS4）后可直接重跑，看 `gyro_available_to_moonlight`。当前实机：`/dev/hidraw8`、`event23 Generic X-Box pad`、SDL `accel=0 gyro=0` → Moonlight 无法转发陀螺；不驱动马达、不写配置。证据 `evidence/controller-check-tool-20261208/`，CTest **40/40**。

#### 观察前预检（不启动任何东西）

```sh
python3 tools/moonlight_observe.py --preflight --pcm-observation --pcm-diagnostics \
  --record-pcm-seconds 5 --player 0
```

`--preflight` 与 `--prepare` 互斥。它校验计划参数、目标子命令所需的构建能力，以及客户端二进制是否匹配构建清单哈希；通过后打印将使用的客户端命令模板和操作清单。**不创建 socket、不占用输出租约、不启动客户端、不驱动马达。** 目前对受信构建 `0f96dce3…` 预检通过（能力：observe_guards/pcm_observation/pcm_recording/pcm_diagnostics）。缺失能力、错误组合（诊断或记录但未开 PCM 观察）会直接拒绝。预检不能证明主机会发 PCM 或游戏支持 DualSense，只降低操作出错概率。证据 `evidence/offline-preflight-20261208/`。

#### 观察结束自动归纳

给 `--prepare` 加 `--summarize`，观察写入后自动调用汇总工具、生成 `verdict.json` 并打印结论：

```sh
python3 tools/moonlight_observe.py --prepare --pcm-observation --pcm-diagnostics \
  --summarize --player 0 --seconds 30
```

推荐顺序：先 `--preflight` 确认构建与参数 → `--prepare --summarize` 观察 → 结束后直接看打印的结论（证据目录里同时有 `summary.json/events.jsonl/verdict.json`）。仍需你手动启动客户端/串流并按回车开始计时；自动归纳只读已保存证据，不连接设备、不额外录音或驱动马达。

#### 多次会话趋势表

```sh
python3 tools/summarize_observation.py --scan evidence          # 全部 pcm-observation-*，按时间序
python3 tools/summarize_observation.py --scan evidence --json   # 机器可读
```

按目录名（时间戳）排序，输出每会话的结论、started、accepted、blocked、observed、非零包、记录连续性，并给出结论分布与“最差结论”（严重度启发式，不是硬件结论）。当前对 `evidence/` 的实际归纳为 4 个会话：`observed_empty×2 / pcm_observed×1 / blocked_without_reasons×1`，最差 `blocked_without_reasons`。只读既有证据，不连接设备。证据 `evidence/offline-verdict-trend-20261208/`。

#### 观察结果一键归纳

```sh
python3 tools/summarize_observation.py evidence/pcm-observation-<时间戳>-<id>
python3 tools/summarize_observation.py <目录> --json   # 机器可读
```

只读已保存的 summary.json/events.jsonl/记录索引，给出单一结论和建议：`never_started`（准备期未开始，不算零反馈）、`observed_empty`（明确窗口无任何反馈）、`blocked_without_reasons`（收到回调但被拦截且未开诊断）、`rejected_with_reasons`（附原因分布）、`pcm_observed`（含非零包/峰值/记录连续性）、`other_feedback_only`。对已有会话的归纳：拦截会话 152757 由 `first_valid_feedback`（普通 grip）启动后 PCM 全 blocked；成功会话 150033 由 `manual_enter` 启动并收到 22658 条 PCM。工具不定位拦截根因，定位仍需一次 `--pcm-diagnostics` 观察。7 项离线用例、CTest 38/38，证据 `evidence/offline-summarizer-20261208/`。

开启 `--pcm-diagnostics` 的会话还会按**时间顺序**归纳原因，并给出定性根因假设（置信度 30–90）：注册从未成功（90）、重置早于注册（70）、槽位歧义/重复所有者（65）、序号重放/乱序（55）、锁竞争（45）、接收端不可用（40）、陌生移除（30）。这只是从原因顺序推断的方向，不是确定结论；拦截会话若未开诊断仍只显示 `blocked_without_reasons`。12 项用例（7 判定 + 5 诊断）、CTest 38/38，证据 `evidence/offline-diagnosis-hypotheses-20261208/`。

判定进一步细分：`slot_registered/slot_removed/session_reset/already_registered` 视为**生命周期信息**而非拒绝。若接收器已注册、观察期 accepted 为 0 且无任何拒绝原因，结论为 `registered_but_no_pcm`——表示“能力已注册但主机/游戏没发 PCM”，**不是被拦截**，应按主机配置与游戏支持排查。只有真正拒绝原因（未注册/歧义/序号/锁/接收端/陌生移除等）才判 `rejected_with_reasons`；信息类原因叠加普通震动则归为 `other_feedback_only`。现有 15 项汇总用例、CTest 38/38。

#### 短时原生触觉 PCM 记录与离线映射

离线融合：`adaptive_trigger_map.py` 按类型解码 `0x21` 反馈、`0x25` 武器和 `0x26` 振动；`0x00/0x05` 停止，未知或无效效果不产生振幅。微动扳机只在明确按下时给出候选振幅，不还原阻力或行程，也不生成实时输出。

握把可在现有转换命令中加入 `--rumble-timeline /path/to/rumble.json --rumble-gain 0.25`，通过 `--gain` 与 `--rumble-gain` 分别手动调节 PCM 与普通震动。时间线为 JSON 数组，例如 `[ {"start_ms":1500,"duration_ms":200,"low":32768,"high":16384} ]`。时间以记录首帧为零点，强弱马达幅度为 0–65535；后续事件替换前一事件，时长结束或时长为零即停止普通震动。混合后统一限制到 0.06。`--verify-only` 可只看结果，不写波形；预设对比和推荐暂仅适用于纯 PCM。工具不会自动将 Moonlight 日志对齐到录音，也不会播放生成文件。

记录能力已加入独立VRR构建，默认关闭，不自动开始真实记录或播放。最新构建校验记录为 `evidence/moonlight-pcm-recording-20261207/build.json`，当前观察入口默认使用它；原AppImage/launcher不变。需要明确记录时：

```sh
python3 tools/moonlight_observe.py --prepare --pcm-observation \
  --record-pcm-seconds 5 --player 0 --seconds 30
```

这会打印带额外 `XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS=5` 的新客户端命令；**不会自动运行客户端或启动马达**。记录从该新进程首个有效触觉PCM回调开始（可能是菜单或静音），不是从回车或第一个非零事件开始。建议准备好目标场景再重开客户端，不能把本工具当可随时按键截取已有客户端的录制按钮。准备/观察窗口仍独立有界；客户端与接收端均限1..60秒、最多12000包、原始样本最大11.52MB。进程重连不会重置发送帧数预算，录满不自动重录。

默认无记录开关时只收统计，收到未经启用的raw包直接拒绝。启用后在本次证据目录增加 `haptics.s16le` 和 `haptics-index.json`，包含48kHz/S16LE左右执行器采样、SHA256、序号/连接代次/时间/偏移索引。这不是麦克风或普通游戏声音录音。缺包记录在索引，不能隐瞒为连续波形。停止/中止关闭文件并保留已有记录；无样本时也不生成可播放结果。

离线转换（只生成文件，不访问手柄）：

```sh
python3 tools/convert_haptic_pcm.py --recording evidence/pcm-observation-实际记录目录 \
  --out build/pcm-mapping-新目录 --gain 0.03
```

先校验哈希、索引、序号和连接代次，不连续记录直接拒绝。转换器读取上限与录制端一致：最长60秒、12000包、原始PCM 11.52MB，索引最多4MiB；另校验包索引、采样帧数和时间戳跨度，不裁剪越界记录。命令行转换通过可重复的 `RecordingSource` 和 769-tap 流式窗口读取原始帧；滤波器是惰性生成器，预设比较在一次FIR遍历中累计各增益档位统计，不保留整段滤波数组。兼容 API `load_recording()` 仍返回列表供小型离线调用。用769tap低通350Hz后由48kHz降至1kHz，左右保留，默认增益0.03、不归一化、离线转换 cap0.06，输出 `motor-1khz.f32le` 与 `mapping.json`。普通震动时间线混合器也接受最长60秒、最多2000个事件。该输出未按APEX执行器频响校准，不能宣称还原DualSense；不去DC、不保证墙钟同步，边缘零填充可能影响瞬态。握把文件探针仍限制6.5秒，长映射目前只用于离线分析，不代表可直接播放。流式预设比对与全套CTest记录见 `evidence/offline-pcm-reader-20261209/`。

### PCM 映射滤波候选的离线评估

`python3 tools/analyze_pcm_mapping.py --recording-root evidence --representative evidence/pcm-observation-20261209T095308.733897Z-18f8b2156bae --out evidence/offline-pcm-mapping-analysis-20261210/report.json` 会先通过现有哈希/包索引/序号/时间戳校验，只统计可验证连续录音；比较当前350Hz与375/400Hz候选的FIR频响、已存PCM频带能量，以及代表录音在0.03和0.0545增益下的峰值/RMS/削波/样本差异。它是离线频谱与算法数字对照，不接入运行路径、不播放、不校准APEX执行器，也不能推断主观纹理。

现有证据：37个录音目录中22个非空录音通过严格校验（269.8秒、255个完整1秒FFT窗口及19个尾部窗口）；14个无原始包索引，1个时间戳不连续，均未拼接。有效样本350–500Hz占聚合源功率约2.23%。769-tap Hamming FIR 在350Hz为−6dB、500Hz约−58.9dB；400Hz候选在400Hz为−6dB、500Hz约−47.7dB。代表28.26秒录音上，375/400Hz候选在0.0545下总RMS仅增加约0.24%/0.20%；相对350Hz，超过1e−4的输出帧分别为2,096/3,141（共28,260帧），没有削波。代表映射现在按全局输出中心逐帧只统计一次，含真实文件首尾零填充语义。缺少执行器频响和受控手感A/B，因此当前保留350Hz默认值。合成120 Hz/20 ms突发显示数字滤波预振铃约3.3–3.8%峰值，停止后高于峰值1%的数字输出持续3–5 ms；不能当作真实马达机械尾音，也不据此添加淡出或补尾。报告、复现脚本与9项分析测试见 `evidence/offline-pcm-mapping-analysis-20261210/`、`tests/test_pcm_mapping_analysis.py`；全量 CTest45/45通过。

无硬件先演练（合成数据，非真实游戏片段）：

```sh
python3 tools/convert_haptic_pcm.py --make-sample /tmp/synth-rec --sample-seconds 1 --sample-freq 60
python3 tools/convert_haptic_pcm.py --recording /tmp/synth-rec --verify-only    # 只校验+源侧指标，不写文件
python3 tools/convert_haptic_pcm.py --recording /tmp/synth-rec --out /tmp/synth-out --gain 0.03
```

`--verify-only` 报告源侧左右峰值/RMS/直流偏置（`mean_dc/int16`）与映射预览，不写波形；`--make-sample` 仅生成合法有界记录目录（频率限1..350Hz，在抗混叠带内）。DC 只报告不自动去除。合成数据只能验证管线与边界，不代表真实触觉质量。证据 `evidence/offline-conversion-tooling-20261208/`。

#### 增益区间推导与合成压测

```sh
python3 tools/haptic_gain_advice.py --summary evidence/pcm-observation-<...>/summary.json
python3 tools/haptic_gain_advice.py --peak-int16 22542
```

基于成功会话 `150033`（峰值 22528/22542，非零包≈100%）：

| 指标 | 值 |
|---|---:|
| 理论不削平增益 | 0.0872 |
| 含 10% FIR 过冲余量的安全增益 | 0.0793 |
| 内容相关推荐增益（峰值≈80%cap） | **0.0634** |
| 当前默认 0.03 的输出峰值占比 | 34.4%（量化 delta 仅 2） |
| **满幅通用安全上限 `cap/1.1`** | **≈0.0545** |

结论：当前默认 0.03 明显没用满 ~16 个量化级；`0.0634` 只在“场景峰值接近 150033”时安全，**更响的场景可能削波**；若要不依赖场景，固定增益应 ≤ `0.0545`（满幅输入加过冲余量也不削）。这只是算术，不是手感或热验收。

合成压测（10 项）覆盖：静音精确为零、满幅正弦在 0.0545 下不削（峰值≤cap、0 削波、>0.04）、0.06 对满幅会削、瞬态衰减不削、脉冲夹 700ms 静音的静音段保持安静、直流偏置透传不被去除、左右不对称与符号保持、330Hz 带边保留而 4kHz 被压到 <1%。证据 `evidence/offline-gain-stress-20261208/`，CTest **39/39**。

增益已做成显式预设，转换时可直接选用：

```sh
python3 tools/convert_haptic_pcm.py --recording <目录> --verify-only --gain-preset content_150033
python3 tools/convert_haptic_pcm.py --recording <目录> --out <新目录> --gain-preset universal_safe
```

| 预设 | 增益 | 对 150033 峰值的预计 |
|---|---:|---|
| `legacy` | 0.03 | 峰值0.0206（34%cap，delta2） |
| `universal_safe` | 0.0545 | 峰值0.0375（62%cap） |
| `content_150033` | 0.0634 | 峰值0.0436（73%cap，delta5） |

`--gain` 与 `--gain-preset` 互斥；`mapping.json` 会记录所选预设、源峰值与预计输出峰值/占比/量化级/是否钳位。**`gain` 是钳位前的缩放系数（限 0..1）**，输出始终硬限到 cap 0.06——`gain` 超过 cap 只是增加削波，不会抬高上限；`content_150033` 仅在场景峰值接近该会话时安全。证据 `evidence/offline-gain-presets-20261208/`，CTest **39/39**。

拿到片段后自动推荐档位（只打印、不写文件、不播放）：

```sh
python3 tools/convert_haptic_pcm.py --recording <目录> --recommend
```

在“零削波”的预设中选**量化级最多**的一档（并列时取较高增益）；若所有档都会削波（源峰值超出安全余量），则保留削波最少的一档并明确 `warning` 与 `all_presets_clip=true`，不会把风险藏起来。已验证：近峰值0.7→推荐 `content_150033` 不削；满幅1.0→排除会削的 content；自定义高温档→`all_presets_clip` 并告警。证据 `evidence/offline-preset-recommend-20261208/`，CTest **39/39**。

转换已做性能重构：滤波只做一次（缓存 FIR 核），增益在滤波后施加，`--compare-presets`/`--recommend` 复用同一滤波结果。10 秒（48 万帧）实测单次 7.7→4.8s、三档对比 23.4→5.2s（约 4.5×）。映射语义与 cap0.06 钳位不变。证据 `evidence/offline-convert-speedup-20261208/`，CTest **39/39**。

同一片段对比三档（只打印、不写文件）：

```sh
python3 tools/convert_haptic_pcm.py --recording <目录> --compare-presets
```

按 legacy / universal_safe / content_150033 各算一次，输出每档的 `gain`、预计/实际峰值、`clipped_channel_samples` 与量化 `levels_used/neutral_ratio`。合成近峰值示范：量化级 legacy4 < universal6 ≤ content6，且 content 档仍不削（峰值≤0.06）。这是“档位/量化级/削波”的对照，不是手感结论。证据 `evidence/offline-preset-compare-20261208/`，CTest **39/39**。

9项新增记录/转换及9项观察时序测试、全套37/37通过；C++导出合成样本逐字节一致，默认不导出，接收器文件集成、缺包拒绝、反混叠与左右/静音保持验证通过。独立VRR重编译、完整补丁apply-check/动态库/SDL前许可证退出通过。本轮没有开始真实记录或马达输出，证据 `evidence/moonlight-pcm-recording-20261207/`。

**观察计时已修复：** `moonlight_observe.py --prepare --pcm-observation --player 0 --seconds 120` 现在先绑定socket等待准备（默认最多600秒，可用`--wait-seconds`设为0..600）。回到观察终端按回车，或收到首条有效反馈，才开始120秒观察；无需在打开GUI/选应用时抢这120秒。无交互终端只能由有效反馈开始，stdin EOF和无效报文不会触发。`--wait-seconds 0`保留立即计时方式。

结果自动保存到打印的 `evidence/pcm-observation-*/summary.json` 和有界1MiB `events.jsonl`，仅保存统计与状态，不含原始PCM。`observation_started=false/stop_reason=waiting_timeout` 表示准备期未开始观测；手动回车开始后计数全零，才表示明确观察窗口无报文，两者都不能单独证明游戏不支持PCM。Ctrl+C/SIGTERM中止会保存摘要、释放socket和租约；不要复用超时后的旧客户端命令，需使用下一次打印的新socket。准备期间租约也保持占用，不能同时启动本项目马达输出。修复仅离线验证，未打断用户串流或重新运行游戏，证据 `evidence/observer-timing-20261207/`。

入口可见性排查更新：用户报告找不到XHaptics PCM Observer，远程文件仍为新增后的5项、哈希一致；服务进程尚未重载是可能原因。经用户单独确认已退出串流并批准重启，只重启一次ApolloService（Sunshine184016→171740），配置未改，47984/47989/47990/48010本机TCP连通通过；客户端是否显示新入口尚未直接验证。不要重复添加同名入口。上次120秒观察器先结束，客户端约149秒后才启动串流，且launch记录手柄bitmap为0，零报文不能当PCM失败。下次先核对入口及手柄在线，再开启新的有界观察。证据 `evidence/host-app-reload-20261207/summary.json`。

主机准备更新：经用户单独批准，仅在远程Vibepollo `apps.json` 新增 **XHaptics PCM Observer** 桌面入口，`dualsense-haptics=true`、客户端命令禁止、全局准备命令跳过；原四个入口及其他字段语义完全保留。没有改全局gamepad、装驱动、重启服务或启动串流。当前只是配置文件写入并复核通过，应用列表是否热加载未强制验证。主机备份/审计/前后哈希见 `evidence/host-pcm-observer-entry-20261207/summary.json`。

下一次反馈试验仍需显式启动观察器、手动打开其打印的补丁版VRR命令，刷新应用列表后选择这个**新增入口**，不要改原Desktop。该入口会在未来启动串流时尝试USB DualSense分配，可能等待音频端点就绪或因缺能力而拒绝；当前没有启动过它，因此不能称已生成PCM。

本地 `tools/host_pcm_app.ps1` 提供 Plan（默认只读）、Apply（明确ExpectedSha256、原子备份、原入口逐项验证）、Rollback（精确审计与当前哈希匹配才回退）。需要回退时在主机内存加载或另行复制该工具后，以此次审计执行：

```powershell
.\host_pcm_app.ps1 -Action Rollback `
  -ExpectedSha256 c123da8d1bba875e0640b258590afe5a69376ab3c4e3aaa4deae2a3360b49c0c `
  -AuditPath 'C:\Program Files\Apollo\config\apps.xhaptics-audit-20261207T140433948Z-a5eaa5078547465faa6aee54c8ead041.json'
```

这不是请求现在回退；只记录精确操作。若其他应用后来修改了apps文件，工具会拒绝，不能强行覆盖。工具未保存SSH凭据，也未作为文件安装到主机。

当前独立VRR构建追加了诊断接收能力，不再依赖实体DualSense播放后端来申请触觉PCM。默认不声明该能力，必须显式：

```sh
python3 tools/moonlight_observe.py --prepare --pcm-observation --player 0 --seconds 30
```

入口校验 `evidence/moonlight-pcm-observation-20261207/build.json` 与实际二进制哈希，占用本项目输出租约、准备私有观察socket并打印另一终端的patchedVRR命令，**不自动打开客户端或连接串流**。命令额外带`XHAPTICS_FEEDBACK_PCM_OBSERVE=1`，并保留观察保护。当前二进制SHA256为`588ae2f8ab9a9c71a026822dc850c3bb7e4e9e3a99561f9e49d2488e6854115d`，覆盖同一路径旧产物；旧build哈希仍作为历史证据，原AppImage未变。

仅当显式socket/observe-only/PCM观察同时开启、明确玩家和私有接收端就绪，手柄到达时才通过独立统计接收器声明`LI_CCAP_HAPTICS_PCM`，不把`hapticsAttached`伪设为true、不改变控制器类型、输入映射或创建虚拟设备。选定槽位多所有者时拒绝；拔出及会话进出重置注册/序号，重新连接有新generation。回调上限240帧、48kHz/S16LE双执行器，try-lock不等待生命周期锁，仅计算左右峰值、RMS、非零样本数；不保留/导出原始PCM，不连接DSP或马达。序号重复/倒序拒绝，uint32回绕允许。协议自身没有设备代次，因此generation为本地观测，不能把旧网络包绝对归属到新设备的保证写成已实现。

观察器区分`pcm_observed`与`pcm_blocked`，汇总PCM帧数、非零包/样本数和峰值。出现`pcm_observed`只证明客户端回调收到统计输入；非零才说明此包有非零触觉采样，但都不证明主观手感。没有回调时应分别核对连接feature、手柄cap、主机复合设备、游戏支持及音频端点，不因零计数就直接提高震动增益。

新增补丁生成使用`--pcm-observation`并审计第四个`input.cpp`生命周期文件：

```sh
python3 tools/prepare_moonlight_observation.py --source-tree build/moonlight-vrr-source \
  --pcm-observation --previous-manifest build/moonlight-pcm-observation-patch/manifest.json --check
```

完整/增量补丁和四文件哈希位于`build/moonlight-pcm-observation-patch/`，上游变化仍需重新审查，不能对旧三文件清单默默接受新增生命周期审计。独立客户端已重新编译、完整补丁clean apply-check/动态链接/SDL前许可证退出通过；7项PCM专项、8项观察保护和11项反馈测试、全套CTest35/35通过。没有实际运行PCM观察/GUI/串流，也没有修改远程主机、输入抓取或马达输出。主机Vibepollo配置与真实游戏PCM到达仍待明确安排验证，证据`evidence/moonlight-pcm-observation-20261207/`。

#### 仅传统反馈观察（保留入口）

在审计传统rumble之外的VRR路径后，独立客户端已追加观察保护：跳过被抑制玩家的物理震动能力探针，不创建其DualSense ALSA/蓝牙波形后端，并在DualSense PCM/扬声器、Steam主机触觉/设置回调入口拦截。`XHAPTICS_FEEDBACK_OBSERVE_ONLY=1`且显式设置反馈socket时，对所有玩家抑制这些已审计出口，只导出所选玩家；没有socket opt-in时仍保持原行为。LED、传感器、底层初始化、驱动及外部应用写入不在“全局独占”声明内；不要把它当成内核级禁止所有震动。

更新后的构建产物仍为 `build/moonlight-vrr-compile/app/moonlight`，SHA-256 `9b5854bec2379481aa0167468dc3ba02fa0ce19b5cd0b4afbcf2c5a6953d084b`；它取代下方历史初次构建哈希，不是对原AppImage的更新。完整清洁源码补丁为 `build/moonlight-observation-patch/observation.patch`，增量补丁为 `incremental.patch`，manifest记录三个已审计源文件的哈希。重新生成时：

```sh
python3 tools/prepare_moonlight_observation.py --source-tree build/moonlight-vrr-source \
  --previous-manifest build/moonlight-observation-patch/manifest.json --check
```

上游三个审计文件变化会要求重新审查后显式 `--accept-audited-changes`，签名/输出所有权结构不匹配仍拒绝；工具不自动修改checkout。完整补丁已对清洁固定提交通过apply-check，独立客户端增量编译成功。

**准备反馈观察（需自己明确运行，不会自动开客户端）：**

```sh
python3 tools/moonlight_observe.py --prepare --player 0 --seconds 30
```

该入口先核对保护版二进制与构建记录哈希、占用本项目输出租约、创建私有临时socket，再打印另一终端可运行的补丁版VRR命令；不会替你打开GUI/连接串流。命令保留原VRR隔离配置/缓存并带观察保护环境变量。观察期间音频马达输出不能同时启动；退出已有Moonlight后再自行手动启动补丁客户端，结束后退出补丁客户端。观察器不操作实体输入、不调用HID、不录音、不驱动马达。直接 `moonlight_feedback.py --listen` 也持有同一租约，但不会替用户选客户端。

新增回调类型 `pcm_blocked/speaker_blocked/steam_blocked/settings_blocked` 仅记录被拦截，不携带或合成原始PCM，不解释成原生强弱值。握把/扳机传统幅值仍可观察；收到报文不等于实际手感验收。原虚拟叠加模式继续禁用。

验证：11项反馈出口及6项观察保护专项、完整CTest34/34通过，完整客户端构建与SDL前许可证smoke正常，原AppImage/launcher哈希未变。本轮没有真正运行观察器监听游戏、没有GUI/串流、输入抓取或马达输出。证据 `evidence/moonlight-observation-20261207/{summary.json,build.json,ctest.xml}`。

#### 传统反馈补丁同步流程（历史基础）

保持 VRR 上游跟踪分支干净，把本项目反馈改动放在单独一份本地提交/补丁，不复制维护整个 Moonlight 源码：

1. 在源码树之外保留上次生成的 `manifest.json` 和 `feedback.patch`。先处理未提交改动，正常同步你的 Nonary 上游，**不要将本项目补丁合并进上游跟踪分支**。
2. 在尚未打反馈补丁的更新后源码树运行 `--check --previous-manifest /path/to/previous/manifest.json`。未涉及反馈函数的VRR更新可通过；三个函数体任意变化时明确失败，需要查看上游差异后才可显式 `--accept-feedback-changes`。签名/物理出口/内存所有权不兼容不能用该选项跳过。
3. 重新生成输出到新目录（不要覆盖上次清单），加上同一 `--previous-manifest` 参数。对自己的工作分支执行 `git apply --check /absolute/new/feedback.patch`，通过再 `git apply /absolute/new/feedback.patch`；或将本地反馈提交rebase到更新后的Nonary并解决冲突。工具不fetch/rebase/commit你的checkout。
4. 单独构建新VRR产物，先做输入与反馈观察验证再替换自用构建；保留原VRR AppImage作为回退。不要用每夜AppImage直接覆盖带本地补丁的产物，那会丢失反馈出口改动。

本次真实源验证：Nonary提交`93c43e74e7eacf1a2d37c22d26891c765153d0c4`及官方v6.2.0提交`de2467e433821664cdd2224aad8c89a625be1ad9`均可生成且通过完整 `git apply --check`。**Nonary有DualSenseHaptics/ControllerHaptics/SteamControllerHost额外路径，本补丁只覆盖三个传统反馈入口，不能宣称接管所有原生触觉。** 未完成额外PCM/扬声器/驱动路径审计前，不与本项目实体马达输出叠加；完整客户端已构建，但VRR渲染和实际回调仍待实机验证。

后续明确准备反馈观察时，先停止本项目所有马达输出，再建立私有目录并启动有界观察器：

```sh
mkdir -m 700 /tmp/xhaptics-feedback-USER-UNIQUE
python3 tools/moonlight_feedback.py --listen \
  --socket /tmp/xhaptics-feedback-USER-UNIQUE/feedback.sock --player 0 --seconds 30
```

在另一终端仅对**另行编译的patched VRR客户端**设置 `XHAPTICS_FEEDBACK_SOCKET` 为同一路径、`XHAPTICS_FEEDBACK_PLAYER=0`（零起算），再启动它并连接串流，保留原 `moonlight-vrr` 的独立 `XDG_CONFIG_HOME` / `XDG_CACHE_HOME`。所选玩家的**这三个出口**会导出并抑制实体震动；socket缺失/满/无权限时也不回退这些出口。其他玩家及VRR新增触觉路径未接管，因此观察试验不同时启动本项目马达输出，也不把它当全系统独占。环境变量读取一次，需退出patched进程重启才能改变。

观察器只收本用户、凭据PID与报文一致、指定玩家、250ms内且序号递增的报文，不打开输入/HID/音频，不混入DSP、不驱动马达。它保存/显示的是回调强弱幅度和原SDL请求时长上限30000ms，不是实际触感、机械持续时间，也不是马达反馈；超时停止会删掉自己绑定的socket。未来混合需要独立设计回调续时、失联归零和唯一物理写入者，不能直接把稀疏回调当连续心跳。当前Web原生叠加继续禁用。

验证：官方/VRR实际提交及完整补丁apply-check、完整VRR编译及预SDL许可证退出通过；9项C++/Unix凭据/观察器CLI/漂移/重复补丁/函数体同步门控测试及上游摇杆合并单元测试通过，完整CTest33/33。未启动patched GUI或串流、未开虚拟设备或马达。下一步完成额外反馈路径审计，再明确安排输入/反馈观察，最后考虑混合器。

### 声音程序选择（2026-12-08 起仅 Moonlight 单流；下方“全局声音”为历史）

> **架构已收敛为私人定制 / 仅 Moonlight 单流。** 全局输出设备（`Audio/Sink` 混音）模式、`xhaptics-render-monitor` 及其构建工具已移除；旧配置若为 `audio_source_mode=system` 会被明确拒绝，不会再采集全局混音。下面的“全局声音”内容仅作历史记录，已不是当前行为。上游同步现在只需关注 `tools/` 与基础 `xhaptics-render`，无需再维护 renderer overlay。

“声音来源”卡片现在只选择指定程序（Moonlight）的播放流，选择/刷新只读取 PipeWire 元数据，保存不会采集或输出。

- **指定声音程序**：先让目标程序播放声音，点“刷新程序 / 设备”，选择程序的具体播放流。同一程序的多个流分开显示；保存应用名及对象 serial，不猜测或切到其他程序。程序重启导致 serial 失效时，刷新并重新选择后保存。
- **全局声音 · 输出设备混音**：选择扬声器或耳机，监听所有送到该设备的声音（包括通知）。这是所选输出设备的混音，不是多个设备的合并，也不是麦克风；不会自动跟随默认输出设备切换。设备消失时停止当前轮次，监督器等待同名设备返回后重新解析 serial。

保存所需配置，再确认原生手柄震动关闭并显式点击“启动持续游玩”。运行中修改来源不热更新，保存后监督器在下一轮前停止。旧配置缺少这些字段时保留“唯一 Moonlight 流”行为。配置字段：`audio_source_mode`（`application` / `system`）、`playback_application_name`、`audio_node_name`、`audio_target_serial`（0 表示按唯一应用名解析；system 按设备 node.name 解析）。

全局模式使用 `build/native/xhaptics-render-monitor`。首次构建或迁移目录时运行：

```sh
python3 tools/build_audio_renderer.py
# 或 cmake --build build/native --target audio-monitor-renderer
```

构建脚本使用 Go overlay，只把自有构建产物中的允许目标从播放流扩展到显式 `Audio/Sink`；`reference/openflydigi` 未修改，原 `xhaptics-render` 保留。修改及 source/binary SHA-256 写入 `build/native/audio-renderer-overlay/build.json`，MIT 归属见 NOTICE。全局 renderer 在监督器会话中参与指纹校验。

**升级后先停止当前会话，在原终端 Ctrl+C 退出旧设置服务，再 `bash settings.sh` 使用新链接。** 本次增加了 `/api/audio-sources`，旧服务仅刷新页面无法加载该接口。

页面会记住同一浏览器地址（含端口）最近选中的已保存配置，刷新优先恢复；配置已删除时回退默认项。不保存未保存编辑，不恢复启动确认或自动开始输出。服务换了随机端口属于新地址，不保证继承该偏好。声音接口 404 会明确显示“设置服务版本过旧”的重启步骤，列表状态分别显示程序流与输出设备数量。故障定位及封闭浏览器回归见 `evidence/ui-source-refresh-20261207/summary.json`。

验证：音频选择、麦克风排除、来源消失/歧义拒绝、全局 VAD 目标校验、设置保存往返及 RuntimeManager 合成来源均有离线测试；全套 CTest 27/27。假服务浏览器验证了程序选择、全局选择、内存保存与重载，运行接口固定 403；没有采集或马达输出。监听版/原版 renderer 对 1 秒合成 PCM 输出逐字节相同。实际全局音频与新来源的硬件效果尚未验收，证据见 `evidence/audio-source-selection-20261207/`。

支持选择已有配置、自定义名称、握把/扳机预设与各自增益、扳机输出与左右路由、自动增益档位、LT/RT 压力联动、占空比保护、实验性 VAD 和 1–30 秒短时测试时长。数值是底层增益，不是官方 UI 百分比。样本上限固定为 0.06。已知格式不兼容的预设不能选择，资源缺失会提示；预设和基线仍需原路径可访问。

“校验设置”不查询 PipeWire 或手柄；“导出 JSON”下载校验后的配置；“保存”只写 `profiles/user/<自定义文件名>.json`，不覆盖预置配置，也不继承原配置的实测验收声明。保存已有自定义配置时检查版本，拒绝覆盖外部修改。载入已保存配置或保存成功后，页面提供可分别复制的**启动命令**和**参数检查命令**，均使用绝对路径。默认启动命令已改为 `live_supervisor.py --seconds 30 --cycles 0 --run --rumble-off`，持续循环直到 Ctrl+C；每轮清理和重校验，轮间可能短暂停顿，整体长时稳定性未验收。另保留按已保存的 1–30 秒时长运行的短时测试命令。须先关闭 Moonlight 原生震动，再由用户粘贴到终端运行。检查命令使用 `--print-command`，需要现有 Moonlight 播放流，但不会采集音频。未保存的修改会隐藏命令区，避免复制旧参数的命令。

自定义配置的“配置身份”区提供**删除配置**按钮，预置配置不能删除。确认后，文件移入 `profiles/user/.trash/`，可手动将对应 JSON 恢复到 `profiles/user/` 并改回原文件名；配置已被外部修改时拒绝删除，避免误删新版本。未保存修改会在确认中提示。删除不发送停止信号；新监督器会在下一轮前检测源配置缺失或版本变化并退出，当前轮不会因此立即终止。旧版监督器没有此校验，需要立即停止时仍应在其终端按 Ctrl+C。

持续命令和删除功能的离线/浏览器验收见 `evidence/settings-continuous-delete-20261207/`：取消删除保留文件、确认删除生成相同内容的恢复文件、刷新列表回到预置配置，以及持续命令复制均通过。仅用临时测试配置，现有用户配置未变；没有音频采集或硬件输出，也没有新增长时硬件验收。

页面现支持**启动持续游玩 / 停止输出 / 运行状态与日志**：先选择已保存配置，勾选“已关闭 Moonlight 原生手柄震动”，再点启动。未保存修改、已有会话或外部占用时不能重复启动。实际运行配置、版本和会话 ID 独立显示，编辑或切换选中项不改变正在执行的参数。保存后新版监督器会在下一轮前检测版本变化并退出；使用新参数需重新启动。

“停止输出”只向当前 UI 服务启动的监督器发送 SIGTERM，并等待它清理退出，不强杀、不接管终端或其他界面的 PID。“停止中”不是机械停止确认；结束后是否安静仍需观察。其他实例占用时请回原界面或终端停止。运行中的配置应先停止再删除。

页面关闭或刷新不会停止会话；服务正常退出会请求停止并等待清理。UI 服务给监督器传递生命周期管道，服务异常消失导致 EOF 时监督器也会请求停止、等待本次子进程清理。继承的输出锁在最后持有者退出前不会释放。此保护只针对协作的新入口，不代替硬件断连与长时实测。

界面与 API 绑定 loopback，使用会话令牌与来源检查。只读 GET 不启动采集或输出；启动必须经过确认的 POST `/api/runtime/start`，停止使用 `/api/runtime/stop`，状态为 `/api/runtime`。验证：`settings_ui_offline` 包含 11 项文件/API 用例；另有 8 项诊断离线用例，完整 CTest **23/23** 离线任务通过（含监督会话、输出锁和运行管理任务）。Firefox 实际页面验收覆盖开关、增益校验、保存/覆盖/重载/刷新和 500px 布局，临时配置已删除。这是 UI/本地文件验收，未做新硬件实测。证据：`evidence/settings-ui-20261207/{ctest.xml,browser-check.json,desktop.png,mobile.png}`。

## UI 运行管理与预置清理（2026-12-07）

新增 `tools/runtime_manager.py`，从保存的 profile 生成固定的 30 秒周期持续监督命令，不能从 API 传入任意命令、PID 或提高样本上限。启动时校验配置 revision，监督器也复核该 revision，避免“选择的版本”与“真正运行的版本”不一致。运行日志保存在独立 `evidence/ui-runtime-<UTC>-<随机 ID>/supervisor.log`，UI 仅显示末尾 8 KiB；配置、日志、设备基线与会话证据分别保留。

用户要求移除的两份《漫威蜘蛛侠 2》预置已从 `profiles/` 移出，归档及哈希位于 `evidence/ui-runtime-20261207/removed-presets/`。通用预置 `profiles/generic-audio-trigger-candidate.json` 成为 CLI 默认；自定义配置保留。历史游戏测试记录不删除，也不将它们扩大为通用预置验收。

本阶段验证：23/23 项 CTest（运行管理 7 项、监督会话 17 项、设置/API 11 项等），实际进程测试只运行普通短时 Python 子进程；浏览器启动/停止请求全部拦截为明确标注的模拟状态，真实后端未启动监督器。覆盖确认前禁用、未保存禁用、运行配置显示、重复启动、清理期间锁保持、外部实例不接管、服务生命周期 EOF 和删除保护。证据 `evidence/ui-runtime-20261207/`。未发起新音频/马达测试，UI 控制链路的硬件停止和长时稳定性仍待验收。

## 监督会话记录与协作输出锁（2026-12-07）

持续游玩命令不变。**从下一次启动新版监督器起**，每次调用会创建 `evidence/supervisor-<UTC>-<随机 ID>/`。旧进程不自动变成新会话，也不会按“最新目录”回填历史轮次。

- `manifest.json`：会话 ID、启动 UTC/单调时钟/boot ID、源配置和 CLI 覆盖后的配置、配置/预设/基线的 SHA-256、运行选项。预设只记录路径和哈希，不复制厂商预设文件。
- `events.jsonl`：按序追加启动、指定轮次、子进程 PID、等待串流、设备候选返回、停止请求、轮次结果和退出事件。记录的 argv 用于审计，不应直接复制带内部 FD 的子进程命令运行。
- `summary.json`：原子更新的轮次计数、失败/缺失结果数、流循环累计时间、最大流循环间隔及退出原因。间隔含清理、等待、重新校验和启动，不等于机械静默时间；累计循环时间含中性样本，不是“实际震动时长”。

每轮由监督器预分配唯一 `live-grip-*` ID，子进程写入会话 ID 和轮次；父进程只接受指定路径且标签完全匹配的结果。缺失、损坏或错属结果停止监督，不再搜索最新结果来判断重连。每轮前核对源配置和资源哈希，变化或删除则退出；不会在同一会话中自动热更新配置。指纹核对不是文件系统事务。

新的 `live_supervisor --run` 与 `live_grip --run` 使用当前用户运行目录下的协作输出锁，贯穿整个监督会话和重连等待。子进程继承同一个锁描述符，父进程异常消失后，存活子进程仍持有锁；子进程正常关闭自身描述符也不会提前解锁父进程。锁文件存在或其中的 PID 不证明进程存活，互斥以内核 flock 为准。旧版本、探针和其他应用未加入此全局锁；控制器原有设备锁及启动身份校验仍保留，Moonlight 原生震动仍需关闭。

Ctrl+C/SIGTERM 设置停止请求并向**本次调用的子进程**转发 SIGTERM，等待其清理；不会强杀硬件输出子进程。等待串流、重连延时和周期间隙可被停止请求打断。身份/RAM 不匹配优先停止；压力输入丢失走设备重试；音频停滞不能因子进程误报成功而无条件重启。`--cycles N` 现在限制子进程尝试总次数，失败尝试也计数。

UI 的“监督会话”表读取最近 8 个有效会话摘要，不探测或控制进程；“未记录退出”明确标注存活未验证。原有最近运行列表仍独立保留。删除配置不能替代 Ctrl+C。

验证为 **22/22 项离线 CTest**：15 项会话/异常用例、5 项本地锁用例、5 项分类用例，另保留所有原有任务。信号/继承测试仅使用不访问音频和硬件的短时 Python 子进程；浏览器会话行使用明确标注的模拟数据，不持久化为真实运行记录。证据 `evidence/supervisor-sessions-20261207/`。本轮未由助手发起采集、马达输出或 10/30 分钟实机验收；新版监督流程的硬件退出/重连与长时稳定性仍待验证，单轮 ≤30 秒、样本上限 0.06 不变。完整日志仍保留；`supervisor.log` 已加入大小轮转（见下方 2026-12-07 性能与 IO 小节），per-cycle 证据目录与 `events.jsonl` 仍未轮转。

## 音频与运行诊断（2026-12-07）

UI 增加“音频与运行诊断”：读取当前 Moonlight 播放节点元数据和 sysfs 接口候选，展示最近已保存运行的采集输入峰值、DSP 峰值、混合后峰值、结束原因、非中性报告数、清理/RAM、队列异常与 HID 写耗时。页面载入和手动“刷新诊断”会执行有 2 秒时限的 `pw-dump` 元数据查询；不会录音、打开 HID 或发送身份/马达命令。节点存在不等于有声音，接口候选存在不等于身份已验证。

峰值来自每轮结束后保存的 `result.json` 和 `renderer.log`，**不是实时电平，也不随当前编辑配置改变**。采集输入峰值来自渲染器日志的 `input peak`；`queue.source_peak` 是 DSP 输出，不能用作原始输入电平。共享日志中的两路汇总没有稳定完成顺序，不给它们猜测握把/扳机归属。数据缺失显示“未知”，刷新失败会提示旧数据可能过期。

诊断区分：完整 PCM 汇总为零、输入非零但 DSP 为零、混合门控静音、浮点非零但量化为中性、写入非中性报告，以及运行/清理异常。压力门控和 HID 写耗时另行提示。非中性报告不证明主观震感，RAM 一致也不证明机械停止。

最近记录列表默认最多 12 条，扫描最近 64 个运行目录，单份结果上限 8 MiB、日志仅取末尾 128 KiB；未完成或损坏记录会提示，不据目录存在推断进程仍存活。它不是单一监督会话记录，不能累加成连续在线时长，也不能据此宣布长时稳定性通过。

纯离线查看（仅读已有文件，不查询 PipeWire、sysfs 或手柄）：

```sh
python3 tools/run_diagnostics.py --limit 12
```

原始静音记录 `live-grip-20261206T164639.709792Z` 可复现为“采集到的音频为零”。随后用户自行运行的新记录已有非零输入与非中性报告，早先静音不是当前持续状态的证明。本轮没有发起任何采集或马达测试；只做已有记录分析、只读元数据查询和浏览器验证。证据 `evidence/audio-diagnostics-20261207/` 包含原始静音记录派生摘要、诊断快照、CTest 20/20 和浏览器验收。下一步仍是有会话归属的长时记录、周期停顿及停止/重连验收，未扩大单次 30 秒或样本 0.06 限制。

## 2026-12-07 接手核对（本轮仅离线）

历史本机实测、主观反馈与原始结果保留在下方和 `evidence/user-observations.json`，不把本轮测试算成新增硬件验收。已重新构建，CTest **18/18** 离线任务通过，报告：`evidence/offline-voice-20261207-tests.xml`。本轮没有音频采集、手柄查询或马达输出。

默认候选 profile 现在指向 **2026-12-07 重新采集的接收器基线** `evidence/readonly-20261207T044143.683945Z/snapshot.json`（`connection_mode=1`、接收器固件字 1289；与 12-06 相比 uid/固件不变，但 `status[1]` 与 RAM5 已变化，旧基线会导致启动校验拒绝）。实际使用的 `profiles/user/custom-audio123.json` 已修复到新基线并通过只读预检；`profiles/user/custom-audio.json` 仍指向旧基线，使用前需重新保存/刷新。下方有线身份是早期历史记录。Windows 分区检查为 **rw 挂载**；本轮仅读取资源/设备只读快照，未改挂载或原始文件。

VAD 可选输入现增加 EOF/读取失败立即解除衰减、250 ms 无有效更新解除衰减；拒绝陈旧/倒序时间戳和明显未来时间戳，接收旧格式事件时仍使用接收时间。解除衰减恢复 gain=1，仍经过原有 0.06 样本上限。检测器只接受明确存在的播放流，启动前复核身份，给 `pw-cat` 设置禁止 fallback/reconnect 属性。以上由离线测试覆盖，**尚未实测修改后的采集和硬件路径**；时间戳是进程单调时钟，不代表音频图时钟。

`profiles/generic-audio-trigger-candidate.json` 是手动选择的**通用候选**：沿用 gain 0.3、扳机 0.5333、双侧上限 0.06、auto 路由与压力联动，开启占空比保护，关闭 VAD/Fusion。未改原 profile 或默认入口，未作跨游戏、长时或新配置手感验收。只检查参数（不采集）：

```sh
python3 tools/start_moonlight.py --profile profiles/generic-audio-trigger-candidate.json --print-command
```

离线 VAD 评估不连接 PipeWire/HID；支持现有 PCM16 单/双声道 WAV，默认只分析前 30 秒。保存输入哈希及派生分数/增益，不复制原始音频。`--label` 是人工标注，不是算法真值；立体声采用算术单声道混合，反相声道可能抵消。

```sh
python3 tools/evaluate_voice_gate.py --synthetic-suite
python3 tools/evaluate_voice_gate.py /absolute/path/to/existing.wav --label speech --timeline
```

18 项合成输入已完成离线评估：1500 Hz 峰值 0.1 时分数最大约 0.111，不衰减；峰值 0.9 时分数约 0.473，97.5% 分析窗被衰减。说明当前启发式分数依赖音量且纯音也可能触发，不能称为已校准的人声概率。未据此调整阈值。证据：`evidence/voice-offline-eval-20261206T161844.826985Z/result.json`；原有 6 秒合成 WAV 的离线重评见 `evidence/voice-offline-eval-20261206T161845.359379Z/result.json`。真实对白、音乐、动作场景及主观人声抑制仍待验证。

## 2026-12-07 占空比保护修复与动态统计（本轮仅离线）

本轮未打开手柄、未采集音频、未驱动马达；当前 `/dev/hidraw*` 只枚举到微软 Surface 主机节点（无 `37d7:2502` 飞智设备）。

- 修复 `tools/duty_guard.py` 零交叉缺陷：把逐样本阈值换成**峰值保持包络**（瞬时起、0.5 s 指数释放）再与同一上限相对阈值比较。离线探针（`tools/probe_duty_guard.py --out evidence/upstream-absorption-20261207/probe-fixed.json`）确认恒定 0.06 在 10.0 s 触发、80 Hz 满幅正弦在 10.003 s 触发、20 Hz 满幅在 10.009 s 触发；80 Hz/20 Hz 峰值 0.03 与 1s 开/2s 关间歇均不触发。判定仍是离线合成输入，释放/冷却常数需按真实热/机械行为复核，不称热保护已验证。
- 新增 `tools/dynamics.py` 并接入 `tools/live_grip.py`：每次运行写入 `result.dynamics`（握把/扳机逐列的浮点峰值/RMS/波峰因数、编码样本数、量化归零数/占比、使用级数、最小/最大 delta），并在 `result.queue.clip_ratio` / `result.trigger_queue.clip_ratio` 记录削波前增益样本的削波比例。目的：0.06 上限仅约 16 个编码级，避免用“峰值到上限”或提高发送频率来替代细腻度。
- 测试：`tests/test_duty_guard.py` 扩至 9 项（含满幅正弦/低幅/低频/间歇），新增 `tests/test_dynamics.py` 6 项并注册 `dynamics_simulated`；完整 CTest **24/24**，证据 `evidence/duty-guard-and-dynamics-20261207/ctest.xml`。
- 证据与结论更新：`evidence/upstream-absorption-20261207/assessment.json` 标记该缺陷 `fixed`；`evidence/progress-summary.json` 新增 `dynamics_stats` 并更新 `duty_guard` 与 `remaining`。

以上均未做真实音频/硬件验收；动态统计尚未在真实采集上评估纹理细腻度，占空比保护也未做长时或热行为确认。

## 2026-12-09 PCM 直连统计补齐与只读接手检查

本轮继续交接中的离线任务，没有启动 Moonlight、消费者、服务或硬件输出。

- 原有 `DutyGuard` 峰值保持包络保护和 80/20 Hz 合成探针均通过回归；确认恒定/满幅正弦约 10 秒触发、低幅和 1 秒开/2 秒关的间歇输入不触发。释放与冷却常数仍未依据真实热/机械表现确认。
- 补齐 PCM 直连路径的运行统计：`result.dynamics` 纳入 PCM 握把与扳机的量化样本、量化归零、等级和峰值/RMS/波峰因数，并增加当前 cap 的 `at_cap` 计数；`result.pcm_mapping` 记录映射 FIR 过 cap 比例及软整形样本数；`result.pcm_consumer` 记录接受/拒绝包、输入帧与凭证 PID 不匹配。PCM 消费者关闭、flush 后保存最终计数。`run_diagnostics.py` 可查看这些字段。
- `controller_selection.choose_identity()` 对同一 hidraw 路径被重复探测的观察项 fail-closed；不同 hidraw 接口若归属同一物理 USB 设备仍只计为一把手柄。
- 定向 Python 64 项、核心 CTest 6/6、Python 编译及 `node --check ui/app.js` 通过。全量 CTest 44 项中 37 项通过；其余 7 项因沙箱套接字/credential 权限被拒而失败或中断，其中设置服务复用夹具也因此未收到启动行。记录见 `evidence/direct-pcm-offline-20261209/summary.json` 与 `ctest.log`。
- 历史只读环境核对（2026-12-09）曾发现客户端 SHA `a90ca476…` 与旧 PCM 诊断清单 `d50f060e…` 不同。2026-12-10 已基于当前ELF中的诊断/录制能力建立组合清单 `evidence/moonlight-pcm-recording-diagnostics-20261210/build.json`，诊断与5秒录制计划的只读预检通过；客户端仍未启动。真机 PCM 接收、网页操作和消费者生命周期仍未验证。

证据：`evidence/direct-pcm-offline-20261209/`。动态样本在新 PCM 写入字段下尚无真实 PCM 运行数据。

## 2026-12-07 性能与 IO（基于已存实机日志，离线改动）

数据来自既有 30×30s UI 会话 `supervisor-20261207T011933…`（generic candidate、`--run --rumble-off`），本轮未新增采集/马达输出：

- `max_host_lateness_ms` 最大 8.6、均值 1.8（`scheduler_late` 阈值 24）；`hid_write` 均值 1.39 ms，但**单次最大 7.2 ms**、每轮最大均值 3.9 ms，而输出周期 8 ms——尾延迟是最明确的隔离候选，均值并非问题。
- 输出侧：非中性报告均值 2302/3750；握把量化归零均值 55.8%（22%–100%）；削波比例均值 6.35%（最大 11.7%）。

本轮改动（离线、低风险）：
- `tools/live_grip.py` 新增 `result.write_latency`：`emit()` 墙钟（`mean_us/max_us`、`over_4ms`、`over_6ms`）与按帧 `late_frames_gt_4ms`、`late_after_write_ge_6ms`，用于判断慢写是否导致下一帧迟到（相关，非因果证明）。
- 同一文件在监督器模式下不再把完整 result dict 打到 stdout（`result.json` 仍是权威），减少长会话日志量。
- 新增 `tools/log_rotate.py`（默认 256 KiB × 2 备份）并把 UI 监督器 stdout 经 pipe + 读线程写入轮转器；子进程 stdio 契约不变，UI 日志尾仍读当前文件。`tools/runtime_manager.py` 接入。
- 测试：新增 `tests/test_log_rotate.py`（5 项）、`test_runtime_manager.py` 轮转集成用例、`test_live_grip.py` 写延迟遥测用例；完整 CTest **25/25**，证据 `evidence/perf-io-20261207/{summary.json,ctest.xml}`。

边界：轮转只覆盖 `supervisor.log`；per-cycle 证据目录与 `events.jsonl` 保留策略、CPU/RSS 采样仍未做；无新硬件/长时/热验收。是否把 HID 写搬到独立线程（优先）或进程，待用 `write_latency` 数据决定，不预先改结构。

## 2026-12-07 资源采样与证据保留（离线）

每轮 `result.json` 约 832 KiB（其中 `trace` 约 3856 条写入记录），按 30 s 轮次约 100 MiB/小时；当时 `evidence/` 已 161 MiB。因此补两项（本轮无采集/输出）：

- **每轮资源采样**：`live_supervisor` 记录子进程子树 CPU（`RUSAGE_CHILDREN` 差分）与子进程+直接子进程的采样 `VmHWM`，写入 `summary.json` 的 `child_cpu_s_sum`、`max_child_rss_kb`、`last_child_cpu_s`、`last_child_rss_kb`，并附在 `cycle_finished` 事件。用于判断双 renderer（握把+扳机）成本和长时增长。
- **证据/事件保留**：`events.jsonl` 达 4 MiB 时轮转为 `events.jsonl.1`（保留 1 份备份）；新增 `--keep-cycles N`，对超过最近 N 轮的旧轮次**去掉 `result.json` 的 per-write `trace`（保留全部指标，标记 `trace_stripped`）并删除 `renderer.log`**。默认 `0` 表示保留全部原始证据；UI 固定命令未启用该项。
- 测试：`test_supervisor_session.py` 增加资源采集、资源汇总、events 轮转、`prune_cycles` 用例；完整 CTest **25/25**，证据 `evidence/resource-retention-20261207/{summary.json,ctest.xml}`。

边界：RSS 是采样峰值（子进程+直接子进程），非精确瞬时总量；CPU 是已回收子树差分。保留策略是显式 opt-in，未接入 UI；真实长时会话的采样/轮转效果仍待验证。

## 2026-12-07 写延迟与线程隔离 A/B（线程方案已否决）

此后又有一轮真实实机会话 `supervisor-20261207T020933…`（87×30 s，generic candidate、`--run --rumble-off`），`write_latency` 首次有真实数据：

- 单次 HID 写均值约 1.4 ms，但**单次尾延迟达 29.9 ms**（cycle 43）；下一帧调度迟到最大 **23.68 ms**（`scheduler_late` 阈值 24 ms）；`over_6ms` 共 29 次、`late_after_write_ge_6ms` 共 4 次（2 轮）。这证明“均值安全”不成立，慢写尾会逼近中止阈值。
- 该会话最终以 `cycle_failed` 结束，原因是 RAM chunk 状态/ID/槽位/长度/索引不匹配（设备侧），**不是** `scheduler_late`；不要把它算作写延迟导致的失败。
- 证据：`evidence/write-latency-20261207/summary.json`（含最差 5 轮明细）。

诊断与 A/B：
- `tools/run_diagnostics.py` 现在在每条记录中展示 `write_latency`（mean/max/over_4ms/over_6ms/late_after_write_ge_6ms）、`dynamics`（量化归零比、级数、crest）、`clip_ratio`，并在慢写/迟到时给出提示；`resource_totals` 汇总最近监督会话的 `child_cpu_s_sum`/`max_child_rss_kb`。纯读已保存文件，不采集/不开 HID。
- 用户明确确认 Moonlight 原生震动关闭后做了两轮各 30 s、cap 0.06 的有界 A/B。同步轮 `3750` 次物理写、非中性报告 `2151`，写均值 `1.975 ms`、最大 `9.398 ms`、`over_6ms=3`，主循环最大迟到 `3.383 ms`、`late_after_write_ge_6ms=0`；`ram_unchanged=true`、清理无错。
- 线程隔离轮失败：`HidWriter` 实际写入 `0`，首个跨线程发送报 `another thread is using /dev/hidraw2`。根因是主会话线程在 setup/stream/cleanup 全程持有 `ctrl.claim()`，另一线程无法获取同一个 controller 锁。该轮的 `reports_sent/nonzero` 只是生成计数，**不能解释为物理输出**；中性 setup 与 cleanup 仍在主线程完成，`ram_unchanged=true`、清理无错。
- 结论：简单写线程与当前所有权模型不兼容。运行时已移除线程分支，监督器/启动器不再暴露或传递该选项；旧直连 `live_grip --isolate-writes` 在打开设备前快速拒绝。`tools/hid_writer.py` 仅保留为失败原型和离线测试证据。若以后继续隔离，须做“独立进程拥有 controller/claim”或更大的 claim 所有权重构。
- 完整 CTest **26/26**，证据 `evidence/hid-isolation-ab-20261207/{summary.json,ctest.xml}`。

边界：29.9 ms 尾延迟的根因（USB/内核/GC）仍未定位；本次同步轮未重现与迟到关联的严重尾延迟，不能据一轮否定 87 轮证据。当前继续使用同步写。

## 2026-12-07 运行后 RAM 校验重试（离线）

既有 87 轮实机会话的最后一轮（cycle 87）在完整跑完 30 s、清理无错（`cleanup_errors=[]`、`stop_reason=duration_limit`）后，运行后的 `protocol.read_ram()` 因 `RAM chunk status, ID, slot, length or index mismatch` 抛错，导致整个会话被判 `cycle_failed`。

原因：运行后校验对每个 RAM 块只读一次，任一畸形 chunk 应答即向上抛出，被监督器当作身份/RAM 变更停止。改为 `tools/grip_probe.read_ram_after()`：对结构性读取错误（`ProtocolError`/`OSError`/`ValueError`）做有界重试（默认 4 次、间隔 1 s）；**持久错误仍抛出、内容变化仍得 `ram_unchanged=False`**，不放宽真实状态变更。运行前 `read_ram_verified` 原有的内容差异重试保持不变。

测试：`test_probe_safety.py` 新增结构错误重试与持久失败用例；完整 CTest **26/26**，证据 `evidence/ram-verify-retry-20261207/{summary.json,ctest.xml}`。边界：只容忍约 4 s 的瞬时读取故障；chunk 故障根因（USB/设备/初始化）未定位，尚未在授权会话上复验是否会减少误中止。

## 2026-12-07 握把震动开关（离线）

- 新增 profile 字段 `grip_output`（布尔，默认 `true`）；关闭时 `tools/start_moonlight.py` 给 `live_grip` 加 `--no-grip`，非布尔值直接拒绝。
- 机制：`0x57` 准入要求两个握把使能位，所以“关闭”不是关列，而是把左/右握把样本置为 `0.0`（编码 128）静音；扳机路径不受影响。**握把 DSP 仍运行**（CPU 不省），这点已写进提示。
- UI：GRIP 卡片加了开关 `#grip_output`；`settings_ui` 的 `EDITABLE/BOOLEAN_FIELDS` 已包含该字段；旧配置缺该字段时按“开”显示与运行。
- 测试：`build_command` 开关映射、非布尔拒绝、`deliver(grip_enabled=False)` 握把列全中性、设置往返；完整 CTest **26/26**，证据 `evidence/grip-toggle-20261207/{summary.json,ctest.xml}`。
- 浏览器端（无头 Playwright，本机回环，不采集/不开 HID、未保存）：关闭开关会禁用预设/增益、标记未保存、预览出现 `"grip_output": false`，扳机不受影响；`/api/validate` 在关闭状态通过。顺带修复 `ui/index.html` 的 `slug` pattern 在新版浏览器 `v` 正则下报错的问题（`-` 改为 `\-`）。证据 `evidence/grip-toggle-browser-20261207/`。
- 边界：未实机确认“关闭即静音”的主观手感；关闭只静音不停止握把 DSP。

## 2026-12-07 停止后重新启动按钮修复

前端曾在启动成功和 active 状态轮询时清空原生震动关闭确认，导致停止完成后“持续游玩”仍禁用。现保留同一页面中用户已勾选的确认；运行和清理期间仍禁止再次启动，刷新页面仍默认未确认。刷新设置页即可加载修复，无需重启服务。

后端新增停止清理后再次启动的普通子进程回归，RuntimeManager 9 项、完整 CTest 26/26 通过。真实临时服务关闭且全部 API 拦截后的浏览器模拟连续两次启停通过。首次模拟路径拦截错误曾误启动真实输出，已停止本服务会话，三轮记录均 RAM 一致且清理无错；测试失误及处置见 `evidence/ui-restart-20261207/summary.json`，不算授权硬件验收。

## 实验性原生叠加（默认关闭）

**当前状态：已禁用。** 用户实机启用后无法操作。代理在未确认 Moonlight/游戏可使用虚拟手柄前就独占实体 evdev，切断了原有输入路径。故障会话已通过 SIGTERM 正常退出，代理/虚拟节点已销毁、租约释放，五轮记录 RAM 一致且清理无错；主观恢复仍需用户确认。当前 `custom-audio123.json` 已仅将模式恢复为 `off`，UI 与所有运行入口都拒绝叠加，防止再次独占。下面为原型设计历史，不能当作可用操作步骤。未来须先做不抓取实体输入的虚拟识别/映射验证，再考虑安全切换。证据 `evidence/native-overlay-input-failure-20261207/summary.json`。

Web 新增“原生叠加”和原生分量增益：`native_rumble_mode=off|overlay`、`native_rumble_gain=0..1`（默认 0.5）。叠加把游戏 FF_RUMBLE 强/弱幅度转换为 65/150 Hz 握把载波，与音频相加后共同限幅到 0.06；仅握把，扳机仍由音频驱动。这不是官方 Fusion，也不还原原始马达波形。

显式启动后，监督器先校验当前基线，再由 `tools/native_proxy.py` 创建 **Flydigi XHaptics Native Overlay** 虚拟手柄，临时独占实体 evdev 输入并转发按键/摇杆；游戏对虚拟手柄的原生震动经私有 socket 发给当前 `live_grip`。原生代理不打开实体 hidraw，也不向实体 evdev 写入 FF。虚拟设备跨 30 秒轮次保留，停止/错误后释放独占并销毁；反馈 EOF 或 250 ms 心跳失联停止本轮、回到清理路径，不重放旧缓冲。

使用方法：

1. 停止当前输出，在原终端退出旧设置服务，再 `bash settings.sh` 使用新链接。
2. 打开握把输出，选择“音频 + 原生 FF_RUMBLE 叠加”，调整原生增益并保存自定义配置。
3. 关闭实体手柄的原生直连震动，勾选实体直连关闭及虚拟反馈路由/输入独占两项确认，再显式启动。
4. 在游戏/Moonlight 中选择 **Flydigi XHaptics Native Overlay**，只对它启用原生震动；可能需重新映射或重启游戏。游戏不支持该 Linux 虚拟手柄时，原生分量不会产生。
5. 停止后虚拟手柄销毁、实体输入恢复。evdev grab 不屏蔽 hidraw/SDL 直接写，其他实体直连反馈仍须关闭，不承诺独占全部软件。

需要 `python-evdev`、`/dev/uinput` 及实体 input 权限，不自动修改权限。CLI 还需 `--native-rumble-virtual-only`（与 `--run --rumble-off` 一起）；启动器将叠加测试委托给监督器管理虚拟设备生命周期，`--print-command` 不创建设备。原配置保持默认 off，不改用户文件。

验证：13 项新增离线用例覆盖叠加/限幅、效果时长/重复/停止、失联、旧反馈拒绝、创建失败释放、SYN_DROPPED 清理和跨轮代理复用；额外确认与设置保存回归、封闭假服务 UI 保存/重载/门控通过，CTest **28/28**。本轮未创建真实虚拟设备、未抓取实体输入、未采集或驱动马达；真实游戏兼容、FF 接收和停止恢复待验收。证据 `evidence/native-overlay-20261207/`。

## 震感质量：可选柔和限幅

“震感质量 → 峰值处理”新增 `peak_shaping=soft`，默认仍为原有 `hard`，现有配置及增益不自动更改。它在握把/扳机 DSP 增益后、既有压力/VAD/持续输出衰减前处理峰值：当前拐点为运行 cap 的三分之二（cap 0.30 时为0.20）；低于拐点原样通过，超过后平滑压缩并趋近同一运行 cap。不加弱信号增益、不加噪声、不改量化/发包频率，也不创建输入代理。静音保持中性；原生叠加继续禁用。

依据：已存有声轮次中曾有握把 6.54%、扳机 25.49% 的缩放样本对触达上限。它们不是机械饱和时间；全中性轮次也含真实静音，不能直接用来证明纹理丢失。新增 `output_at_cap_ratio` 区分处理后饱和，原 `clip_ratio` 继续表示处理前样本对触达上限。

评估脚本默认从 `tools/safety_limits.py` 读取当前 cap（0.30），也可通过 `--cap 0.06` 复算历史值；整形和 `at_cap_ratio` 都使用同一显式 cap。当前 cap 下，峰值为 cap 两倍的80 Hz合成正弦平顶比例从64%降到0%，软限幅峰值约0.280、RMS也下降，不能把它当成纯粹增加细节。低于拐点的信号/静音与旧路径一致，软限幅样本不超过硬限幅幅度。实机手感可能更柔、更弱，尚未 A/B 验收。历史 cap0.06结果见 `evidence/haptic-quality-20261207/`；本次口径与长录音转换修复见 `evidence/offline-pcm-reader-20261209/`。

使用时先停止会话并重启设置服务，选择“柔和限幅”，保存配置后再自行显式启动；运行中不热更新。直接 CLI 可用 `live_grip --peak-shaping soft`；启动器/监督器读取 profile 的 `peak_shaping` 字段。需要撤销时选择“原有硬限幅”。

## 人声抑制加强档（需手动选择）

已存多轮 `voice_vad` 有上千次更新但 `engaged_windows=0`；旧评分乘以线性的绝对 RMS，小音量中频信号很难越过触发阈值。这不表示这些轮次一定有人声，也不能把“未触发”当作无人声。

新增 `voice_filter_profile=strong`：使用滚动 30 ms 分析与降低绝对音量依赖的评分；衰减曲线 start0.25/full0.5、最低增益0.03，连续确认2窗口、保持10窗口（默认步长10ms）。原 `balanced` 档和默认行为保留；旧配置不会自动改变。EOF/失更250ms仍解除衰减，新增最高分数和未过门限计数用于诊断。

使用：先停止输出并重启设置服务，打开“人声触觉衰减”，在“人声过滤强度”选择“加强档”，保存后再显式启动。若音乐/提示音/动作被压得太多，切回原有档或关闭。直接 live_grip 可用 `--voice-vad --voice-filter-profile strong`；启动器/监督器读取配置字段。

这是检测到疑似人声时整体压低握把和扳机，不是人声分离：对白和音效重叠时都会减弱。合成弱中频谐波的衰减窗口比例由0变成98%，但纯1500Hz音调也有相同误判，因此不能据此声称真实人声识别准确。未录音、未驱动马达，真实对白/音乐/动作及主观手感仍待验证。CTest30/30及封闭浏览器保存/重载通过，证据 `evidence/voice-strong-20261207/`。

## Web 设备状态与基线管理 / 人声适中档

设置页新增“设备状态与基线”。先停止输出并保存编辑，点击“只读检查当前设备”：比较所选配置基线与设备 UUID、型号/功能/固件/连接方式、活动槽位及配置校验值、RAM1/4/5/6 哈希和变化字节。电量单独显示，不作为身份差异。底层使用只读命令白名单，两次完整读取一致才生成检查结果，检查本身不修改所选配置。

确认当前设备配置变化符合预期后，勾选差异确认并点击“确认更新所选配置基线”。预览有效120秒，确认前重新读取设备，文件/设备又变则拒绝。更新仅适用于所选自定义配置；预置需先另存为自定义。身份、固件、连接或活动槽位改变不能通过此更新直接接受。保留旧快照、更新前配置及 adoption.json 审计；只替换 baseline 字段，不改增益/VAD/声音来源，不自动开始输出。运行/清理期间及其他本项目输出实例占用时拒绝检查或更新。文件版本检查不等于能锁住所有外部编辑器。

人声新增“适中档”：沿用加强档的30ms未校准检测评分，门限提高到0.45/0.8、最低保留25%、连续确认3窗、保持3窗（默认步长10ms）；加强档为0.25/0.5、最低3%、确认2/保持10窗。因此适中档触发更谨慎、抑制更浅且释放更快，但同样可能误判音乐/纯音、会压低同期音效，不是源分离。原有档和加强档未改，当前123已在任务开始前选回原有档，本次未代改。

需停止输出、退出旧设置服务，重新 `bash settings.sh` 使用新链接以加载新增基线接口。31/31离线回归通过，包含基线确认/版本/过期/设备变化/运行锁/审计和适中档测试；封闭假服务浏览器差异确认更新及适中档保存重载通过。没有实际读取设备、采集音频或驱动马达，新基线Web流程的硬件交互仍待验证。证据 `evidence/baseline-management-20261207/`。

## 当前结果（含历史记录）

2026-12-07基础握把实测：用户明确授权并确认原生直连震动关闭，身份/config/RAM预检匹配后，在同一输出租约下先左后右各512ms、80Hz、cap0.06，间隔2秒，每侧64报告。两侧清理无错、RAM一致、租约已释放；用户确认“左右正确，停止安静”。这只验收本次左右路由与正常停止，不代表原生PCM映射、扳机、输入兼容或长时已验收。证据 `evidence/grip-route-acceptance-20261207/summary.json`。

09:11 UTC 两次启动仍使用旧基线（配置校验值61127，设备当时31421）。09:10只读检查成功并允许确认，但没有adoption完成记录；检查本身不会更新。现运行面板展示精确归属本会话的轮次错误，对同一配置版本已知基线不匹配阻止重复启动，指向只读差异确认流程；更新版本或新检查显示一致后解除旧错误门控。RAM5此次从335变为496字节，不能不经核对直接采用。证据 `evidence/baseline-pending-restart-20261207/summary.json`。后端31/31及纯JS五项门控回归通过，未新增设备读取或输出。

09:00 UTC 最新启动在输出前拒绝：保存的配置校验值61127与当时读到31421不同，同时诊断误报了固件变化。已修复 protocol固件tuple 与 JSON list 直接比较导致的误报，并修复新基线管理对真实tuple格式的拒绝；测试现使用真实协议形状。真实配置变化仍拒绝，不自动刷新用户基线。重启设置服务后使用只读差异检查、核对再确认更新。此前08:39的 scheduler_late（35.393ms写尾、32.301ms迟到）是另一类故障，不与本次混淆。证据 `evidence/firmware-comparison-fix-20261207/`；31/31离线测试通过，无新增设备查询或输出。

2026-12-07 08:22 UTC 的“123”运行在输出前因设备状态变化被拒绝。UUID/固件/连接未变，但状态校验值30499→61127及RAM5/RAM6变化；两次只读快照确认新状态稳定。仅将 `profiles/user/custom-audio123.json` 的 baseline 更新到 `evidence/readonly-20261207T082411.743920Z/snapshot.json`，保留当前增益、柔和限幅与人声加强；只读配置/RAM及离线恢复帧规划通过，不放宽校验、不启动输出。刷新页面或重新选择123加载新revision后才可再启动。具体设置变化原因未知，不归因微动/VAD。证据 `evidence/profile-state-refresh-20261207/summary.json`；默认候选仍保留先前基线，不能据此认为它也匹配当前状态。

- EndeavourOS；内核 `7.3.6-arch1-1-surface`；GCC 16.2.1；CMake 4.5.1；PipeWire 1.6.12；WirePlumber 0.5.19。
- 早期有线阶段用户明确确认 USB 线直接连接；后续已切换接收器并记录独立基线。连接方式不能仅靠 USB 枚举推断。
- 宿主机 sysfs 中有 `37d7:2502`、名称 `Flydigi APEX 6`；`hidraw2` 是 `FFA0:0001`，输入 32 字节，hidraw 输出含零报告 ID 共 33 字节。节点编号可能变化。
- 同一 USB 父设备下有键盘/鼠标接口和 `Generic X-Box pad` 输入节点。15 秒只读输入检查捕获到 A/B、两个摇杆四轴完整范围、LT/RT 各自 0–255 及同时超过半程，无 SYN_DROPPED，未 grab。证据：`input-check-20261206T115228.418956Z`。这是物理 evdev 输入，不是游戏输入验收。
- 初始代理沙箱隐藏设备节点并阻止桌面套接字。随后权限已生效，可直接访问本机 HID、evdev、UHID、uinput 与 PipeWire。历史失败不再代表当前权限状态。
- 权限切换后本机真实 GetInfo 应答为 `5aa50101009900000000001a45010090860000011300000146000010639f007e`。型号 `0x99 / 153`、连接字节 0、能力 `0x9f`。用户确认线缆直连；协议解析 wired 与该确认一致。
- 官方当前网页把 153 映射为 `k6` 系列“绝区零 妄想天使 触觉反馈精英手柄”。此型号不在两个参考库当前 allowlist 中；未修改其允许列表。详见 `evidence/vendor-web/model-153-static-evidence.json`。
- 只读快照确认主固件字段 `0x9086`、其余组件字段 `0x0000/0x0113/0x0000/0x0146/0x0000/0x1063`，对应官方解析器的接收器、SI、扳机、屏幕、ADC、Sstar。保留原值，未给零值猜测版本。配置格式版本 `(25,110,10)`；RAM 1/4/5/6 分别为 82/20/335/64 字节，CRC32 及前后指纹检查通过。USB `bcdDevice=0001` 不能用作固件版本。
- 新增四项测试任务通过：身份交换、CLI JSON、六项原始安全用例、九项实时队列/输出/配置安全用例。参考仓库 Debug 构建成功；受限沙箱最初是 17/21，通过宿主访问重新运行后 **21/21 全部通过**，证据为 `asb-tests-desktop-access.xml`。这些是离线模拟测试。
- 左、右握把分别以 80 Hz、幅度 0.06、256 ms 测试，用户确认“先左后右都能感觉到，结束后安静”。正常路径中性帧、关闭路由及配置重放完成写入，四个 RAM 块未变。这里的 0.06 是样本归一化幅度，不是官方 UI 强度百分比。
- 6 秒 three-band-steps WAV 经均衡预设和灵敏自动增益渲染，整体缩放至峰值 0.06 后双握把播放。用户在重测中确认“能感觉到变化，结束后安静”。6010 帧补齐至 6016 帧、发送 752 包，配置与 RAM 未变。证据：`grip-probe-20261206T114631.778310Z`。首次 WAV 播放请求重测，未列为触感通过。
- 实机 SIGTERM 中断：原计划 5.12 秒，播放约 0.2 秒后发送信号，实际发送 26 包，清理后 RAM 未变，用户确认无残留。约 1.47 ms 退出循环、55.66 ms 完成中性/关闭写入均是主机时间戳，不是 USB 或机械停止延迟。证据：`signal-stop-20261206T114740.492914Z`。
- 实机拔线：发送 267 包后内核写入超时，断连后清理写入失败，进程退出。用户确认断开和重连后均安静、无旧震动重放；重连只读复核 UUID、配置指纹及四个 RAM 块全部一致。证据：`disconnect-reconnect-check.json`。未实现自动恢复输出；不能把设备丢失后的清理失败写成清理成功。新代码增加失效句柄预检并停止无效清理重试，已用模拟回归测试覆盖，尚未重做拔线实测；首次内核写入阻塞仍可能发生。
- OpenFlydigi Go `test ./...`、`vet ./...` 通过，已构建原始 renderer。三个 6 秒 WAV 各在自动增益开/关下离线渲染，六份输出均为 6010 个双声道 motor frames，有限且限幅在 ±1。无自动增益的 stereo-alternation 全零输出，不能按“文件处理成功”推断会有震感。此实验没有播放声音或连接马达。
- 本机真实 PipeWire 静音测试流通过 10 秒 live/replay 逐字节对比，测试未跳过；拒绝 Audio/Source 序列号的检查明确返回 no playback stream。临时播放器/静音设备已移除，默认 sink/source 前后相同，无 HID 输出或麦克风采集。证据：`pipewire-selfcheck-20261206T115040.731020Z`。前一轮的输入源拒绝检查因 100 ms 时限过短而提前超时，结论不充分，保留原始记录。该轮用户尚未提供游戏，因此不将此测试流称为真实游戏流。
- 用户随后说明使用 Moonlight VRR，并启动远程《漫威蜘蛛侠 2》。本地 launcher 为 Nonary VRR 分支，播放流名称 Moonlight；游戏名来自用户标注，非远端进程自动识别。Moonlight 同时打开厂商 hidraw 接口，本轮由用户关闭其原生震动，避免与声感输出重复发送。未修改 VRR、串流视频或 Moonlight 配置。
- Moonlight→DSP 的首次只采集运行因 44 ms 调度延迟保护退出，无 HID 输出。把图元数据监测的 JSON 解析移到独立进程后，5 秒重测最大主机延迟约 0.15 ms，DSP 输出有效。
- 真实 Moonlight→DSP→双握把各运行 10 秒，输出增益分别为 0.1 和 0.3，峰值上限均为 0.06，每轮 1250 包。两轮本进程马达队列溢出/过期/欠载计数均为 0，最大主机调度延迟分别约 0.35/0.23 ms，配置与 RAM 未变。用户认为 0.1 偏弱，0.3 更清楚且可接受；两轮均确认输入正常、结束后安静。实测：`live-grip-20261206T120912.275431Z` 与 `live-grip-20261206T121034.411764Z`。测试场景音频不同，不能作受控的算法效果比较或端到端延迟测量。
- 当前实时统计将浮点非零块与量化后非中性包分开。早期两轮的 nonzero_reports 实际统计浮点块；原始写入 trace 的重新分析另存 `moonlight-live-derived-wire-stats.json`，不修改原记录。主机写入 trace 不等于 USB PCAP。
- 播放流自然结束检查使用独立静音 fixture，无 HID 输出：约 5 秒收到 renderer EOF，提前结束 10 秒采集、删除临时设备、默认音频设备未变。证据：`live-stream-end-20261206T120811.013502Z`。当前 Moonlight 捕获/DSP 的 SIGTERM 检查也通过，无 HID 输出；证据：`signal-stop-20261206T121452.374945Z`。这两项不能冒充“关掉实际 Moonlight 串流时马达退出”的联合实测。
- 新增原生震动回退混合（明确不是 Fusion）：`tools/native_rumble.py` 消费 `rumble-tap` 风格的 `virtual_rumble` JSONL；按参考桥的优先级，某侧音频有效时用音频，音频静默时用该侧 65/150 Hz 载波，幅度按 0/255 映射并限幅到 0.06。无事件、显式归零或超过 250 ms 未更新都会静默。7 项模拟测试覆盖分片行、单侧优先级、限幅、陈旧超时和畸形行。
- 对当前 Moonlight 流的仅采集联调（未开 HID）经 `--native-rumble-fd` 收到 7 条事件，产生 114 个回退报告，输出峰值 0.0151，队列欠载/过期均为 0，`stop_reason=duration_limit`；证据：`live-grip-20261206T125347.671372Z`。该轮 DSP 源峰值为 0，只证明混合管线与限幅，不证明真实游戏原生震动抓取；要抓真实 `FF_RUMBLE` 仍需让虚拟手柄成为游戏面对的单一设备并转发物理输入。
- 协议对照（只读）：参考 ApexSenseBridge 的 `0x57` 控制字节为 `0x80|右握把(0x10)|左握把(0x08)|扳机(0x04)|route`，`route` 为 Left=0 / Right=1 / Both=2 / Mute=3，24 字节样本是 8×(t,l,r) 的 `i8+128`。本项目 `live_report_allowed` 已改成同一结构校验：扳机列只在启用且 `route∈{0,1,2}` 时放行，仍限幅 0.06；8 项模拟测试全过。
- 扳机线级路径（P1，仅采集验证）：厂商提取目录有独立 `trigger_dsp/{punch,sensitive,vehicle}`，schema 与握把预设一致。1 秒 2 kHz 测试音离线渲染：握把 71 个非零帧/峰值 0.3318，扳机 punch 41/0.2714、vehicle 82/0.2309。新增 `--trigger-preset/--trigger-gain/--trigger-mode` 与 `tools/trigger_route.py`；同一串流上双渲染器（握把+扳机）仅采集联调通过，扳机路由 both 34 / mute 216、扳机峰值 0.06、两路运行期 `dropped=0`；证据：`live-trigger-20261206T135817.975390Z`。默认 `trigger_output=false`；硬件扳机手感、`both` 与 `stereo` 路由、Composer 扳机整形仍未验收。
- 修正扳机帧双重包装：`trigger_route.encode` 现在返回裸 32 字节 `0x57`，由传输层 `ReportLayout.wrap` 加报告 ID；此前返回 33 字节导致首帧 `GPA6 needs a 32–64 byte output report`，未发出任何马达帧。补回归测试后，实机 `--run` 10 秒成功发出 1250 个 `0x57` 帧，RAM 未变、无清理错误、`stop_reason=duration_limit`；但该轮 Moonlight 源峰值为 0，扳机路由全部 `mute`，只证明线级路径，不证明扳机手感。证据：`live-grip-20261206T140733.082495Z`。
- 有声 Moonlight 握把联调（扳机路由当时未使能）：10 秒共 1250 个 `0x57` 帧，握把峰值 0.06，`ram_unchanged=true`、无清理错误；扳机列虽有数据，但固件扳机路由关闭，**不能作为扳机感受证据**。扳机队列当时出现 3 次欠载、16 帧过期。证据：`live-grip-20261206T141323.704679Z`。
- 新增 HID 写入耗时遥测（每帧记录 `write_duration_us`，汇总 `hid_write`），并把扳机预填充从 24 提高到 32 帧。10 秒有声联调：1254 次写入、均值 1.66 ms、最大 3.96 ms、0 失败；握把与扳机队列 0 丢弃/0 过期/0 欠载。该轮同样未使能固件扳机路由，仅证明握把与写入遥测。证据：`live-grip-20261206T141652.658930Z`。
- 独立扳机探针 `tools/trigger_probe.py` 早期运行（14:19 前）也未使能固件扳机路由：38 帧、RAM 未变、无清理错误，但扳机列被固件忽略，因此这些记录不能作为扳机感受证据（`trigger-probe-20261206T141107/141108/141109/141140/141141/141143`）。
- 扳机无感根因与修正：`planned_frames` 的 `0x53` 使能帧固定为 `010200`（关闭扳机路由），而参考桥为 `0102030040`。已增加 `triggers=True`，`trigger_probe` 与带 `--trigger-preset` 的 `live_grip` 均启用。修正后 trace 先发 `5aa553070102030040`，再发握把使能。130 Hz `both` 探针 38 帧、RAM 未变、无清理错误；证据：`trigger-probe-20261206T141913.308550Z`。修正后 10 秒有声联调 1250 帧、扳机 `both=41` / `mute=1209`、峰值 0.06、RAM 未变、无清理错误、HID 写均值 0.91 ms/最大 6.15 ms；证据：`live-grip-20261206T141920.379670Z`。扳机主观震感仍需用户确认；未收到观察前不记为通过。
- 经用户明确授权，扳机探针新增 `--allow-high`（仅探针、仅扳机列，上限 0.2；握把仍 0.06；单次 ≤0.3 s）。实机 130 Hz `both` 依次 0.1/0.15/0.2，各 38 帧，`ram_unchanged=true`、无清理错误、最大主机延迟约 0.19/0.18/0.30 ms；证据：`trigger-probe-20261206T142332.324332Z`、`...142333.408244Z`、`...142334.490056Z`。这些是扳机静止时的记录，不作为感受验收。
- **扳机已通过主观验收**：15 秒实时 `0x57` 扳机路径（`trigger_gain 0.5333`、上限 **0.06**）在持续扣动 L2/R2 时有明确扳机震动；扳机静止时固件按行程门控静音。mode-4 双侧 10 秒保持（`00 ff 0a 00`）也确认扳机执行器工作，用户报告“扣了，有感觉”。证据：`live-grip-20261206T143324.589648Z`、`trigger-mode4-hold-20261206T143252.757830Z`。此前所有“扳机无感”的记录均为静止或短脉冲条件，不构成否定结论。正常 profile 仍保持扳机上限 0.06；`--allow-high` 仅用于诊断。
- 压力联动已接入：触发 profile 默认 `pressure_linked`，按真实 LT/RT 行程 10% 起、20% 满，握把在有扳机输入时压低 20%；两侧都未扣动时扳机列在软件侧静音。10 秒实机：`/dev/input/event23` 事件 17、未 grab/未写入，静止静音 505 帧、扣动压低 745 帧、扳机 `both=173`、峰值 0.06、RAM 未变、无清理错误；证据：`live-grip-20261206T144136.142887Z`。
- 预设矩阵（离线，无 HID）：5 个握把预设（`balanced/full-texture/rounded/sensitive/sharp`）与 3 个扳机预设（`punch/sensitive/vehicle`）都可渲染；`full-texture` 最密最强（非零 3580、mean 0.098），`rounded` 最弱（2010/0.032）；`v1-x-grip-textured-pulse-v2` 与 `v2-x-grip-wide-dynamic-v1.07` 被渲染器以 `invalid HPSS analysis band` 拒绝（不同 band schema）。自动增益只在实时 `-stream` 生效，离线矩阵不含。证据：`preset-matrix-20261206T150002.267438Z`。
- 自动增益三档对比（合成夹具、实时渲染、无 HID）：`default` 与 `responsive` 相近（max 13 dB、非零约 4000、mean 0.067/0.073），`stable` 明显更克制（max 9.9 dB、非零 2522、mean 0.048）；三档 `final` 都回落到 -5 dB（尾部静音段）。证据：`auto-gain-20261206T150556.231858Z`。
- Composer 扳机整形评估：`composer/default.json`（8 dB drive / 0.5 knee / 0.8 ceiling / RMS 1.25）在本项目 0.06 上限下只有 8 dB drive 生效，等价于把 `--trigger-gain` 提高约 1.9×；knee/ceiling/RMS 均落在上限之上不激活。故不单独实现，避免改动已验证手感。
- 右 `auto` 路由已实机验证：仅扣右扳机时 `trigger_routes right=846 / mute=404`，压力 `right_gain 1.0`、握把压低 1173 帧，RAM 未变、无清理错误；证据 `live-grip-20261206T151210.270512Z`。
- 连续监督器拔插热重连已实机验证：`SUPERVISOR_WAIT device lost` → `DEVICE_REATTACHED settling` → 下一周期完整跑完 15 秒且 `ram_unchanged=true`、无清理错误，Ctrl+C 正常停止、`SUPERVISOR_EXIT ok`。期间瞬时 `RAM differs from baseline`（固件/厂商程序回写期）已由 `--settle 3.0` + `read_ram_verified`（6 次 × 2 s 有界重试）吸收，持久变化仍拒绝。证据：`live-grip-20261206T152015.715085Z`。

## Moonlight VRR 实验入口

先保持 Moonlight 的原生手柄震动关闭，以免原生输出与本程序声感输出竞争。启动串流、有声音后，在桌面终端运行：

```sh
bash ~/flydigi-live.sh --run --rumble-off
```

握把+扳机线级实验（扳机需扣动 L2/R2）：

```sh
bash ~/flydigi-live.sh --profile profiles/generic-audio-trigger-candidate.json --run --rumble-off
```

连续/监督模式（每周期重解析串流、重校验控制器并安全清理；Ctrl+C 停止，串流重启自动换新 serial，设备丢失等待重连）：

```sh
python3 /home/dxy/项目/flydigi-xhaptics/tools/live_supervisor.py \
  --profile profiles/generic-audio-trigger-candidate.json --seconds 30 --run --rumble-off
```

可用 `--grip-preset/--trigger-preset/--auto-gain` 临时覆盖 profile（启动器与监督器都支持），无需改 JSON。握把输出由 profile 的 `grip_output`（默认开）控制，对应 `live_grip --no-grip`：关闭时握把列仍使能但发送中性样本（DSP 仍运行）。厂商提取的预设：握把 7 个（`hpss-balanced/full-texture/rounded/sensitive/sharp` 可用，`v1-x-grip-textured-pulse-v2`/`v2-x-grip-wide-dynamic-v1.07` 因不同 HPSS band schema 被渲染器拒绝）、扳机 3 个（`hpss-punch/sensitive/vehicle`）、自动增益 3 档（`default/responsive/stable`，仅实时生效）、另有 `composer`（未单独接入）、`fusion_dsp`（未实现）、`voice_vad`（有原型，未完成真实人声验收）。

默认最多 10 秒，Ctrl+C 可请求停止并等待清理；可用 `--seconds 30` 延长，但当前硬限制是 1–30 秒，尚不是长期后台服务。省略 `--run` 时只做采集/DSP，不打开 HID；`--print-command` 只显示已解析参数，连采集都不启动。Moonlight 震动关闭是用户明确确认的前置条件，`--rumble-off` 是该确认声明，程序不能用它独立验证客户端设置。

默认通用预置为 `profiles/generic-audio-trigger-candidate.json`：均衡握把预设、灵敏自动增益、握把增益 0.3、扳机 `hpss-punch` 增益 0.5333、`auto` 路由、LT/RT 压力联动和占空比保护；两路样本上限均为 0.06，VAD/Fusion 关闭。原两份漫威预置已归档移除，可在 UI 保存自己的配置。这里的增益不是官方 UI 百分比。程序每次启动解析唯一 Moonlight 播放流的当前 serial；同名多流时拒绝猜测，播放过程中不自动跳到新流。资源和原只读基线必须仍可访问；节点、身份或配置变化时拒绝输出。**基线区分有线/接收器连接**：UUID、RAM、配置指纹在两种连接下相同，但 `connection_mode` 与接收器固件字不同，故切换连接方式后需重新采集并更新 profile 的 `baseline`：`python3 tools/readonly_snapshot.py --device /dev/hidraw2`（读-only，不写设备）。

当前是声感路径，背景音乐和人声都可能驱动握把。纯净/全感仍需原生震动与音频 Fusion 接入。Linux 本地只看得到 Moonlight；远端游戏自动识别/自动切换配置需要主机端会话信息或后续显式选择，不能通过本地 Moonlight 进程名推断。当前配置是用户手动选择的实验配置。

`--native-rumble-fd N` 让实时路径额外消费一个 JSONL fd（例如 `rumble-tap --create --selftest` 的 stdout，或未来面向游戏的虚拟手柄接收器）。输出仍是音频优先：仅当某侧 DSP 样本为 0 时才用该侧原生震动的 65/150 Hz 载波，超时或归零即静默。它是单一输出的回退混合骨架，不是 Fusion，也不会让 Moonlight 原生震动与本程序同时驱动硬件。

`--trigger-preset PATH` 会为同一条播放流再开一条独立 DSP，把输出写入 `0x57` 的单条扳机列；`--trigger-mode auto`（参考桥做法：每帧选峰值较大的一侧，左右相同才发 Both；触发 profile 默认）、`both`（发两侧）或 `stereo`（按帧交替）。扳机幅度同样限幅 0.06，`--trigger-gain` 默认 0.5333。

`tools/live_grip.py` 的队列最多保留 64 个马达帧，24 帧预填充，8 ms 输出周期；超过 100 ms 的接收时间样本丢弃，欠载发送中性块，主机调度落后超过 24 ms 退出。结束时丢弃未发送余量，不在下次启动重放。接收时间不含 PipeWire 图时钟，不能确立音频到马达延迟、图层 xrun 或完全无损。后续断连/热重连及实际 Moonlight 断流证据见上方历史记录；较长时间稳定性和本轮改动后的硬件路径仍待复验。

## 构建与诊断

在本目录运行：

```sh
cmake -S . -B build/native -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build build/native --parallel 4
ctest --test-dir build/native --output-on-failure
```

先退出其他手柄桥接/触觉服务。在普通桌面终端中运行，无需 sudo：

```sh
python tools/diagnose.py --connection usb-cable --identify
```

结果保存在新的 `evidence/host-<UTC>/diagnostic.json`，含环境、节点权限、厂商 HID 描述符、PipeWire 播放流摘要和原始身份应答。省略 `--identify` 时完全不发送 HID 查询。多台设备时用 `--device /dev/hidrawN` 选择；它仍检查 VID/PID、usage 和报告长度。型号未知时照样保存应答，`reference_known_pro=false`，不会执行任何型号放行或马达操作。命令成功仅代表读到有效身份应答，不代表支持输出或已验收。

用户首次桌面结果没有 `identity_query` 字段，只证明完成环境采集。单独获取身份可运行 `build/native/apex6-inspect > evidence/identity-desktop.json`。新版本的 `identity_query_sent` 与 `motor_commands_sent` 仅描述本程序的操作，不能判断设备当前是否因其他来源在震动。早期代理调试日志含旧字段 `motor_output_enabled`，也不能作为设备状态证据。

工具不停止其他进程；hidraw `flock` 只防止同样遵守锁的程序并发访问，不能保证任意其他服务不占用设备。`/proc` 扫描的范围可能受沙箱限制。

## 原始证据与冲突

Windows 分区已只读挂载：

```text
/run/media/dxy/Win11ProW X64
```

原始成果位于该分区的 `Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1`。原始文件未修改。本次重新读取安装包验证大小和给定 SHA-256，并逐一重算 inventory 中 171 个文件的大小和哈希，全部匹配。原发布清单的核验记录为 170/170；本次不把 inventory 复核称为重跑厂商清单解析。

**报告中的总开关状态有冲突：五份运行快照及 mode-observations 都为 `enabled=true`，而报告/交接文字称 `false`。** 可确认的是文件中的持久化状态；这些文件不能证明马达是否实际输出，也不能证明何人何时打开总开关。基线与恢复配置仍完全一致。

握把四种模式的两个 enabled 位与交接说明一致；扳机独立切换、各分支 UI 强度映射、单游戏配置选择仍待补采。Fusion 包含与原生震动关联的音频处理，不能用简单原生震动乘增益替代。人声抑制是检测后的触觉衰减，不能称为人声分离。

复核工具 `tools/verify_stage1.py` 只读原文件，将结果写到指定新文件。证据目录中保存复核结果、原始证据哈希、测试 XML 和参考测试日志。

## 参考代码的边界

本地参考仓库固定为 ApexSenseBridge-Linux `05e3c279091aef44d7655f18fff61195ad7eee20`。从用户 Windows checkout 复制到 `reference/`，保留完整 Git 历史、许可证、归属；设置副本 `core.autocrlf=true` 后与该提交无内容差异。没有修改 Windows 原仓库。权限生效后通过 `git ls-remote` 核对，此次读取的远端 HEAD 也是该提交。

2026-12-06 通过网页读取了上游 main 文档：

- [ApexSenseBridge-Linux](https://github.com/RafaelDiasCampos/ApexSenseBridge-Linux)：仍明确区分 Apex 5 实测与 Apex 6 系列模拟覆盖；UHID 没有原生 DualSense PCM 音频端点。
- [OpenFlydigi xHaptics](https://github.com/mkaliaha/openflydigi/blob/main/docs/xhaptics-engine.md)：已有 Go DSP 与 PipeWire 流预览，并记录了另一台 Pro 的接收器输出实验、曾出现调度丢样、后续一次使用自动增益的游戏测试感知到震动。这些都是上游报告，不是本机实测；预览 CLI 本身只输出样本，Fusion 生成与完整集成仍有缺口。

权限生效后已克隆 OpenFlydigi，固定为 `585ddf88bcc19ed308b9cbb91f921e225b8828dc`，读取 AGENTS.md、状态、worktree 与提交历史。参考仓库无源码修改；只读快照工具导入它的 GPA6 读取解析器，短脉冲工具只使用受限的临时命令，保留上游型号 gate。网页静态证据取自官方 assets，经 curl 默认 TLS 校验下载，记录原文件 SHA-256；没有执行下载的网页脚本。

## 本机实验工具

`tools/readonly_snapshot.py` 的传输白名单只允许 01/04/07/A1 和 A3 的 QUERY/READ_RAM；即使上游调用其他方法也会拒绝。它不向未知型号放行写配置。

`tools/grip_probe.py --baseline PATH` 默认只打印计划。实际测试需 `--run`，且仅针对本次型号 153、固件 0x9086、能力 0x9f，复核同一 UUID、配置指纹及全部 RAM。只允许计划内的临时路由/波形/恢复包；无配置写入、保存、槽位切换或上游 gate 修改。默认左握把 256 ms；`--repeat 1..20` 用于有时限的停止测试。`--motor-file PATH --side both` 读取已渲染的双声道 1kHz f32le，至多 6500 帧，保留相对波形并把峰值缩小至不超过 0.06，拒绝全零、NaN、越界和格式错误输入。发送调度超过 24 ms 则中止，避免回放积压；该检测不能限制一次内核 write 自身的阻塞。

`tools/render_fixture.py WAV --preset JSON [--auto-gain JSON]` 生成可复核的样本、源文件/预设/输出哈希和统计，不打开手柄。`tools/check_signal_stop.py --baseline PATH` 在 STREAM_BEGIN 后对唯一输出子进程发送 SIGTERM 并保存证据。`tools/input_check.py --seconds 15` 只读取同 USB 父设备的物理手柄输入，不独占、不写入。`tools/pipewire_selfcheck.py WAV --preset JSON` 创建临时静音测试流，调用上游真实 PipeWire replay 测试后清理，未进行实时马达播放。

`tools/native_rumble.py` 是音频优先、原生震动静默回退的混合器，可脱离硬件做模拟测试。`src/FeedbackTapMain.cpp`（`rumble-tap --create [--selftest]`）创建临时虚拟 DualSense，在自检中把内核 `FF_RUMBLE` 解码成 `virtual_rumble` JSONL；它不打开物理手柄、不转发马达，也不代表真实游戏震动已验证。

`tools/trigger_route.py` 负责单条 `0x57` 扳机列的路由（`both` 取较大声道，`stereo` 按帧左右交替）和严格准入。`tools/check_live_trigger.py --grip-preset ... --trigger-preset ...` 用临时静音流做握把+扳机双 DSP 的仅采集联调，验证并发采集、预填充裁剪和清理，不打开 HID。

`tools/trigger_probe.py --baseline PATH [--side both|left|right] [--seconds 0.1..2] [--frequency 20..400] [--amplitude 0.01..0.06] [--allow-high] [--trigger-param 00|06]` 默认只打印计划；`--run` 才发送有界扳机载波，握把列固定中性，并复核同一 UUID、配置指纹与全部 RAM。`--allow-high` 仅在用户明确同意时把扳机上限临时放宽到 0.2，握把仍限 0.06。扳机执行器受**行程门控**：测试期间需扣动 L2/R2，静止无感是预期行为。它不依赖游戏音频，用于单独验收扳机路由与震感。

`tools/pressure_input.py` 只读、不 grab 地读取同一 USB 父设备下 evdev 的 LT/RT；`tools/pressure_mix.py` 实现厂商默认的 10% 起、20% 满、20% 握把压低。`live_grip --pressure-linked` 默认关闭，扳机 profile 已开启。

`tools/duty_guard.py` 是**从 DfoVibration 思路独立重写的马达占空比保护**（无 CC BY 代码复制）：任一握把的峰值保持包络（瞬时起、0.5 s 指数释放）持续 ≥85% 上限 10 s 就压到 60% 持续 5 s，阈值按上限相对化。`live_grip --duty-guard` 默认关闭，供长时间连续运行选用。此前的逐样本阈值会被交变波形的零交叉重置（12 秒恒定幅度触发、80 Hz 正弦不触发）；已改为峰值保持包络判据，离线探针确认恒定/80 Hz/20 Hz 满幅正弦均触发、低幅与 1s 开/2s 关的间歇输入不触发。这仍只是离线算法探针，不是热保护或实机验收，释放/冷却常数需按真实热行为复核，不能称为已等效移植上游保护。见 `evidence/upstream-absorption-20261207/{assessment.json,probe-fixed.json}` 与 `tools/probe_duty_guard.py`。

`tools/dynamics.py` 新增**量化与动态范围统计**（`live_grip` 每次运行写入 `result.dynamics` 与队列 `clip_ratio`）：0.06 上限经 `gpa6.quantize` 仅约 16 个编码级（delta −8..+7），单一输出峰值无法看出削波、量化归零或实际用到的级数。现逐列记录浮点峰值/RMS/波峰因数、编码样本数、量化归零数/占比、使用级数与最小/最大 delta；队列在增益后、削波前统计 `clipped/taken` 得到削波比例。均为离线插桩，尚未用于真实采集评估纹理细腻度。

`tools/voice_gate.py` 使用提取的厂商 `voice_vad` 参数进行线性插值和门控（`pVoice` 0.35→1.0、0.6→0.15，confirm 2 / hold 1 迟滞）。`tools/vad.py` 是启发式人声概率估计（原型，非训练 VAD），`tools/voice_detector.py` 用 `pw-cat --record` 抓同一条播放流并输出 `p_voice` JSONL。`live_grip --voice-vad`（或 `--voice-gate-fd N`）消费它并同步衰减握把+扳机；启动器/监督器也支持 `--voice-vad`。参数来自原始 JSON，但插值、窗口迟滞和官方运行时等价性尚未对照验证，不能称为厂商完整算法的精确复现。

`tools/live_supervisor.py --profile ... [--seconds 1..30] [--cycles N|0] [--keep-cycles N] [--run] [--rumble-off]` 把有界会话循环起来：每周期重解析唯一 Moonlight 串流并重校验控制器；串流消失时等待重试，设备暂时丢失时等待重连重试，身份/UUID/RAM 改变时停止；每周期仍完整清理。`--cycles 0`（默认）运行到 Ctrl+C。每轮记录子树 CPU 与采样 RSS；`--keep-cycles N`（默认 0=保留全部）对超过最近 N 轮的旧轮次去除 per-write `trace` 并删除 `renderer.log`，以限制长时磁盘增长。

`tools/render_preset_matrix.py` 离线比较全部握把/扳机预设的峰值/密度；`tools/check_auto_gain.py --grip-preset ... --seconds 5` 用合成静音流比较三档自动增益（无 HID，不改变默认设备）。

所有正常结束和信号结束走 finally 清理；已失效的句柄不重新打开，不将旧波形带到重连设备。RAM 未变和未等待 ACK 的写入成功不能证明固件实时模式完全恢复；SIGKILL、主机掉电等路径尚未验证。

它的准入依据是官方 SKU 家族映射、本机能力与 CRC 验证读取，并不是“所有 k6 均已支持”。首次执行因 Python tuple 与 JSON array 的类型比较误拒绝，没有发送马达包；已修正并补回归测试，保留失败记录。

## 下一步验收顺序

1. 按用户当前选择继续离线开发，不采集；之后另行安排真实对白、音乐、动作素材的标注和观察。先验证 VAD 是否误抑制，再考虑阈值/算法，不把合成测试视为真实人声验收。
2. 长时稳定性：多周期运行、周期停顿时隙、HID 写阻塞及必要的线程隔离；保持单会话 ≤30 秒，扩大上限前另行验证。
3. 完善手动通用参数层，评估候选配置跨场景表现。当前方向是不做自动按游戏切换，不从 Moonlight 进程名推断远端游戏。
4. 仅在需要真实游戏震动时，再实现单一拥有者的原生震动接入与 Fusion；当前保留音频路径。Composer 暂不单独接入，原生四模式、全局配置界面等也不应称为已完成。

## License

新增代码采用 GPL-3.0-or-later。链接/复用了 ApexSenseBridge-Linux，参见 `NOTICE.txt`、根目录 `LICENSE` 和参考仓库原有第三方声明。厂商二进制与模型仍留在原始证据位置，没有加入本项目源码。
