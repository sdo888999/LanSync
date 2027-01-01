# 数据无价，谨慎操作

# LanSync 文件同步

单文件 Python 同步工具（标准库，零依赖），局域网 / 广域网 / 本地文件夹之间同步文件，带图形界面和命令行两种用法。

![LanSync 中文界面](LANCN.png)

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
- 自动同步：勾选后按间隔反复同步，间隔可填 10～3600 秒（小于 10 按 10，大于 3600 按 3600）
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
- 请求带 HMAC 签名 + 一次性随机数防重放，上传内容有哈希校验（关文件哈希时也查）；**v1.12.5 起协议与旧版不兼容，两边必须一起升级。**
- 还在用默认口令时，界面口令框旁会红字提醒。

## 说明

- 同步状态文件：文件夹内 `.lansync_meta.json`，程序旁 `lansync_state.json`，删掉会重置冲突检测。
- 被覆盖 / 删除的文件先移到 `.lansync_backup/<时间>/`，不会直接消失。
- Windows 防火墙第一次弹窗要点「允许」，否则对方连不进来（8765 端口）。

## 默认不同步（仅同步文件夹根目录下，大小写不敏感）

子文件夹里的同名项不受影响（如 `sub/logs` 照常同步）：

- 目录：`logs/`、`sync_folder/`、`.git/`、`__pycache__/`、`.ssh/`、`.config/`、`.lsync/`、`.lansync_backup/`
- 程序与状态文件：`lansync.py`、`lansync.exe`、`lansync_v*.py`、`lsync.sh`、`lsync_v*.sh`、程序本身、`.lansync_meta.json`、`lansync_settings.json`、`lansync_state.json`、`.gitignore`、断点续传残片（`*.lansync_tmp` 等）
- Linux 家目录本机文件（同步 `/root` 时不碰）：`.bash_history`、`.bashrc`、`.lesshst`、`.profile`、`.lsync.conf`、`.lsync.log`、`.lsync-server.log`、`.lsync-server.pid`、`.lsync-sync.pid`、`.lsync-sync.daemon`

## 运行后自动生成的文件 / 文件夹

**EXE 旁边（程序目录）：**

- `lansync_settings.json` — 当前配置 + 最近 10 套历史配置
- `lansync_state.json` — 冲突检测基准（上次同步成功的共同版本）
- `logs/lansync.log` — 运行日志（有大小上限，自动截断）
- `sync_folder/` — 默认同步文件夹（界面里改了路径就用你选的）

**同步文件夹里面：**

- `.lansync_meta.json` — 文件夹固定 ID + 哈希缓存
- `.lansync_backup/<时间>/` — 被覆盖 / 删除的文件备份（见下）

**传输中的临时文件：**

- `<文件名>.lansync_tmp` + `.lansync_tmp.json` — 断点续传残片，传完自动删；中断保留续传，超过 7 天自动清理

例外：EXE 放在不可写目录（如 Program Files）时日志改放用户目录 `~/.lansync/logs/`；设了环境变量 `LANSYNC_HOME` 则设置 / 状态 / 日志都放那里。

## ⚠ `.lansync_backup/` 会越变越大

每次文件被覆盖、或单向同步删除从机多余文件时，旧文件不是直接删，而是移到同步文件夹里的 `.lansync_backup/<时间>/`，而且**没有自动清理**。同步次数越多、改动文件越大，它涨得越快，长期不管会占很多磁盘。

**删除方法：** 确认不需要旧版本后，按需删除里面的内容，或者直接删除整个 `.lansync_backup/` 文件夹；不影响同步，只是删掉的旧版本找不回来。建议定期检查它的大小。

## English

LanSync is a single-file Python (stdlib only, zero dependencies) file sync tool for
LAN / WAN / local folders, with both a GUI and a CLI. Click the **EN** button at the
top-right to switch the whole UI and logs to English.

![LanSync English UI](LANEN.png)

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
- Auto sync: repeats at the set interval, 10-3600 seconds (below 10 counts as 10, above 3600 counts as 3600)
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
- Requests carry an HMAC signature plus a one-time nonce against replay, and upload bodies are hash-verified (even with file hashing off). **Since v1.12.5 the protocol is incompatible with older versions — upgrade both sides together.**
- While the default key is still in use, a red reminder shows next to the key field in the UI.

### Notes

- State files: `.lansync_meta.json` inside the folder, `lansync_state.json` beside the program; deleting them resets conflict detection.
- Overwritten / deleted files are first moved to `.lansync_backup/<time>/`, they do not vanish directly.
- Click Allow on the first Windows Firewall prompt, otherwise the peer cannot connect (port 8765).

### Not synced by default (sync-folder root only, case-insensitive)

Same-named items in subfolders are unaffected (e.g. `sub/logs` syncs normally):

- Directories: `logs/`, `sync_folder/`, `.git/`, `__pycache__/`, `.ssh/`, `.config/`, `.lsync/`, `.lansync_backup/`
- Program and state files: `lansync.py`, `lansync.exe`, `lansync_v*.py`, `lsync.sh`, `lsync_v*.sh`, the program itself, `.lansync_meta.json`, `lansync_settings.json`, `lansync_state.json`, `.gitignore`, resume partials (`*.lansync_tmp` etc.)
- Linux home-directory local files (untouched when syncing `/root`): `.bash_history`, `.bashrc`, `.lesshst`, `.profile`, `.lsync.conf`, `.lsync.log`, `.lsync-server.log`, `.lsync-server.pid`, `.lsync-sync.pid`, `.lsync-sync.daemon`

### Files / folders created automatically

**Beside the EXE (program folder):**

- `lansync_settings.json` — current config + last 10 used configurations
- `lansync_state.json` — conflict-detection baseline (last successfully synced common version)
- `logs/lansync.log` — run log (size-capped, auto-truncated)
- `sync_folder/` — default sync folder (or the path you picked in the UI)

**Inside the sync folder:**

- `.lansync_meta.json` — folder ID + hash cache
- `.lansync_backup/<time>/` — backups of overwritten / deleted files (see below)

**Temporary files during transfer:**

- `<name>.lansync_tmp` + `.lansync_tmp.json` — resume partials, deleted when done; kept after interruption for resume, auto-cleaned after 7 days

Exceptions: if the EXE sits in a non-writable folder (e.g. Program Files), logs go to `~/.lansync/logs/`; with env var `LANSYNC_HOME` set, settings / state / logs all go there.

### Warning: `.lansync_backup/` keeps growing

Whenever a file is overwritten, or one-way sync deletes extra files on the slave, the old file is not deleted directly but moved into `.lansync_backup/<time>/` inside the sync folder, with **no automatic cleanup**. The more you sync and the larger the changed files, the faster it grows; left alone it will eat a lot of disk.

**How to delete:** once you no longer need the old versions, delete items inside as needed, or delete the whole `.lansync_backup/` folder; sync is unaffected, deleted old versions just cannot be recovered. Check its size regularly.

## License

MIT
