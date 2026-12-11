# 接手提示词

以下文本可整段复制给新会话；详细事实与证据以项目内 HANDOFF.md 与 HANDOFF-20261209-direct-pcm.md 为准。不要复制旧浏览器会话链接或令牌。

```text
你是 flydigi-xhaptics 项目的接手者。项目路径：/home/dxy/项目/flydigi-xhaptics。
先通读 HANDOFF-20261209-direct-pcm.md（本轮 PCM 持续模式与生命周期的事实、未验证项与下一步），再通读 HANDOFF.md、README.md、evidence/progress-summary.json、evidence/user-observations.json、NOTICE.txt，然后核对当前环境和现有代码。HANDOFF.md 已按当前状态重写；旧逐轮交接已归档，不能把旧的“没有 UI 运行控制”当作现状。

【本轮状态（2026-12-09）】
PCM 持续模式（直连 Moonlight 客户端 → 消费者）的控制面已离线完成：门控、生命周期状态机、只读预检、消费者启动/停止、会话授权，以及网页的预检与授权显示。
真机输出尚未通过。残留消费者（PID 502970、502971）与观察器（PID 502934）仍在运行，不是本项目启动的其他会话，不得替用户停止。
网页“启动”仍走旧运行管理器（每次勾选），尚未切换到生命周期自动启动；切换需用户单独确认。
压力输入与身份选择的“按物理设备去重”修复仅离线通过，真机因手柄当时未枚举而未验证。
60 秒录制上限已同步 C++ 与客户端（SHA-256 a90ca476…），运行时长尚未验证。

【目标与范围】
Linux 原生游戏音频 → PipeWire → Go DSP → 0x57 双握把/扳机。
用户使用 Moonlight VRR 串流，当前方向是通用化、手动选择配置，不做自动按游戏切换。
最终仍希望接近官方 X-Haptics，但当前仅音频声感主链；完整四模式、原生震动唯一拥有者与 Fusion 未完成。

【先核对环境】
历史主机 Surface Pro 8，EndeavourOS/KDE/Wayland/PipeWire，zsh。
设备最近记录：飞智 APEX 6，SKU153/deviceType 0x99/features 0x9f/主固件 9.0.8.6。
默认 profile 使用接收器基线：evidence/readonly-20261206T153339.282933Z/snapshot.json，connection_mode=1，接收器固件字1289。有线基线为0/0，两种连接不能混用。不要假定当前仍是接收器或节点还是 /dev/hidraw2。
Windows 资源根目录：/run/media/dxy/Win11ProW X64/Users/DXY/Documents/Codex/2026-12-06/ke-yi/outputs/flydigi-stage1/
预设在 extracted/{app}/config/x-haptics/dsp_profiles/，{app} 是字面目录名。上次实际为 rw 挂载，开发仅读取；先查可访问性，不改挂载或厂商文件。Windows 抓包尚缺，不阻塞所有 Linux 离线开发。

【当前软件】
- UI：配置编辑/保存/导出/删除、命令复制、显式启动持续游玩、停止、实际运行配置/版本、状态和日志、音频诊断、监督会话表。
- RuntimeManager 只控制本服务启动的监督器；启动要求已保存 revision 匹配、用户明确确认 Moonlight 原生震动关闭。
- per-user flock 租约贯穿 UI/监督器/子进程；旧版本、其他应用和探针不加入此全局锁，不能宣称独占全部软件。
- 每次新版监督器启动有独立会话 ID；manifest/events/summary 记录配置/资源 SHA-256、准确轮次结果和退出原因。不再扫描“最新目录”猜自己的结果。旧运行不能回填归属。
- 配置/资源变化或删除在下一轮前停止，不热更新。当前运行配置和编辑对象分开。
- 停止只向本次子进程发 SIGTERM，等待清理，不强杀。刷新/关闭标签页不停止；退出服务会请求停止，服务异常消失的管道 EOF 也请求停止。
- 诊断读取现有文件和节点元数据，不录音。renderer.log 的 input peak 才是原始输入，queue.source_peak 是 DSP 输出。缺失显示未知；峰值是每轮结束后汇总，不是实时电平。

【配置与入口】
默认只保留 profiles/generic-audio-trigger-candidate.json：grip hpss-balanced、auto_gain responsive、gain0.3；trigger hpss-punch、gain0.5333、auto路由；压力联动和占空比原型开启，VAD/Fusion关闭，运行上限 0.30（以 profile 的 sample_cap 与 tools/safety_limits.py 为准）。
用户已要求删除两份漫威蜘蛛侠预置，已归档到 evidence/ui-runtime-20261207/removed-presets/，不要恢复成可选预置。保留 profiles/user/custom-audio.json 等用户文件。
UI 启动：cd '/home/dxy/项目/flydigi-xhaptics' && bash settings.sh
或 python3 tools/settings_ui.py --port 0；使用本次终端新链接，启动服务/页面本身不启动输出。
纯文件诊断：python3 tools/run_diagnostics.py --limit 12
只检查参数：python3 tools/start_moonlight.py --profile profiles/generic-audio-trigger-candidate.json --print-command
注意：只去掉 --run 仍会采集并运行 DSP，不是离线检查。
明确授权、确认原生震动关闭后，才可输出：
python3 tools/live_supervisor.py --profile profiles/user/custom-audio.json --seconds 30 --cycles 0 --run --rumble-off
每轮≤30秒，多轮循环到Ctrl+C，轮间有清理/校验停顿。不要复制日志中带内部FD的子进程argv执行。

【验证边界】
最近完整 CTest 23/23，证据 evidence/ui-runtime-20261207/ctest.xml。
构建：cmake -S . -B build/native -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build build/native --parallel 4
ctest --test-dir build/native --output-on-failure
已有 renderer 在 build/native/xhaptics-render，来自固定 Go 源，不要假定 CMake 会重新构建它。
历史硬件链路有握把/扳机有感、输入正常、停止安静、压力联动、接收器、旧监督器热重连记录。
但新 UI RuntimeManager、租约、生命周期、停止转发只有离线/普通 Python 子进程/浏览器模拟验证，未完成新的硬件停止与10/30分钟验收。浏览器启动请求被全部拦截，不能说“UI硬件通过”。
非中性报告、进程退出、RAM一致都不能替代用户感觉和机械停止确认。

【必须优先知道的缺陷】
1. tools/duty_guard.py 保护原型有判据缺陷：逐样本阈值遇零交叉重置。12秒离线探针中恒定0.06触发，80Hz峰值0.06正弦不触发。尚未修复，不得称等效热保护；需研究窗口能量/包络与时间判据，并保持cap。
2. VAD是幅度相关启发式，不是官方Silero或已校准概率；大幅1500Hz纯音也会触发。默认关闭，真实对白/音乐/动作未验收。EOF/失更250ms解除衰减，官方插值/迟滞等价性未验证。
3. 历史分析（上限曾为 0.06，约 16 个编码值；当前上限已改为 0.30）：8 位量化下微弱纹理可能丢失。应先补削波/量化归零/动态统计，不以升强度或发包频率替代细腻度优化。
4. 尚未做HID写进程隔离、日志轮转与完整长时资源验收。正常30秒记录并不能证明长时稳定。
5. 两个v1/v2握把预设被renderer以HPSS band格式不兼容拒绝，不可盲目放行。扳机需扣L2/R2，静止无感是已观察到的行程门控。

【上游/官方吸收】
reference/openflydigi 固定585ddf88bcc19ed308b9cbb91f921e225b8828dc；reference/ApexSenseBridge-Linux 固定05e3c279091aef44d7655f18fff61195ad7eee20。两者只读，禁止改源码。
senxppp/flydigi-xhaptics-bridge 目前是协议/稳定性思路参考，没有移植独立HID写进程、帧心跳分级恢复或Windows USB/IP整链。
DfoVibration仅保护思路重写；最新DSP/Smart/C模式背景事件门控未移植，值得研究但不能把强度包络直接当本项目波形。
审计固定提交与离线探针：evidence/upstream-absorption-20261207/assessment.json。
官方5.0.2.12已有预设/配置/握把模式映射研究。可做同音频正常授权行为对照，不能把Windows EXE直接当Linux原生核心、把同参数当同效果，或把普通震动乘增益叫Fusion。Silero版本、前处理和许可未完整核对；没有真实官方USB PCAP。遵守NOTICE归属，不把厂商二进制/模型/专有预设直接加入分发，不绕过认证或身份检查。

【接下来】
先核对当前状态并完成可独立推进的离线工作，优先保护判据与动态统计；随后按明确授权做短时UI实机验收，再逐步10/30分钟会话、停顿与资源增长评估。之后做细腻度/通用VAD、官方对照矩阵，按需要再做原生反馈与Fusion，最后打包与兼容矩阵。
运行上限为 SAMPLE_CAP = 0.30 与 WIRE_CEILING = 0.30（tools/safety_limits.py，用户决定），单轮≤30秒，不刷固件/恢复出厂/改身份/写手柄持久配置，不盲发命令或接管外部PID，不自动启动采集或马达。
先给证据和根因，再做最小改动；不要反复确认已授权的常规操作。每步更新README、progress-summary与证据，区分历史实测、静态分析、离线模拟和待验证项。不要为了交接或上下文结束把剩余硬件工作写成完成，也不要擅自创建自动化任务或派生代理。
```
