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

图形界面（Windows 直接用；Linux 需桌面环境 + `python3-tk`，无桌面服务器请用下面命令行；需 Python 3.10+）：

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

## 默认不同步（仅同步文件夹根目录下，大小写不敏感）

子文件夹里的同名项不受影响（如 `sub/logs` 照常同步）：

- 目录：`logs/`、`sync_folder/`、`.git/`、`__pycache__/`、`.ssh/`、`.config/`、`.lsync/`、`.lansync_backup/`
- 程序与状态文件：`lansync.py`、`lansync.exe`、`lansync_v*.py`、`lsync.sh`、`lsync_v*.sh`、程序本身、`.lansync_meta.json`、`lansync_settings.json`、`lansync_state.json`、`.gitignore`、断点续传残片（`*.lansync_tmp` 等）
- Linux 家目录本机文件（同步 `/root` 时不碰）：`.bash_history`、`.bashrc`、`.lesshst`、`.profile`、`.lsync.conf`、`.lsync.log`、`.lsync-server.log`、`.lsync-server.pid`、`.lsync-sync.pid`、`.lsync-sync.daemon`

## English

LanSync is a single-file Python (stdlib only, zero dependencies) file sync tool for
LAN / WAN / local folders, with both a GUI and a CLI. Click the **EN** button at the
top-right to switch the whole UI and logs to English.

### Features

- Two-way sync and one-way sync (this machine as master / peer as master); one-way can delete extra files on the slave (backed up first)
- Content hash + three-way conflict detection: files changed on both sides are reported as conflicts, never overwritten
- Resume: interrupted transfers keep partials, next run only fetches the missing part
- Segmented parallel transfer for large files (>=10MB, multiple connections), IDM-class speed
- Preview list: preview first, double-click to sync one file, Ctrl/Shift multi-select, right-click menu
- Local folder / peer dropdown history; selecting one restores the whole configuration
- Ignore rules, only-sync filter (e.g. only `*.sh`), empty-directory sync
- LAN device auto-discovery; or just enter an internet IP:port
- EN / zh UI switch (top-right button, remembered)
- Built-in speed test: `python lansync.py speed <peerIP> --conns 16` (add `--up` for upload)

### Usage

GUI (Windows out of the box; Linux needs a desktop + `python3-tk`, headless servers use the CLI below; Python 3.10+):

```
python lansync.py
```

Open it on both sides, set the local folder and shared key, enter the peer IP on one
side, then click Preview or Sync now.

CLI:

```
python lansync.py serve <folder>                 # wait for peer (two-way)
python lansync.py serve <folder> --mode push     # this machine is master, peer can only download
python lansync.py sync <folder> <peerIP> --mode push   # push this machine to peer
python lansync.py sync <folder> <peerIP> --mode pull   # pull from peer
python lansync.py sync <folder> <peerIP> --only "*.sh" # sync .sh files only
```

Build the EXE (Windows): double-click `build_lansy.bat`; it picks the newest source
version and packages `LanSync.exe`.

### Warning: security (important)

- **Transfer is NOT encrypted** (plain HTTP), by design for simplicity and speed. **Use it only on a LAN, IP allowlist, or private network (VPN / Tailscale etc.). Do not expose the port directly to the internet.**

## Default shared key: 666666

**The same for everyone in the published build.** Change it to your own key in the UI before use; both sides must match.

- The key only stops others from actively connecting; it cannot prevent passive sniffing on the link. Use a private-network tunnel across the internet.

### Notes

- State files: `.lansync_meta.json` inside the folder, `lansync_state.json` beside the program; deleting them resets conflict detection.
- Overwritten / deleted files are first moved to `.lansync_backup/<time>/`, they do not vanish directly.
- Click Allow on the first Windows Firewall prompt, otherwise the peer cannot connect (port 8765).

### Not synced by default (sync-folder root only, case-insensitive)

Same-named items in subfolders are unaffected (e.g. `sub/logs` syncs normally):

- Directories: `logs/`, `sync_folder/`, `.git/`, `__pycache__/`, `.ssh/`, `.config/`, `.lsync/`, `.lansync_backup/`
- Program and state files: `lansync.py`, `lansync.exe`, `lansync_v*.py`, `lsync.sh`, `lsync_v*.sh`, the program itself, `.lansync_meta.json`, `lansync_settings.json`, `lansync_state.json`, `.gitignore`, resume partials (`*.lansync_tmp` etc.)
- Linux home-directory local files (untouched when syncing `/root`): `.bash_history`, `.bashrc`, `.lesshst`, `.profile`, `.lsync.conf`, `.lsync.log`, `.lsync-server.log`, `.lsync-server.pid`, `.lsync-sync.pid`, `.lsync-sync.daemon`

## License

MIT
