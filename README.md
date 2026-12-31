# LanSync 文件同步

单文件 Python 同步工具（标准库，零依赖），局域网 / 广域网 / 本地文件夹之间同步文件，带图形界面和命令行两种用法。

## 功能

- 双向同步、单向同步（本机为主 / 对方为主），单向可删除从机多余文件（先备份）
- 内容哈希 + 三方冲突检测：两边都改过的文件报冲突，不互相覆盖
- 断点续传：中断后保留残片，下次只补没传完的部分
- 大文件分段并行传输（≥10MB 多连接），速度接近 IDM
- 预览列表：先预览再同步，双击单个同步，Ctrl/Shift 多选，右键菜单
- 本机文件夹 / 对方下拉历史记录，选中恢复整套配置
- 忽略规则、仅同步过滤（如只同步 `*.sh`）、空目录同步
- 局域网设备自动发现；也可直接填互联网 IP:端口
- 中英文界面一键切换（右上角 EN / 中文按钮，选择会记住）
- 内置测速：`python lansync.py speed <对方IP> --conns 16`（加 `--up` 测上传）

## 用法

图形界面（Windows / Linux 均可，需 Python 3.10+）：

```
python lansync.py
```

两边都打开，填好本机文件夹和共享口令，一边填对方 IP，点「预览」或「立即同步」。

命令行：

```
python lansync.py serve <文件夹>                 # 等对方来同步（双向）
python lansync.py serve <文件夹> --mode push     # 本机为主，对方只能下载
python lansync.py sync <文件夹> <对方IP> --mode push   # 主动把本机推给对方
python lansync.py sync <文件夹> <对方IP> --mode pull   # 主动从对方拉
python lansync.py sync <文件夹> <对方IP> --only "*.sh" # 只同步 .sh 文件
```

打包 EXE（Windows）：双击 `build_lansy.bat`，自动选最新版本源码打包成 `LanSync.exe`。

## ⚠ 安全说明（重要）

- **传输不加密**（明文 HTTP），为简单和效率设计。**只在局域网、IP 白名单或私有网络（VPN / Tailscale 等）里使用，不要把端口直接暴露到公网。**

## 默认共享口令：666666

**发布版人人相同**，使用前请在界面里改成自己的口令，两边一致即可。

- 口令只能阻止别人主动连接，不能防止链路上的被动窃听；跨公网请走私有网络隧道。

## 说明

- 同步状态文件：文件夹内 `.lansync_meta.json`，程序旁 `lansync_state.json`，删掉会重置冲突检测。
- 被覆盖 / 删除的文件先移到 `.lansync_backup/<时间>/`，不会直接消失。
- Windows 防火墙第一次弹窗要点「允许」，否则对方连不进来（8765 端口）。

## English

LanSync is a single-file Python (stdlib only) file sync tool for LAN / WAN / local folders:
two-way and one-way sync, content-hash conflict detection, resume, segmented parallel
transfer for large files, selectable preview list, ignore / only-sync filters, LAN discovery.
Click the **EN** button at the top-right to switch the whole UI and logs to English.
**Warning: transfer is NOT encrypted** — use it on a LAN, allowlist or private network only.

## Default shared key: 666666

Change it before use (same key on both sides).

## License

MIT
