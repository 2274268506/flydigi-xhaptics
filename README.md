# Flydigi XHaptics

Windows x64 预览版已提供本机网页控制台、PCM 游玩、DSP 音频震动、扳机联动和热插拔。解压便携包后双击 **XHaptics.cmd**，备用菜单为 **Console.cmd**。详见 [Windows 客户端](windows/README.md)。

面向 Linux 的飞智八爪鱼 6 Pro 触觉实验项目，通过适配的 Moonlight VRR 接收远程游戏反馈，并驱动本地握把与扳机震动。支持原生触觉 PCM、音频 DSP，以及普通手柄震动映射。

**当前适配对象是联名版八爪鱼 6 Pro。非联名版尚未验证。** 本项目仍在开发中，不是下载即用的完整发行包，也不保证所有游戏具备原生触觉。

## 当前功能

| 路径 | 功能 |
| --- | --- |
| PCM 游玩 | 持续接收触觉 PCM；无触觉 PCM 时可兼容普通震动，有效零内容 PCM 保留优先权 |
| DSP 音频 | 监听选定 Moonlight 播放流，合成握把和扳机震动；不支持全局输出混音 |
| DSP 原生混合 | 接收 Moonlight 普通震动，选择音频和原生叠加、音频优先或原生优先，左右侧分别判断 |
| 普通震动转移 | 按下扳机时转移对应侧震动并关闭该侧握把，松开恢复；支持独立倍率 |
| 压力与输出处理 | 压力门控、线性／自动模式、保持／脉冲模式及现有安全限幅 |
| 输入适配 | 包含 Select → 虚拟 PS5 触摸板点击的客户端适配工具，效果需结合实际客户端及游戏验证 |
| 观察与诊断 | 观察者手动开关，可与 PCM 游玩并行；消费者基础状态无需开启观察者 |
| 生命周期 | 监督会话、设备等待、部分故障重试、停止清理及诊断记录 |

DSP 与 PCM 的普通震动转移配置独立，压力联动开关仍共用。DSP 原生握把分量使用握把增益，转移强度使用 DSP 扳机增益与转移倍率。PCM 音频扳机增益仅作用于原生 PCM，不再额外缩放普通震动转移。

音频优先使用左右独立的弱信号滞回判断；完全静音时立即允许普通震动回退。最终输出继续受 `tools/safety_limits.py` 中的限幅约束，当前样本上限为 0.30。

## 系统组成与依赖

```text
Windows 游戏 → Vibepollo 主机 → 适配的 Moonlight VRR（Linux）
                                  ↓ PCM／普通震动反馈
                         Flydigi XHaptics → 本地手柄
                                  ↑ DSP 音频采集
                         Moonlight PipeWire 播放流
```

- 客户端运行环境：Linux、Python、本机浏览器；DSP 路径使用 PipeWire 与 Go 音频处理工具，原生工具需要 C++ 构建环境。
- 网页服务本身使用 Python 标准库。实际震动输出还需要设备权限、构建产物、DSP 配置资源和自己的设备基线。
- Moonlight 必须包含本项目需要的反馈出口；普通发行版不能直接视为等价替代。本仓库不发布已构建的定制 Moonlight 二进制。
- 已检查的 Windows 主机是 **Vibepollo 2.24.36**，不是直接使用官方 Sunshine 的验证结论。
- 上游依赖使用 Git 子模块固定版本，归属与许可证见 [NOTICE.txt](NOTICE.txt)。

## 获取项目

```sh
git clone --recurse-submodules https://github.com/2274268506/flydigi-xhaptics.git
cd flydigi-xhaptics
```

如果已经克隆：

```sh
git submodule update --init --recursive
```

**首次部署尚需手动配置资源。** 仓库中的示例 profile 使用本地 DSP 资源相对路径，但仍含开发机基线引用，不能直接用于另一台电脑。构建原生工具、配置自己的 DSP 资源，并通过“设备与基线”检查和建立本机配置后再输出。仓库不附带厂商二进制、个人基线、运行证据或用户自定义 profile。

主机安装、应用对象示例和部署边界见 **[Windows 主机配置说明](docs/windows-host-setup.md)**。Moonlight 构建、反馈出口和底层工具的历史命令见 [开发记录](docs/development-history.md)，其中绝对路径及旧行为须结合当前代码核对。

## 网页入口与操作

在准备好依赖的项目目录运行：

```sh
bash settings.sh
```

默认优先使用 `127.0.0.1:18769`，打开带认证令牌的本地页面；重复运行会尝试认证复用已有服务。网页打开不代表已开始输出。

