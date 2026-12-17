# Windows 主机配置与部署说明

本文说明本项目实际使用的服务端、做过的修改和其他用户的复现方式。README 中按日期记录的旧排查结论属于历史状态；主机设置以本文为准。

## 当前部署（2026-12-16 更新）

用户手动安装官方 **Vibepollo 2.24.36**，启动日志提交号为 `c8c4ab0f8e04ac1505364e6c02b6b6d629328e59`。只读复查确认 ApolloService 正常运行、PCM 应用 UUID 和 `dualsense-haptics` 保留、`min_log_level = 2` 实际生效，虚拟手柄及 DualSense USB/audio 后端可用。编码器探测成功；显示配置查询曾出现错误，尚不能据启动探测判断实际串流效果。

本地服务端诊断补丁仍未部署。以下 2.17.3 内容描述升级前状态，不代表当前安装版本。

## 升级前服务端

已检查的主机运行 **Nonary/Vibepollo 2.17.3**，提交号为 `bce817d4e334ea7b0a05dd97414881e0b14dfa64`。可执行文件版本显示 2.17.3，启动日志报告 Vibepollo；虽然安装目录名为 `Apollo`，不应据此把它当成官方 Sunshine 或其他 Apollo 版本。

- 上游源码：https://github.com/Nonary/Vibepollo
- 对应版本：https://github.com/Nonary/Vibepollo/commit/bce817d4e334ea7b0a05dd97414881e0b14dfa64
- 本次检查的安装位置：`C:\Program Files\Apollo`
- 配置位置：安装目录下的 `config`
- 日志位置：`config\logs`

路径仅供参考，请以自己的安装目录为准。其他版本尚未由本项目验证。

运行日志确认虚拟手柄驱动可用，以及 `DualSense USB/audio transport is available`。这只能证明后端可用，不能证明某个游戏已经产生、发送或播放 PCM。

## 已做的改动及状态

| 项目 | 修改 | 验证与生效状态 |
| --- | --- | --- |
| PCM 应用入口 | 已有 `XHaptics PCM Observer` 改名为 `XHaptics PCM 游玩` | 已写入并回读 `apps.json`；未重启服务，未验证客户端列表已刷新 |
| 应用触觉设置 | PCM 应用保留 `dualsense-haptics: true` | 此字段改名前已经存在，本轮没有新增触觉实现 |
| 应用身份 | 保留已有 UUID | 改名不重建应用；其他用户应使用自己的应用 UUID |
| 日志等级 | `sunshine.conf` 新增 `min_log_level = 2`（Info） | 已备份、写入并回读；待服务重启后核实实际等级 |
| 服务端诊断源码 | 本地将首次 PCM 采集、阻止转发、反馈入队及 ENet 入队结果从 Debug 提升到 Info | **未编译、未部署**，当前服务器没有这项补丁；源码修改位于本地忽略的 build 目录，不在本仓库交付范围 |

本轮没有升级服务端、替换驱动或部署服务端二进制。主机文件修改均有旁路备份；没有删除原日志。

## 为自己的主机配置 PCM 入口

1. 安装并配置支持 DualSense USB/audio 触觉链路的服务端及其所需驱动。按照对应上游版本的安装说明操作；不要直接复制本机驱动或证书。
2. 在维护时间停止串流，备份 `config\apps.json` 和 `config\sunshine.conf`。
3. 在应用配置中添加独立的 PCM 桌面入口，或修改自己已有的 PCM 入口。

以下是 **apps 数组中的单个应用对象**，不是完整配置文件。将示例 UUID 换成自己生成的 UUID，不要覆盖原有 apps、env 或其他配置：

```json
{
  "name": "XHaptics PCM 游玩",
  "uuid": "<自行生成的 UUID>",
  "dualsense-haptics": true,
  "allow-client-commands": false,
  "exclude-global-prep-cmd": true,
  "image-path": "desktop.png"
}
```

可在 PowerShell 运行 `[guid]::NewGuid().ToString()` 生成 UUID。示例关闭客户端命令，并跳过全局应用准备命令；如果你依赖全局准备命令设置显示器等资源，应先核对该选项对自己的流程是否合适。

4. 在 `sunshine.conf` 设置一次 `min_log_level = 2`；已有该键则修改原项，不重复添加。这用于减少 Debug 逐包日志，保留 Info、Warning、Error。排查需要时再临时开启 Debug。
5. 在没有进行中的串流时重启服务，然后检查新日志的实际等级、驱动与 DualSense 后端状态。
6. 在 Moonlight 刷新应用列表，选择 **XHaptics PCM 游玩**。

普通 Desktop 在本次检查中未设置 `dualsense-haptics`，不能假定它与 PCM 入口效果相同。应用名字本身不启用功能，实际由应用字段、客户端能力协商与驱动共同决定。

## 客户端配合

需要本项目适配的 **Moonlight VRR 反馈出口**，普通发行版 Moonlight 不能直接当作等价替代。当前仓库提供客户端适配工具及说明，不包含已构建的定制 Moonlight 二进制。

Linux 端启动本项目网页后，选择 PCM 游玩模式并启动消费者；按网页的 Moonlight 连接流程选择主机 PCM 应用。观察者仅用于手动诊断，不是开始游玩的必需条件。

- 有效零内容 PCM 表示收到数据，不等于游戏正在产生非零触觉。
- PC 游戏是否输出 DualSense 触觉需逐款验证，PS5 版本支持不意味着 PC 版支持。
- DSP＋普通震动是另一条兼容路径，客户端的叠加／音频优先／原生优先策略不要求在主机重复混合。

## 当前限制与排查

客户端源码可用，但仓库还不是下载即运行的完整发行包：需要构建依赖、配置自己的 DSP 资源路径，并为自己的设备建立基线。示例 profile 中的本机绝对路径和 evidence 基线不可直接用于别人的电脑；本仓库不附带这些资源、实际运行证据或用户自定义配置。

排查时依次确认：客户端确为适配版本 → 选择正确的 PCM 应用 → 服务端日志显示驱动可用 → 客户端消费者收到数据 → 游戏产生非零触觉 → 设备输出设置正确。

匹配版本源码中已看到有界反馈队列、部分过期数据丢弃和会话清理逻辑，但尚未完成真实设备的故障注入、自动重连与长期稳定性验证。配置完成不能当作这些验证已经通过。

不要公开上传 `sunshine_state.json`、credentials、配对状态、私钥、证书、完整个人日志或 SSH 连接凭据。本仓库无需这些文件。
