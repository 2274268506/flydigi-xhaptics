# 本地 Moonlight 升级与回滚

从项目目录运行。工具只管理 Linux Moonlight，不升级 Windows 主机或依赖源码。

```sh
python3 tools/moonlight_release.py status
python3 tools/moonlight_release.py install --binary /path/to/moonlight --manifest /path/to/build.json
python3 tools/moonlight_release.py rollback /path/to/backup-directory
```

安装需要已构建的 ELF 文件，以及对应构建记录（必须含正确的 `binary_sha256`）。工具检查 PCM 能力标记和哈希；这些不是实际串流兼容性证明，不应给任意程序伪造构建记录。

切换前停止震动会话并完全退出 Moonlight。工具会拒绝替换仍在运行的受管路径，并用锁防止自身并发切换。网页服务的启动入口保持不变，无需每次修改启动器。

旧程序和完整记录保存在 `build/moonlight-releases/时间-随机后缀/`，安装和回滚都会产生一份切换前备份。普通替换异常会恢复旧程序及记录；程序与 JSON 是两个文件，断电或强制杀死不保证跨文件事务，遇到哈希不匹配可直接使用 `rollback` 和完整有效备份恢复，回滚不会要求损坏的当前安装通过校验。被替换的损坏文件也会保留供诊断，但不能视为有效回退版本。

2026-12-16 之前手动切换保留的 `build/moonlight-before-upstream-20261216T181637` 同样包含 `moonlight` 和 `build.json`，可以作为 rollback 输入。

版本检查不会启动串流、配对或震动。升级后应实测画面、按键、普通震动、PCM 和停止清理，再决定是否保留新版。

安装源先复制为本地快照并重新校验，再替换运行文件，防止校验后源文件变化。