1. 在“震动设置”选择配置，切换“DSP 音频”或“原生 PCM”编辑对应参数。
2. 检查声音来源、设备与基线，保存修改。
3. 在顶部选择启动模式并启动。可选“DSP 音频”“DSP＋普通震动”和“原生 PCM”。
4. 点击“打开 Moonlight”，使用适配的客户端连接主机。PCM 路径选择主机的 **XHaptics PCM 游玩** 应用。
5. 在“信号监测”手动开启 PCM 观察，或从页眉打开“运行诊断”查看历史。
6. 使用停止按钮结束输出。关闭浏览器标签不会自动停止会话。

PCM 持续模式保持设备连接，每 30 秒保存统计，**不是 30 秒后结束游玩**。DSP 监督模式仍按短轮次运行。修改参数后需保存并重启震动会话。

更新代码后，先停止当前输出，在原终端退出旧网页服务，再运行 `bash settings.sh`。只刷新页面无法加载已更新的服务端 Python 逻辑。

## 最近更新（2026-12-17）

- DSP 增加游戏／音乐／电影内容模式。音乐、电影采用独立压缩起音与释放，弱信号不放大；只处理 DSP 音频，手感待进一步实测。
- PCM 持续模式在输出前预填充阶段可继续等待，不再因该阶段 300 秒超时退出。无 PCM 可能是游戏不支持，不能据此认定连接故障。
- 身份只读查询遇到回复超时最多尝试 3 次、间隔 200 ms，覆盖枚举、预检和最终身份复核。身份变化和其他错误不被自动接受。
- DSP 资源已迁到 Linux 本地 `resources-local/dsp_profiles`；目录不上传，用户需自行提供资源。示例使用项目相对路径。
- Moonlight 新版基于 `d3c96b9f`，本地构建并接入默认入口；主机已更新至 2.24.36。构建与离线检查通过不等于全部实机场景已验收。
- 新增 [Moonlight 升级与回滚工具](docs/moonlight-upgrade.md)，统一程序、构建记录、备份和损坏恢复，不替代实际串流测试。

## 运行诊断

Linux 与 Windows 控制台采用同一套深色布局。启动区位于顶部，宽屏左侧编辑震动设置，右侧显示设备与基线、信号监测和处理与保护。窄屏使用单栏布局。切换到“运行诊断”后仍可从顶部停止输出。

- 消费者状态区分等待数据、有效零 PCM、非零 PCM、普通震动回退和数据中断。
- 最近运行记录显示输入、输出峰值、结束原因、清理与队列状态。
- DSP 原生混合记录策略、左右来源数据块数及混合阶段限幅样本数；这些不是最终机械输出的测量。
- 已有 PCM 调度重试显示“正在恢复输出”；这不代表所有断线场景都已具备自动恢复能力。

主机已手动升级至 2.24.36；PCM 入口与触觉设置保留，Info 日志等级已确认生效。服务端诊断源码补丁尚未编译或部署，详见主机说明。

## 验证进度与限制

2026-12-17 集中回归：**401 项客户端离线测试通过**，网页语法和混合诊断／参数兼容测试通过。该数字对应一次指定范围的回归，不是全部测试数量，也不是实机验证结论。

历史本机开发记录包含部分 DSP、扳机及热重连实测；最近的混合策略、UI 重构和恢复状态改动主要通过离线测试验证。仍需实机验证：

- 三种混合策略的手感及弱信号切换。
- Moonlight 后台、断线重连后的完整恢复流程。
- 物理热插拔、长时间输出与处理耗时。
- 非联名版设备、其他固件和其他主机版本。

PS5 版游戏支持 DualSense 不代表 PC 版会输出触觉 PCM。普通震动兼容与 DSP 能提供替代信号，不能补回游戏未实现的原生触觉。

## 开发与文档

- [Windows 主机配置与部署状态](docs/windows-host-setup.md)
- [历史开发记录](docs/development-history.md)
- [近期交接记录](HANDOFF-20261209-direct-pcm.md)
- [原始交接文档](HANDOFF.md) / [交接提示词](HANDOFF_PROMPT.md)

示例离线检查：

```sh
python3 -m unittest discover -s tests -p 'test_dsp_mix_policy.py'
python3 -m unittest discover -s tests -p 'test_supervisor_session.py'
python3 -m unittest discover -s tests -p 'test_runtime_manager.py'
node --check ui/app.js
node tests/test_native_mix_ui.js
node tests/test_pcm_parameter_ui.js
```

项目新增代码采用 GPL-3.0-or-later；依赖保留各自许可证与归属，见 [LICENSE](LICENSE) 和 [NOTICE.txt](NOTICE.txt)。
